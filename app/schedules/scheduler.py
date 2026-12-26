"""Configurable cron/interval scheduler respecting DAILY_SCHEDULE and PROJECT_MODE (Section 17)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from croniter import croniter  # type: ignore[import-untyped]

from app.audit.service import AuditService
from app.database.sqlite import SQLitePersistenceBackend
from app.jobs.service import JobService
from app.modes.controller import ModeController
from app.schemas import Principal, utc_now_iso
from app.workers.events import EventBus

logger = logging.getLogger(__name__)


def compute_next_run(expression: str, expression_type: str, *, base_time: datetime | None = None) -> str:
    now = base_time or datetime.now(UTC)
    if expression_type == "interval":
        seconds = max(10, int(expression))
        return (now + timedelta(seconds=seconds)).isoformat()
    if expression_type == "cron":
        if not croniter.is_valid(expression):
            raise ValueError(f"Invalid cron expression: {expression!r}")
        it = croniter(expression, now)
        next_dt: datetime = it.get_next(datetime)
        if next_dt.tzinfo is None:
            next_dt = next_dt.replace(tzinfo=UTC)
        return next_dt.isoformat()
    raise ValueError(f"Unsupported schedule expression_type: {expression_type!r}")


class SchedulerService:
    def __init__(
        self,
        db: SQLitePersistenceBackend,
        mode: ModeController,
        jobs: JobService,
        audit: AuditService,
        events: EventBus,
    ) -> None:
        self.db = db
        self.mode = mode
        self.jobs = jobs
        self.audit = audit
        self.events = events
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def create_schedule(
        self,
        data: dict[str, Any],
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        expr = str(data["expression"]).strip()
        expr_type = str(data.get("expression_type", "interval")).strip().lower()
        next_run = compute_next_run(expr, expr_type)
        sched_id = f"sch_{uuid.uuid4().hex[:10]}"
        now = utc_now_iso()
        record = {
            "id": sched_id,
            "name": str(data["name"]).strip(),
            "target_type": str(data.get("target_type", "job")),
            "target_payload_json": json.dumps(data.get("target_payload", {})),
            "workspace": str(data.get("workspace", "[Home]")),
            "priority": int(data.get("priority", 20)),
            "allowed_modes_json": json.dumps(data.get("allowed_modes", ["DAILY_SCHEDULE"])),
            "expression": expr,
            "expression_type": expr_type,
            "max_overlap": max(1, int(data.get("max_overlap", 1))),
            "retry_limit": max(0, int(data.get("retry_limit", 1))),
            "enabled": 1 if data.get("enabled", True) else 0,
            "last_run_at": None,
            "next_run_at": next_run,
            "last_status": None,
            "created_at": now,
            "updated_at": now,
        }
        await self.db.save("schedules", record)
        result = self.deserialize(record)
        await self.audit.record(
            action="schedule.create",
            actor=actor,
            target_type="schedule",
            target_id=sched_id,
            details={"name": result["name"], "expression": expr, "expression_type": expr_type},
        )
        return result

    async def list_schedules(self) -> list[dict[str, Any]]:
        rows = await self.db.list("schedules", order_by="created_at DESC")
        return [self.deserialize(r) for r in rows]

    async def update_schedule(
        self,
        schedule_id: str,
        updates: dict[str, Any],
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        row = await self.db.get("schedules", schedule_id)
        if row is None:
            raise KeyError(f"Schedule not found: {schedule_id}")
        if "enabled" in updates:
            row["enabled"] = 1 if updates["enabled"] else 0
        if "expression" in updates or "expression_type" in updates:
            expr = str(updates.get("expression", row["expression"]))
            expr_type = str(updates.get("expression_type", row["expression_type"]))
            row["next_run_at"] = compute_next_run(expr, expr_type)
            row["expression"] = expr
            row["expression_type"] = expr_type
        if "allowed_modes" in updates:
            row["allowed_modes_json"] = json.dumps(updates["allowed_modes"])
        if "priority" in updates:
            row["priority"] = int(updates["priority"])
        row["updated_at"] = utc_now_iso()
        await self.db.save("schedules", row)
        await self.audit.record(
            action="schedule.update",
            actor=actor,
            target_type="schedule",
            target_id=schedule_id,
            details={"fields": sorted(updates.keys())},
        )
        return self.deserialize(row)

    async def delete_schedule(self, schedule_id: str, *, actor: Principal | str = "system") -> bool:
        deleted = await self.db.delete("schedules", schedule_id)
        if deleted:
            await self.audit.record(
                action="schedule.delete",
                actor=actor,
                target_type="schedule",
                target_id=schedule_id,
            )
        return deleted

    async def tick(self) -> list[dict[str, Any]]:
        now_dt = datetime.now(UTC)
        now_iso = now_dt.isoformat()
        mode = await self.mode.get_mode()
        current_mode = str(mode["current_mode"])
        triggered: list[dict[str, Any]] = []

        for sched in await self.list_schedules():
            if not sched["enabled"]:
                continue
            next_str = sched.get("next_run_at")
            if not next_str:
                continue
            if datetime.fromisoformat(str(next_str)) > now_dt:
                continue
            if current_mode not in sched["allowed_modes"]:
                await self.db.execute(
                    "UPDATE schedules SET last_status = ?, updated_at = ? WHERE id = ?",
                    (f"deferred_in_{current_mode}", now_iso, sched["id"]),
                )
                continue

            job = await self.jobs.create_job(
                {
                    "request_type": f"scheduled:{sched['target_type']}",
                    "workspace": sched["workspace"],
                    "priority": sched["priority"],
                    "workload_class": "background",
                    "max_retries": sched["retry_limit"],
                    "payload": sched["target_payload"],
                },
                actor=f"schedule:{sched['name']}",
            )
            next_run = compute_next_run(sched["expression"], sched["expression_type"], base_time=now_dt)
            await self.db.execute(
                """
                UPDATE schedules
                SET last_run_at = ?, next_run_at = ?, last_status = ?, updated_at = ?
                WHERE id = ?
                """,
                (now_iso, next_run, f"triggered:{job['id']}", now_iso, sched["id"]),
            )
            await self.events.publish("schedule.triggered", {"schedule_id": sched["id"], "job_id": job["id"]})
            triggered.append({"schedule_id": sched["id"], "job_id": job["id"]})
        return triggered

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="scheduler")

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
                await self.tick()
            except Exception as exc:
                logger.warning("Scheduler tick error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=15.0)
            except TimeoutError:
                pass

    @staticmethod
    def deserialize(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "target_type": row["target_type"],
            "target_payload": json.loads(row.get("target_payload_json") or "{}"),
            "workspace": row.get("workspace", "[Home]"),
            "priority": int(row.get("priority", 20)),
            "allowed_modes": json.loads(row.get("allowed_modes_json") or '["DAILY_SCHEDULE"]'),
            "expression": row["expression"],
            "expression_type": row["expression_type"],
            "max_overlap": int(row.get("max_overlap", 1)),
            "retry_limit": int(row.get("retry_limit", 1)),
            "enabled": bool(row.get("enabled", 1)),
            "last_run_at": row.get("last_run_at"),
            "next_run_at": row.get("next_run_at"),
            "last_status": row.get("last_status"),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
