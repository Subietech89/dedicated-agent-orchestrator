"""Read-only Docker Socket Proxy diagnostics & approval-gated action proposals."""

from __future__ import annotations

import time
import uuid
from typing import Any

import httpx

from app.audit.service import AuditService
from app.database.sqlite import SQLitePersistenceBackend
from app.safety.redaction import get_redactor
from app.schemas import Principal, utc_now_iso
from app.workers.events import EventBus


def _strip_docker_mux(raw: bytes) -> str:
    """Strip Docker multiplexed stdout/stderr 8-byte stream framing if present."""
    if len(raw) < 8 or raw[0] not in (0, 1, 2):
        return raw.decode("utf-8", errors="replace")
    out = bytearray()
    pos = 0
    while pos + 8 <= len(raw):
        stream_type = raw[pos]
        if stream_type not in (0, 1, 2) or raw[pos + 1 : pos + 4] != b"\x00\x00\x00":
            return raw.decode("utf-8", errors="replace")
        size = int.from_bytes(raw[pos + 4 : pos + 8], "big")
        pos += 8
        out.extend(raw[pos : pos + size])
        pos += size
    return out.decode("utf-8", errors="replace")


class OpsDiagnosticsService:
    """Safe, read-only container diagnostics via docker-socket-proxy + approval-gated proposals."""

    def __init__(
        self,
        db: SQLitePersistenceBackend,
        audit: AuditService,
        events: EventBus,
        *,
        docker_proxy_url: str = "",
        allow_approved_actions: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.db = db
        self.audit = audit
        self.events = events
        self.docker_proxy_url = docker_proxy_url.strip().rstrip("/")
        self.allow_approved_actions = allow_approved_actions
        self._transport = transport

    @property
    def configured(self) -> bool:
        return bool(self.docker_proxy_url)

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.docker_proxy_url,
            timeout=10.0,
            transport=self._transport,
        )

    async def list_containers(self, *, all_containers: bool = True) -> dict[str, Any]:
        if not self.configured:
            return {
                "configured": False,
                "containers": [],
                "message": (
                    "Read-only Docker Socket Proxy not configured. Set ORCHESTRATOR_DOCKER_PROXY_URL "
                    "(e.g. http://docker-socket-proxy:2375 with POST=0) to enable live container diagnostics."
                ),
            }
        try:
            async with self._client() as client:
                resp = await client.get("/containers/json", params={"all": 1 if all_containers else 0})
                resp.raise_for_status()
                raw_items = resp.json()
        except httpx.HTTPError as exc:
            return {"configured": True, "containers": [], "error": get_redactor().redact_text(str(exc))}

        containers = [
            {
                "id": str(c.get("Id", ""))[:12],
                "names": [str(n).lstrip("/") for n in c.get("Names", [])],
                "image": c.get("Image", ""),
                "state": c.get("State", ""),
                "status": c.get("Status", ""),
            }
            for c in raw_items
            if isinstance(c, dict)
        ]
        return {"configured": True, "containers": containers}

    async def inspect_container(self, container_id: str) -> dict[str, Any]:
        if not self.configured:
            return {"configured": False, "error": "ORCHESTRATOR_DOCKER_PROXY_URL not configured"}
        try:
            async with self._client() as client:
                resp = await client.get(f"/containers/{container_id}/json")
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            return {"configured": True, "error": get_redactor().redact_text(str(exc))}

        state = data.get("State", {}) if isinstance(data.get("State"), dict) else {}
        return {
            "configured": True,
            "id": str(data.get("Id", ""))[:12],
            "name": str(data.get("Name", "")).lstrip("/"),
            "image": data.get("Config", {}).get("Image", "") if isinstance(data.get("Config"), dict) else "",
            "state": {
                "status": state.get("Status"),
                "running": state.get("Running"),
                "oom_killed": state.get("OOMKilled"),
                "exit_code": state.get("ExitCode"),
                "error": get_redactor().redact_text(str(state.get("Error", ""))),
                "restart_count": data.get("RestartCount", 0),
                "started_at": state.get("StartedAt"),
                "finished_at": state.get("FinishedAt"),
            },
            "mounts": [
                {"type": m.get("Type"), "source": m.get("Source"), "destination": m.get("Destination"), "rw": m.get("RW")}
                for m in data.get("Mounts", [])
                if isinstance(m, dict)
            ],
        }

    async def container_logs(self, container_id: str, *, tail: int = 100) -> dict[str, Any]:
        if not self.configured:
            return {"configured": False, "error": "ORCHESTRATOR_DOCKER_PROXY_URL not configured"}
        safe_tail = max(1, min(int(tail), 500))
        try:
            async with self._client() as client:
                resp = await client.get(
                    f"/containers/{container_id}/logs",
                    params={"stdout": 1, "stderr": 1, "tail": safe_tail},
                )
                resp.raise_for_status()
                text = _strip_docker_mux(resp.content)
        except httpx.HTTPError as exc:
            return {"configured": True, "error": get_redactor().redact_text(str(exc))}
        return {
            "configured": True,
            "container_id": container_id,
            "tail": safe_tail,
            "logs": get_redactor().redact_text(text),
        }

    async def check_service_health(self, url: str) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=True) as client:
                resp = await client.get(url)
            return {
                "url": url,
                "ok": resp.status_code < 400,
                "status_code": resp.status_code,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            }
        except httpx.HTTPError as exc:
            return {"url": url, "ok": False, "error": get_redactor().redact_text(str(exc))}

    # ── Approval-Gated Action Proposals ──

    async def propose_action(
        self,
        *,
        action_type: str,
        target: str,
        impact_summary: str,
        command_preview: str = "",
        rollback_note: str = "",
        proposed_by: str = "Docker Manager",
        project_id: str | None = None,
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        redactor = get_redactor()
        proposal_id = f"prp_{uuid.uuid4().hex[:10]}"
        now = utc_now_iso()
        record = {
            "id": proposal_id,
            "project_id": project_id,
            "thread_id": thread_id,
            "proposed_by": proposed_by,
            "action_type": action_type,
            "target": target,
            "impact_summary": redactor.redact_text(impact_summary),
            "command_preview": redactor.redact_text(command_preview),
            "rollback_note": redactor.redact_text(rollback_note),
            "status": "PENDING",
            "decided_by": None,
            "decided_at": None,
            "execution_result": None,
            "created_at": now,
            "updated_at": now,
        }
        await self.db.save("action_proposals", record)
        await self.events.publish("ops.proposal_created", record)
        await self.audit.record(
            action="ops.proposal_create",
            actor=proposed_by,
            target_type="action_proposal",
            target_id=proposal_id,
            details={"action_type": action_type, "target": target},
        )
        return record

    async def list_proposals(
        self,
        *,
        status: str | None = None,
        project_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        filters: dict[str, Any] = {}
        if status:
            filters["status"] = status.upper()
        if project_id:
            filters["project_id"] = project_id
        return await self.db.list(
            "action_proposals",
            filters=filters or None,
            order_by="created_at DESC",
            limit=limit,
        )

    async def approve_proposal(
        self,
        proposal_id: str,
        *,
        actor: Principal | str = "admin",
    ) -> dict[str, Any]:
        row = await self.db.get("action_proposals", proposal_id)
        if row is None:
            raise KeyError(f"Proposal not found: {proposal_id}")
        now = utc_now_iso()
        actor_name = actor.name if isinstance(actor, Principal) else actor

        if self.allow_approved_actions and row["action_type"] == "restart_container" and self.configured:
            try:
                async with self._client() as client:
                    resp = await client.post(f"/containers/{row['target']}/restart")
                    exec_result = f"Executed restart via proxy (HTTP {resp.status_code})"
                    status = "EXECUTED" if resp.status_code < 300 else "FAILED"
            except httpx.HTTPError as exc:
                exec_result = f"Execution failed: {exc}"
                status = "FAILED"
        else:
            status = "APPROVED"
            exec_result = (
                "Approved in advisory mode. Run command manually on host: "
                f"{row.get('command_preview') or f'docker restart {row['target']}'}"
            )

        row["status"] = status
        row["decided_by"] = actor_name
        row["decided_at"] = now
        row["execution_result"] = get_redactor().redact_text(exec_result)
        row["updated_at"] = now
        await self.db.save("action_proposals", row)
        await self.audit.record(
            action="ops.proposal_approve",
            actor=actor,
            target_type="action_proposal",
            target_id=proposal_id,
            details={"status": status, "target": row["target"]},
        )
        await self.events.publish("ops.proposal_updated", row)
        return row

    async def reject_proposal(
        self,
        proposal_id: str,
        *,
        reason: str = "rejected by operator",
        actor: Principal | str = "admin",
    ) -> dict[str, Any]:
        row = await self.db.get("action_proposals", proposal_id)
        if row is None:
            raise KeyError(f"Proposal not found: {proposal_id}")
        now = utc_now_iso()
        actor_name = actor.name if isinstance(actor, Principal) else actor
        row["status"] = "REJECTED"
        row["decided_by"] = actor_name
        row["decided_at"] = now
        row["execution_result"] = get_redactor().redact_text(reason)
        row["updated_at"] = now
        await self.db.save("action_proposals", row)
        await self.audit.record(
            action="ops.proposal_reject",
            actor=actor,
            target_type="action_proposal",
            target_id=proposal_id,
            details={"reason": reason},
        )
        await self.events.publish("ops.proposal_updated", row)
        return row
