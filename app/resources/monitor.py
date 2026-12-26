"""Background health monitoring loop for active resources (Section 21)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging

from app.resources.service import ResourceService
from app.safety.redaction import get_redactor
from app.schemas import ResourceState, utc_now_iso
from app.workers.events import EventBus

logger = logging.getLogger(__name__)


class HealthMonitor:
    """Periodically polls enabled resources and persists health_results."""

    def __init__(
        self,
        resources: ResourceService,
        events: EventBus,
        *,
        interval_seconds: float = 20.0,
    ) -> None:
        self.resources = resources
        self.events = events
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="health-monitor")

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
                await self.poll_once()
            except Exception as exc:
                logger.warning("Health monitor cycle error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_seconds)
            except TimeoutError:
                pass

    async def poll_once(self) -> list[dict[str, object]]:
        results: list[dict[str, object]] = []
        all_resources = await self.resources.list_resources()
        for res in all_resources:
            if not res["enabled"] or res["state"] == ResourceState.DISABLED.value:
                continue
            adapter = await self.resources.build_adapter(res)
            try:
                hc = await adapter.readiness_check()
            finally:
                await adapter.close()

            now = utc_now_iso()
            error_text = get_redactor().redact_text(hc.error) if hc.error else None

            if res["paused"] or res["state"] == ResourceState.PAUSED.value:
                new_state = ResourceState.PAUSED
            elif res["state"] == ResourceState.DRAINING.value:
                new_state = ResourceState.DRAINING
            elif hc.healthy and hc.models_available:
                new_state = ResourceState.HEALTHY
            elif hc.healthy and not hc.models_available:
                new_state = ResourceState.DEGRADED
            else:
                new_state = ResourceState.UNAVAILABLE

            prev_state = res["state"]
            await self.resources.db.execute(
                """
                UPDATE resources
                SET state = ?, last_health_check_at = ?, last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_state.value, now, error_text, now, res["id"]),
            )
            await self.resources.db.execute_insert_rowid(
                """
                INSERT INTO health_results (
                    resource_id, state, network_reachable, backend_ready,
                    models_available, latency_ms, error, details_json, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    res["id"],
                    new_state.value,
                    1 if hc.network_reachable else 0,
                    1 if hc.backend_ready else 0,
                    1 if hc.models_available else 0,
                    hc.latency_ms,
                    error_text,
                    json.dumps(hc.details, default=str),
                    now,
                ),
            )
            item = {
                "resource_id": res["id"],
                "previous_state": prev_state,
                "state": new_state.value,
                "latency_ms": hc.latency_ms,
                "error": error_text,
            }
            results.append(item)
            if prev_state != new_state.value:
                await self.events.publish("resource.health_changed", item)
        return results
