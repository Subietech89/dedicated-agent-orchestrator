"""Audit logging service persisting redacted records for all mutating actions."""

from __future__ import annotations

import json
import uuid
from typing import Any

from app.database.sqlite import SQLitePersistenceBackend
from app.logging import request_id_var
from app.safety.redaction import get_redactor
from app.schemas import Principal, utc_now_iso


class AuditService:
    def __init__(self, db: SQLitePersistenceBackend) -> None:
        self.db = db

    async def record(
        self,
        *,
        action: str,
        actor: Principal | str = "system",
        actor_type: str | None = None,
        scope: str = "",
        target_type: str = "",
        target_id: str = "",
        status: str = "success",
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if isinstance(actor, Principal):
            actor_name = actor.name
            resolved_type = actor_type or actor.actor_type
            resolved_scope = scope or ",".join(s.value for s in actor.scopes)
        else:
            actor_name = actor
            resolved_type = actor_type or "system"
            resolved_scope = scope

        redacted_details = get_redactor().redact_value(details or {})
        entry = {
            "id": f"aud_{uuid.uuid4().hex[:14]}",
            "actor": actor_name,
            "actor_type": resolved_type,
            "scope": resolved_scope,
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "request_id": request_id_var.get(),
            "status": status,
            "details_json": json.dumps(redacted_details, default=str),
            "created_at": utc_now_iso(),
        }
        await self.db.save("audit_events", entry)
        return self._deserialize(entry)

    async def list_events(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        action: str | None = None,
        actor: str | None = None,
        target_type: str | None = None,
    ) -> list[dict[str, Any]]:
        filters: dict[str, Any] = {}
        if action:
            filters["action"] = action
        if actor:
            filters["actor"] = actor
        if target_type:
            filters["target_type"] = target_type
        rows = await self.db.list(
            "audit_events",
            filters=filters or None,
            order_by="created_at DESC",
            limit=limit,
            offset=offset,
        )
        return [self._deserialize(r) for r in rows]

    @staticmethod
    def _deserialize(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "actor": row["actor"],
            "actor_type": row["actor_type"],
            "scope": row["scope"],
            "action": row["action"],
            "target_type": row["target_type"],
            "target_id": row["target_id"],
            "request_id": row["request_id"],
            "status": row["status"],
            "details": json.loads(row["details_json"]) if row.get("details_json") else {},
            "created_at": row["created_at"],
        }
