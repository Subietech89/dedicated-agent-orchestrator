"""Durable job manager with idempotency, pause/resume/cancel/retry, callbacks, and restart recovery (Section 14)."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from app.audit.service import AuditService
from app.callbacks.base import CallbackProvider
from app.database.sqlite import SQLitePersistenceBackend
from app.modes.controller import ModeController
from app.safety.redaction import get_redactor
from app.schemas import JobState, Principal, utc_now_iso, validate_job_transition
from app.workers.events import EventBus

logger = logging.getLogger(__name__)


class JobService:
    """Manages durable job lifecycle, project-vs-background deferral, callbacks, and crash recovery."""

    def __init__(
        self,
        db: SQLitePersistenceBackend,
        mode: ModeController,
        audit: AuditService,
        events: EventBus,
        *,
        callbacks: CallbackProvider | None = None,
    ) -> None:
        self.db = db
        self.mode = mode
        self.audit = audit
        self.events = events
        self.callbacks = callbacks

    async def recover_on_startup(self) -> int:
        """Recover orphaned RUNNING jobs left over from an unexpected restart."""
        orphans = await self.db.fetch_all(
            "SELECT * FROM jobs WHERE state = ?",
            (JobState.RUNNING.value,),
        )
        now = utc_now_iso()
        for row in orphans:
            await self.db.execute(
                """
                UPDATE jobs
                SET state = ?, error_text = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    JobState.PAUSED.value,
                    "Recovered after orchestrator restart; review and retry or resume.",
                    now,
                    row["id"],
                ),
            )
            await self.audit.record(
                action="job.recovered_after_restart",
                actor="system",
                target_type="job",
                target_id=str(row["id"]),
                details={"previous_state": JobState.RUNNING.value, "new_state": JobState.PAUSED.value},
            )
        return len(orphans)

    async def create_job(
        self,
        data: dict[str, Any],
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        idem_key = data.get("idempotency_key")
        if idem_key:
            existing = await self.db.fetch_one(
                "SELECT * FROM jobs WHERE idempotency_key = ?",
                (str(idem_key),),
            )
            if existing is not None:
                return self.deserialize(existing)

        raw_callback = data.get("callback_url")
        callback_url: str | None = None
        if raw_callback is not None and str(raw_callback).strip():
            candidate = str(raw_callback).strip()
            if self.callbacks is not None:
                callback_url = self.callbacks.validate_destination(candidate)
            else:
                callback_url = candidate

        workload_class = str(data.get("workload_class", "project")).lower()
        allows_bg = await self.mode.allows_background_work()
        initial_state = JobState.QUEUED
        error_text: str | None = None
        if workload_class == "background" and not allows_bg:
            from app.modes.controller import PREEMPT_REASON

            initial_state = JobState.PAUSED
            error_text = PREEMPT_REASON

        job_id = f"job_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        payload = get_redactor().redact_value(data.get("payload", {}))
        record = {
            "id": job_id,
            "idempotency_key": str(idem_key) if idem_key else None,
            "request_type": str(data.get("request_type", "generic")),
            "workspace": str(data.get("workspace", "[Home]")),
            "priority": int(data.get("priority", 20 if workload_class == "background" else 80)),
            "workload_class": workload_class,
            "requested_model": data.get("requested_model"),
            "selected_resource_id": None,
            "routing_reason": None,
            "state": initial_state.value,
            "retry_count": 0,
            "max_retries": max(0, int(data.get("max_retries", 1))),
            "timeout_seconds": float(data.get("timeout_seconds", 120.0)),
            "payload_json": json.dumps(payload, default=str),
            "result_ref": None,
            "result_json": None,
            "callback_url": callback_url,
            "error_text": error_text,
            "audit_metadata_json": json.dumps(
                {"actor": actor.name if isinstance(actor, Principal) else actor}
            ),
            "created_at": now,
            "started_at": None,
            "completed_at": None,
            "updated_at": now,
        }
        await self.db.save("jobs", record)
        result = self.deserialize(record)
        await self.audit.record(
            action="job.create",
            actor=actor,
            target_type="job",
            target_id=job_id,
            details={
                "workload_class": workload_class,
                "state": initial_state.value,
                "has_callback": bool(callback_url),
            },
        )
        await self.events.publish("job.created", result)
        return result

    async def get_job(self, job_id: str) -> dict[str, Any] | None:
        row = await self.db.get("jobs", job_id)
        return self.deserialize(row) if row else None

    async def list_jobs(
        self,
        *,
        state: str | None = None,
        workspace: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        filters: dict[str, Any] = {}
        if state:
            filters["state"] = state
        if workspace:
            filters["workspace"] = workspace
        rows = await self.db.list(
            "jobs",
            filters=filters or None,
            order_by="created_at DESC",
            limit=limit,
        )
        return [self.deserialize(r) for r in rows]

    async def transition_job(
        self,
        job_id: str,
        target_state: JobState,
        *,
        actor: Principal | str = "system",
        reason: str = "",
        increment_retry: bool = False,
        result: dict[str, Any] | None = None,
        selected_resource_id: str | None = None,
        routing_reason: str | None = None,
        dispatch_callback: bool = True,
    ) -> dict[str, Any]:
        row = await self.db.get("jobs", job_id)
        if row is None:
            raise KeyError(f"Job not found: {job_id}")
        current = JobState(str(row["state"]))
        validate_job_transition(current, target_state)
        now = utc_now_iso()
        row["state"] = target_state.value
        if increment_retry:
            row["retry_count"] = int(row.get("retry_count", 0)) + 1
        if reason:
            row["error_text"] = get_redactor().redact_text(reason)
        if result is not None:
            row["result_json"] = json.dumps(get_redactor().redact_value(result), default=str)
        if selected_resource_id is not None:
            row["selected_resource_id"] = selected_resource_id
        if routing_reason is not None:
            row["routing_reason"] = routing_reason
        if target_state == JobState.RUNNING and not row.get("started_at"):
            row["started_at"] = now
        if target_state in (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELED):
            row["completed_at"] = now
        elif target_state == JobState.QUEUED:
            row["completed_at"] = None
        row["updated_at"] = now
        await self.db.save("jobs", row)
        result_dict = self.deserialize(row)
        await self.audit.record(
            action=f"job.{target_state.value.lower()}",
            actor=actor,
            target_type="job",
            target_id=job_id,
            details={"previous_state": current.value, "new_state": target_state.value, "reason": reason},
        )
        await self.events.publish(f"job.{target_state.value.lower()}", result_dict)

        if (
            dispatch_callback
            and target_state in (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELED)
            and row.get("callback_url")
            and self.callbacks is not None
        ):
            await self._dispatch_callback(result_dict, target_state)
        return result_dict

    async def _dispatch_callback(self, job: dict[str, Any], target_state: JobState) -> None:
        assert self.callbacks is not None
        callback_url = str(job["callback_url"])
        event_type = f"job.{target_state.value.lower()}"
        payload = {
            "event": event_type,
            "job_id": job["id"],
            "idempotency_key": job.get("idempotency_key"),
            "request_type": job.get("request_type"),
            "workspace": job.get("workspace"),
            "workload_class": job.get("workload_class"),
            "state": job["state"],
            "selected_resource_id": job.get("selected_resource_id"),
            "result": job.get("result"),
            "error_text": job.get("error_text"),
            "completed_at": job.get("completed_at"),
        }
        try:
            await self.callbacks.send_result(
                callback_url,
                payload,
                idempotency_key=f"job:{job['id']}:{target_state.value.lower()}",
                target_type="job",
                target_id=str(job["id"]),
                event_type=event_type,
            )
        except Exception as exc:
            logger.warning("Failed to dispatch callback for job %s: %s", job["id"], exc)

    async def queue_summary(self) -> dict[str, int]:
        rows = await self.db.fetch_all("SELECT state, COUNT(*) AS cnt FROM jobs GROUP BY state")
        summary = {s.value: 0 for s in JobState}
        for r in rows:
            summary[str(r["state"])] = int(r["cnt"])
        return summary

    @staticmethod
    def deserialize(row: dict[str, Any]) -> dict[str, Any]:
        result_raw = row.get("result_json")
        return {
            "id": row["id"],
            "idempotency_key": row.get("idempotency_key"),
            "request_type": row["request_type"],
            "workspace": row.get("workspace", "[Home]"),
            "priority": int(row.get("priority", 50)),
            "workload_class": row.get("workload_class", "project"),
            "requested_model": row.get("requested_model"),
            "selected_resource_id": row.get("selected_resource_id"),
            "routing_reason": row.get("routing_reason"),
            "state": row["state"],
            "retry_count": int(row.get("retry_count", 0)),
            "max_retries": int(row.get("max_retries", 0)),
            "timeout_seconds": row.get("timeout_seconds"),
            "payload": json.loads(row.get("payload_json") or "{}"),
            "result_ref": row.get("result_ref"),
            "result": json.loads(result_raw) if result_raw else None,
            "callback_url": row.get("callback_url"),
            "error_text": row.get("error_text"),
            "audit_metadata": json.loads(row.get("audit_metadata_json") or "{}"),
            "created_at": row["created_at"],
            "started_at": row.get("started_at"),
            "completed_at": row.get("completed_at"),
            "updated_at": row["updated_at"],
        }
