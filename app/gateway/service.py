"""OpenAI-compatible gateway coordinating routing, safe fallback, streaming guardrails, and durable jobs."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

from app.adapters.base import ProviderError
from app.gateway.router import DeterministicRouter, QueueTimeoutError, RoutingError
from app.models.service import ModelRegistryService
from app.resources.service import ResourceService
from app.safety.redaction import get_redactor
from app.schemas import JobState, Principal, utc_now_iso
from app.workers.events import EventBus


class GatewayService:
    """Executes chat completions with deterministic routing, fallback, and job persistence."""

    def __init__(
        self,
        resources: ResourceService,
        models: ModelRegistryService,
        router: DeterministicRouter,
        events: EventBus,
        *,
        default_queue_timeout: float = 30.0,
        default_request_timeout: float = 120.0,
        log_prompts: bool = False,
    ) -> None:
        self.resources = resources
        self.models = models
        self.router = router
        self.events = events
        self.default_queue_timeout = default_queue_timeout
        self.default_request_timeout = default_request_timeout
        self.log_prompts = log_prompts

    async def chat_completion(
        self,
        payload: dict[str, Any],
        *,
        actor: Principal | str = "system",
        workspace: str = "[Home]",
        workload_class: str = "project",
        priority: int = 80,
        queue_timeout_seconds: float | None = None,
        request_timeout_seconds: float | None = None,
        workspace_allow_cloud: bool = False,
        request_allow_cloud: bool | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Execute a non-streaming completion with pre-response fallback across eligible nodes."""
        requested_model = str(payload.get("model", "")).strip()
        if not requested_model:
            raise RoutingError("Missing required 'model' field", status_code=400, error_code="invalid_request")

        q_timeout = queue_timeout_seconds if queue_timeout_seconds is not None else self.default_queue_timeout
        r_timeout = request_timeout_seconds if request_timeout_seconds is not None else self.default_request_timeout
        req_caps = ["streaming"] if payload.get("stream") else []

        job_id = f"job_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        safe_payload = self._sanitize_job_payload(payload)
        await self.resources.db.save(
            "jobs",
            {
                "id": job_id,
                "idempotency_key": idempotency_key,
                "request_type": "chat_completion",
                "workspace": workspace,
                "priority": priority,
                "workload_class": workload_class,
                "requested_model": requested_model,
                "selected_resource_id": None,
                "routing_reason": None,
                "state": JobState.QUEUED.value,
                "retry_count": 0,
                "max_retries": 0,
                "timeout_seconds": r_timeout,
                "payload_json": json.dumps(safe_payload, default=str),
                "result_ref": None,
                "error_text": None,
                "audit_metadata_json": json.dumps({"actor": actor.name if isinstance(actor, Principal) else actor}),
                "created_at": now,
                "started_at": None,
                "completed_at": None,
                "updated_at": now,
            },
        )

        alias = await self.models.get_alias(requested_model)
        all_resources = await self.resources.list_resources()
        all_models = await self.models.list_all_models()
        attempted: set[str] = set()
        last_error: Exception | None = None

        while True:
            candidates = self.router.select_candidates(
                resources=all_resources,
                models=all_models,
                requested_model=requested_model,
                alias=alias,
                workload_class=workload_class,
                required_capabilities=req_caps,
                workspace_allow_cloud=workspace_allow_cloud,
                request_allow_cloud=request_allow_cloud,
                exclude_resource_ids=attempted,
            )
            if not candidates:
                err_msg = str(last_error) if last_error else f"No eligible resource serves model '{requested_model}'"
                await self._finish_job(job_id, JobState.FAILED, error_text=err_msg)
                if isinstance(last_error, ProviderError):
                    raise RoutingError(err_msg, status_code=last_error.status_code or 503, error_code=last_error.error_code) from last_error
                raise RoutingError(err_msg, status_code=404 if not attempted else 503, error_code="model_not_available")

            try:
                lease = await self.router.acquire_slot(candidates, queue_timeout_seconds=q_timeout)
            except QueueTimeoutError as exc:
                await self._finish_job(job_id, JobState.FAILED, error_text=str(exc))
                raise

            rid = str(lease.resource["id"])
            attempted.add(rid)
            await self.resources.db.execute(
                """
                UPDATE jobs
                SET state = ?, selected_resource_id = ?, routing_reason = ?,
                    started_at = ?, retry_count = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    JobState.RUNNING.value,
                    rid,
                    lease.reason,
                    utc_now_iso(),
                    max(0, len(attempted) - 1),
                    utc_now_iso(),
                    job_id,
                ),
            )
            await self.events.publish(
                "gateway.routed",
                {"job_id": job_id, "resource_id": rid, "model": lease.target_model, "reason": lease.reason},
            )

            adapter = await self.resources.build_adapter(lease.resource)
            req_body = dict(payload)
            req_body["model"] = lease.target_model
            try:
                response = await adapter.create_completion(req_body, timeout_seconds=r_timeout)
                await self.resources.mark_request_success(rid)
                meta = {
                    "job_id": job_id,
                    "resource_id": rid,
                    "resource_name": lease.resource["display_name"],
                    "target_model": lease.target_model,
                    "routing_reason": lease.reason,
                    "attempts": len(attempted),
                }
                await self._finish_job(job_id, JobState.SUCCEEDED, result_ref=str(response.get("id", "")))
                return response, meta
            except ProviderError as exc:
                last_error = exc
                await self.resources.mark_request_error(rid, str(exc))
                await self.events.publish(
                    "gateway.fallback" if exc.retryable else "gateway.failed",
                    {"job_id": job_id, "resource_id": rid, "error": get_redactor().redact_text(str(exc))},
                )
                if not exc.retryable:
                    await self._finish_job(job_id, JobState.FAILED, error_text=str(exc))
                    raise RoutingError(str(exc), status_code=exc.status_code or 502, error_code=exc.error_code) from exc
            finally:
                await adapter.close()
                await self.router.release_slot(lease)

    async def stream_chat_completion(
        self,
        payload: dict[str, Any],
        *,
        actor: Principal | str = "system",
        workspace: str = "[Home]",
        workload_class: str = "project",
        priority: int = 80,
        queue_timeout_seconds: float | None = None,
        request_timeout_seconds: float | None = None,
        workspace_allow_cloud: bool = False,
        request_allow_cloud: bool | None = None,
    ) -> AsyncIterator[str]:
        """Stream completion chunks. NEVER retries onto another resource after first chunk is sent."""
        requested_model = str(payload.get("model", "")).strip()
        if not requested_model:
            raise RoutingError("Missing required 'model' field", status_code=400, error_code="invalid_request")

        q_timeout = queue_timeout_seconds if queue_timeout_seconds is not None else self.default_queue_timeout
        r_timeout = request_timeout_seconds if request_timeout_seconds is not None else self.default_request_timeout
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        await self.resources.db.save(
            "jobs",
            {
                "id": job_id,
                "idempotency_key": None,
                "request_type": "chat_completion_stream",
                "workspace": workspace,
                "priority": priority,
                "workload_class": workload_class,
                "requested_model": requested_model,
                "selected_resource_id": None,
                "routing_reason": None,
                "state": JobState.QUEUED.value,
                "retry_count": 0,
                "max_retries": 0,
                "timeout_seconds": r_timeout,
                "payload_json": json.dumps(self._sanitize_job_payload(payload), default=str),
                "result_ref": None,
                "error_text": None,
                "audit_metadata_json": json.dumps({"actor": actor.name if isinstance(actor, Principal) else actor}),
                "created_at": now,
                "started_at": None,
                "completed_at": None,
                "updated_at": now,
            },
        )

        alias = await self.models.get_alias(requested_model)
        all_resources = await self.resources.list_resources()
        all_models = await self.models.list_all_models()
        candidates = self.router.select_candidates(
            resources=all_resources,
            models=all_models,
            requested_model=requested_model,
            alias=alias,
            workload_class=workload_class,
            required_capabilities=["streaming"],
            workspace_allow_cloud=workspace_allow_cloud,
            request_allow_cloud=request_allow_cloud,
        )
        if not candidates:
            err = f"No eligible streaming resource serves model '{requested_model}'"
            await self._finish_job(job_id, JobState.FAILED, error_text=err)
            raise RoutingError(err, status_code=404, error_code="model_not_available")

        attempted: set[str] = set()
        started_output = False
        last_error: Exception | None = None

        while True:
            remaining = [c for c in candidates if str(c.resource["id"]) not in attempted]
            if not remaining:
                err_msg = str(last_error) if last_error else "All streaming candidates exhausted"
                await self._finish_job(job_id, JobState.FAILED, error_text=err_msg)
                raise RoutingError(err_msg, status_code=503, error_code="stream_failed")

            lease = await self.router.acquire_slot(remaining, queue_timeout_seconds=q_timeout)
            rid = str(lease.resource["id"])
            attempted.add(rid)
            await self.resources.db.execute(
                """
                UPDATE jobs SET state = ?, selected_resource_id = ?, routing_reason = ?,
                                started_at = ?, updated_at = ? WHERE id = ?
                """,
                (JobState.RUNNING.value, rid, lease.reason, utc_now_iso(), utc_now_iso(), job_id),
            )
            adapter = await self.resources.build_adapter(lease.resource)
            req_body = dict(payload)
            req_body["model"] = lease.target_model
            try:
                async for line in adapter.stream_completion(req_body, timeout_seconds=r_timeout):
                    started_output = True
                    yield f"{line}\n\n"
                await self.resources.mark_request_success(rid)
                await self._finish_job(job_id, JobState.SUCCEEDED)
                return
            except Exception as exc:
                last_error = exc
                await self.resources.mark_request_error(rid, str(exc))
                if started_output:
                    # STRICT GUARDRAIL (Section 12.2 / 12.3): never retry after streaming began.
                    await self._finish_job(job_id, JobState.FAILED, error_text=f"Mid-stream failure (no retry): {exc}")
                    error_event = {"error": {"message": get_redactor().redact_text(str(exc)), "code": "stream_interrupted"}}
                    yield f"data: {json.dumps(error_event)}\n\n"
                    return
                if isinstance(exc, ProviderError) and not exc.retryable:
                    await self._finish_job(job_id, JobState.FAILED, error_text=str(exc))
                    raise RoutingError(str(exc), status_code=exc.status_code or 502, error_code=exc.error_code) from exc
            finally:
                await adapter.close()
                await self.router.release_slot(lease)

    async def _finish_job(
        self,
        job_id: str,
        state: JobState,
        *,
        result_ref: str | None = None,
        error_text: str | None = None,
    ) -> None:
        now = utc_now_iso()
        redacted_err = get_redactor().redact_text(error_text) if error_text else None
        await self.resources.db.execute(
            """
            UPDATE jobs
            SET state = ?, result_ref = COALESCE(?, result_ref),
                error_text = ?, completed_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (state.value, result_ref, redacted_err, now, now, job_id),
        )
        await self.events.publish(
            f"job.{state.value.lower()}",
            {"job_id": job_id, "state": state.value, "error": redacted_err},
        )

    def _sanitize_job_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Do not persist sensitive prompt contents unless explicitly enabled (Section 21.3)."""
        if self.log_prompts:
            return get_redactor().redact_value(payload)  # type: ignore[no-any-return]
        messages = payload.get("messages", [])
        return {
            "model": payload.get("model"),
            "stream": bool(payload.get("stream", False)),
            "message_count": len(messages) if isinstance(messages, list) else 0,
            "prompt_logging": "disabled",
        }
