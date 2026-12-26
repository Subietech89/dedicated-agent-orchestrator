"""Background JobWorker executing queued LLM and pipeline jobs with PROJECT_MODE deferral."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from app.database.sqlite import SQLitePersistenceBackend
from app.gateway.service import GatewayService
from app.jobs.service import JobService
from app.modes.controller import ModeController
from app.pipelines.runner import PipelineRunner
from app.safety.redaction import get_redactor
from app.schemas import JobState, PipelineState

logger = logging.getLogger(__name__)

EXECUTABLE_REQUEST_TYPES = frozenset(
    {
        "llm_chat",
        "chat",
        "pipeline",
        "scheduled:llm_chat",
        "scheduled:pipeline",
    }
)


class JobWorker:
    """Dequeues and executes explicit executable jobs while respecting PROJECT_MODE and GPU slots."""

    def __init__(
        self,
        db: SQLitePersistenceBackend,
        jobs: JobService,
        gateway: GatewayService,
        pipelines: PipelineRunner,
        mode: ModeController,
        *,
        interval_seconds: float = 2.0,
    ) -> None:
        self.db = db
        self.jobs = jobs
        self.gateway = gateway
        self.pipelines = pipelines
        self.mode = mode
        self.interval_seconds = max(0.2, interval_seconds)
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._lock = asyncio.Lock()

    async def process_next(self) -> dict[str, Any] | None:
        """Pick and execute the highest-priority eligible QUEUED job, or return None."""
        async with self._lock:
            allows_bg = await self.mode.allows_background_work()
            rows = await self.db.fetch_all(
                """
                SELECT * FROM jobs
                WHERE state = ?
                ORDER BY priority DESC, created_at ASC
                LIMIT 50
                """,
                (JobState.QUEUED.value,),
            )
            selected: dict[str, Any] | None = None
            for row in rows:
                req_type = str(row.get("request_type", "")).lower()
                if req_type not in EXECUTABLE_REQUEST_TYPES:
                    continue
                workload_class = str(row.get("workload_class", "project")).lower()
                if workload_class == "background" and not allows_bg:
                    continue
                selected = self.jobs.deserialize(row)
                break

            if selected is None:
                return None

            job_id = str(selected["id"])
            req_type = str(selected["request_type"]).lower()
            payload: dict[str, Any] = selected.get("payload") or {}
            await self.jobs.transition_job(job_id, JobState.RUNNING, actor="job_worker")

            try:
                if req_type in ("pipeline", "scheduled:pipeline"):
                    return await self._run_pipeline_job(selected, payload)
                return await self._run_chat_job(selected, payload)
            except Exception as exc:
                err_text = get_redactor().redact_text(str(exc))
                retry_count = int(selected.get("retry_count", 0))
                max_retries = int(selected.get("max_retries", 0))
                if retry_count < max_retries:
                    await self.jobs.transition_job(
                        job_id,
                        JobState.FAILED,
                        actor="job_worker",
                        reason=f"Retrying after error: {err_text}",
                        dispatch_callback=False,
                    )
                    return await self.jobs.transition_job(
                        job_id,
                        JobState.QUEUED,
                        actor="job_worker",
                        reason=f"Queued retry {retry_count + 1}/{max_retries}",
                        increment_retry=True,
                        dispatch_callback=False,
                    )
                return await self.jobs.transition_job(
                    job_id,
                    JobState.FAILED,
                    actor="job_worker",
                    reason=err_text,
                )

    async def _run_chat_job(self, job: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            prompt = str(payload.get("prompt") or payload.get("input") or "").strip()
            if not prompt:
                raise ValueError("Chat job payload requires 'messages' or 'prompt'")
            messages = []
            if payload.get("system_prompt"):
                messages.append({"role": "system", "content": str(payload["system_prompt"])})
            messages.append({"role": "user", "content": prompt})

        req_payload: dict[str, Any] = {
            "messages": messages,
        }
        model = job.get("requested_model") or payload.get("model")
        if model:
            req_payload["model"] = str(model)
        if "temperature" in payload:
            req_payload["temperature"] = payload["temperature"]
        if "max_tokens" in payload:
            req_payload["max_tokens"] = payload["max_tokens"]

        resp, meta = await self.gateway.chat_completion(
            req_payload,
            workload_class=str(job.get("workload_class", "project")),
            workspace=str(job.get("workspace", "[Home]")),
            request_allow_cloud=bool(payload.get("allow_cloud", False)),
            request_timeout_seconds=float(job["timeout_seconds"]) if job.get("timeout_seconds") else None,
        )
        content = ""
        choices = resp.get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = str(msg.get("content") or "")

        result = {
            "content": content,
            "model": resp.get("model") or meta.get("model"),
            "usage": resp.get("usage") or {},
        }
        return await self.jobs.transition_job(
            str(job["id"]),
            JobState.SUCCEEDED,
            actor="job_worker",
            result=result,
            selected_resource_id=str(meta.get("resource_id") or "") or None,
            routing_reason=str(meta.get("routing_reason") or "") or None,
        )

    async def _run_pipeline_job(self, job: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        pipe_spec = dict(payload)
        pipe_spec.setdefault("name", f"Job {job['id']}")
        pipe_spec.setdefault("workspace", job.get("workspace", "[Home]"))
        pipe_spec.setdefault("priority", job.get("priority", 50))
        if job.get("requested_model") and "model" not in pipe_spec:
            pipe_spec["model"] = job["requested_model"]
        pipe = await self.pipelines.create_pipeline(
            pipe_spec,
            actor=f"job:{job['id']}",
            auto_start=False,
        )
        completed = await self.pipelines.run_pipeline(str(pipe["id"]))
        state = str(completed["state"])
        result = {
            "pipeline_id": completed["id"],
            "state": state,
            "summary": completed.get("summary"),
        }
        if state == PipelineState.SUCCEEDED.value:
            return await self.jobs.transition_job(
                str(job["id"]),
                JobState.SUCCEEDED,
                actor="job_worker",
                result=result,
            )
        return await self.jobs.transition_job(
            str(job["id"]),
            JobState.FAILED,
            actor="job_worker",
            reason=str(completed.get("error_text") or f"Pipeline ended in state {state}"),
            result=result,
        )

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="job-worker")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                processed = await self.process_next()
                if processed is not None:
                    continue
            except Exception as exc:
                logger.warning("JobWorker error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_seconds)
            except TimeoutError:
                pass
