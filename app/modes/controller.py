"""Persisted mode controller managing DAILY_SCHEDULE, PROJECT_MODE, true preemption & auto-resume (Section 16)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from typing import Any

from app.audit.service import AuditService
from app.database.sqlite import SQLitePersistenceBackend
from app.schemas import JobState, OrchestratorMode, PipelineState, Principal, utc_now_iso
from app.workers.events import EventBus

logger = logging.getLogger(__name__)

_SINGLETON_ID = "default"
PREEMPT_REASON = "preempted_by_project_mode"


class ModeController:
    """Persists mode transitions, preempts background work during PROJECT_MODE, and auto-resumes when idle."""

    def __init__(
        self,
        db: SQLitePersistenceBackend,
        audit: AuditService,
        events: EventBus,
        *,
        default_grace_period_seconds: int = 300,
    ) -> None:
        self.db = db
        self.audit = audit
        self.events = events
        self.default_grace_period_seconds = default_grace_period_seconds
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def initialize(self) -> dict[str, Any]:
        existing = await self.db.get("system_mode", _SINGLETON_ID)
        if existing is not None:
            return await self._enrich(self._deserialize(existing))
        now = utc_now_iso()
        record = {
            "id": _SINGLETON_ID,
            "current_mode": OrchestratorMode.DAILY_SCHEDULE.value,
            "manual_override": 0,
            "reason": "initial startup",
            "grace_period_seconds": self.default_grace_period_seconds,
            "last_project_activity_at": None,
            "changed_by": "system",
            "changed_at": now,
            "updated_at": now,
        }
        await self.db.save("system_mode", record)
        return await self._enrich(self._deserialize(record))

    async def get_mode(self) -> dict[str, Any]:
        row = await self.db.get("system_mode", _SINGLETON_ID)
        if row is None:
            return await self.initialize()
        return await self._enrich(self._deserialize(row))

    async def _enrich(self, mode: dict[str, Any]) -> dict[str, Any]:
        preempted_row = await self.db.fetch_one(
            "SELECT COUNT(*) AS cnt FROM jobs WHERE workload_class = 'background' AND state = ? AND error_text = ?",
            (JobState.PAUSED.value, PREEMPT_REASON),
        )
        mode["preempted_background_count"] = int(preempted_row["cnt"]) if preempted_row else 0
        idle_remaining: int | None = None
        if mode["current_mode"] == OrchestratorMode.PROJECT_MODE.value and not mode["manual_override"]:
            last_act_str = mode.get("last_project_activity_at") or mode.get("changed_at")
            if last_act_str:
                try:
                    last_act = datetime.fromisoformat(str(last_act_str))
                    elapsed = (datetime.now(UTC) - last_act).total_seconds()
                    idle_remaining = max(0, int(float(mode["grace_period_seconds"]) - elapsed))
                except ValueError:
                    idle_remaining = None
        mode["idle_seconds_remaining"] = idle_remaining
        return mode

    async def _preempt_background_jobs(self, *, actor: Principal | str) -> int:
        rows = await self.db.fetch_all(
            "SELECT id FROM jobs WHERE workload_class = 'background' AND state = ?",
            (JobState.QUEUED.value,),
        )
        if not rows:
            return 0
        now = utc_now_iso()
        await self.db.execute(
            "UPDATE jobs SET state = ?, error_text = ?, updated_at = ? WHERE workload_class = 'background' AND state = ?",
            (JobState.PAUSED.value, PREEMPT_REASON, now, JobState.QUEUED.value),
        )
        count = len(rows)
        await self.events.publish("mode.background_preempted", {"count": count, "reason": PREEMPT_REASON})
        await self.audit.record(
            action="mode.preempt_background",
            actor=actor,
            target_type="jobs",
            target_id="background_queue",
            details={"count": count},
        )
        return count

    async def _resume_preempted_background_jobs(self, *, actor: Principal | str) -> int:
        rows = await self.db.fetch_all(
            "SELECT id FROM jobs WHERE workload_class = 'background' AND state = ? AND error_text = ?",
            (JobState.PAUSED.value, PREEMPT_REASON),
        )
        if not rows:
            return 0
        now = utc_now_iso()
        await self.db.execute(
            "UPDATE jobs SET state = ?, error_text = NULL, updated_at = ? WHERE workload_class = 'background' AND state = ? AND error_text = ?",
            (JobState.QUEUED.value, now, JobState.PAUSED.value, PREEMPT_REASON),
        )
        count = len(rows)
        await self.events.publish("mode.background_resumed", {"count": count})
        await self.audit.record(
            action="mode.resume_background",
            actor=actor,
            target_type="jobs",
            target_id="background_queue",
            details={"count": count},
        )
        return count

    async def set_mode(
        self,
        mode: OrchestratorMode | str,
        *,
        manual_override: bool | None = None,
        reason: str = "",
        grace_period_seconds: int | None = None,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        target = OrchestratorMode(str(mode))
        current = await self.get_mode()
        now = utc_now_iso()
        override_flag = current["manual_override"] if manual_override is None else manual_override
        grace = (
            current["grace_period_seconds"]
            if grace_period_seconds is None
            else max(0, int(grace_period_seconds))
        )
        actor_name = actor.name if isinstance(actor, Principal) else actor
        last_activity = current["last_project_activity_at"]
        if target == OrchestratorMode.PROJECT_MODE:
            last_activity = now

        record = {
            "id": _SINGLETON_ID,
            "current_mode": target.value,
            "manual_override": 1 if override_flag else 0,
            "reason": reason or f"switched to {target.value}",
            "grace_period_seconds": grace,
            "last_project_activity_at": last_activity,
            "changed_by": actor_name,
            "changed_at": now,
            "updated_at": now,
        }
        await self.db.save("system_mode", record)

        if target == OrchestratorMode.PROJECT_MODE:
            await self._preempt_background_jobs(actor=actor)
        elif target == OrchestratorMode.DAILY_SCHEDULE:
            await self._resume_preempted_background_jobs(actor=actor)

        result = await self._enrich(self._deserialize(record))
        await self.audit.record(
            action="mode.change",
            actor=actor,
            target_type="system_mode",
            target_id=_SINGLETON_ID,
            details={
                "previous_mode": current["current_mode"],
                "current_mode": target.value,
                "manual_override": bool(override_flag),
                "grace_period_seconds": grace,
                "reason": record["reason"],
                "preempted_background_count": result["preempted_background_count"],
            },
        )
        await self.events.publish("mode.changed", result)
        return result

    async def record_project_activity(
        self,
        *,
        enter_project_mode: bool = True,
        actor: Principal | str = "system",
        reason: str = "project workload started",
    ) -> dict[str, Any]:
        current = await self.get_mode()
        now = utc_now_iso()
        if enter_project_mode and current["current_mode"] != OrchestratorMode.PROJECT_MODE.value:
            return await self.set_mode(
                OrchestratorMode.PROJECT_MODE,
                manual_override=False,
                reason=reason,
                actor=actor,
            )
        await self.db.execute(
            "UPDATE system_mode SET last_project_activity_at = ?, updated_at = ? WHERE id = ?",
            (now, now, _SINGLETON_ID),
        )
        # Ensure any newly queued background jobs are also preempted while active
        if current["current_mode"] == OrchestratorMode.PROJECT_MODE.value:
            await self._preempt_background_jobs(actor=actor)
        return await self.get_mode()

    async def allows_background_work(self) -> bool:
        mode = await self.get_mode()
        return str(mode["current_mode"]) == OrchestratorMode.DAILY_SCHEDULE.value

    async def check_auto_return(self) -> dict[str, Any] | None:
        """Return to DAILY_SCHEDULE if idle conditions & grace period are satisfied."""
        mode = await self.get_mode()
        if mode["current_mode"] != OrchestratorMode.PROJECT_MODE.value:
            return None
        if mode["manual_override"]:
            return None

        active_jobs = await self.db.fetch_one(
            """
            SELECT COUNT(*) AS cnt FROM jobs
            WHERE workload_class = 'project'
              AND state IN (?, ?, ?)
            """,
            (JobState.QUEUED.value, JobState.RUNNING.value, JobState.RETRYING.value),
        )
        active_pipes = await self.db.fetch_one(
            """
            SELECT COUNT(*) AS cnt FROM pipelines
            WHERE state IN (?, ?, ?, ?)
            """,
            (
                PipelineState.QUEUED.value,
                PipelineState.RUNNING.value,
                PipelineState.RETRYING.value,
                PipelineState.WAITING.value,
            ),
        )
        if (active_jobs and int(active_jobs["cnt"]) > 0) or (active_pipes and int(active_pipes["cnt"]) > 0):
            return None

        last_act_str = mode.get("last_project_activity_at") or mode.get("changed_at")
        if not last_act_str:
            return None
        last_act = datetime.fromisoformat(str(last_act_str))
        elapsed = (datetime.now(UTC) - last_act).total_seconds()
        if elapsed < float(mode["grace_period_seconds"]):
            return None

        return await self.set_mode(
            OrchestratorMode.DAILY_SCHEDULE,
            manual_override=False,
            reason=f"auto-return after {int(elapsed)}s idle grace period",
            actor="mode-controller",
        )

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="mode-controller")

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
                await self.check_auto_return()
            except Exception as exc:
                logger.warning("Mode controller loop error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=15.0)
            except TimeoutError:
                pass

    @staticmethod
    def _deserialize(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "current_mode": row["current_mode"],
            "manual_override": bool(row.get("manual_override", 0)),
            "reason": row.get("reason", ""),
            "grace_period_seconds": int(row.get("grace_period_seconds", 300)),
            "last_project_activity_at": row.get("last_project_activity_at"),
            "changed_by": row.get("changed_by", "system"),
            "changed_at": row.get("changed_at"),
            "updated_at": row.get("updated_at"),
        }
