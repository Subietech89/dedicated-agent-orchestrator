"""Persistent Brain Memory / Knowledge Base for agy failover continuity."""

from __future__ import annotations

import json
import uuid
from typing import Any

from app.audit.service import AuditService
from app.database.sqlite import SQLitePersistenceBackend
from app.safety.redaction import get_redactor
from app.schemas import Principal, utc_now_iso


class KnowledgeService:
    """Stores searchable topology, runbooks, incidents, service inventories, and decisions."""

    def __init__(self, db: SQLitePersistenceBackend, audit: AuditService) -> None:
        self.db = db
        self.audit = audit

    async def save_entry(
        self,
        data: dict[str, Any],
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        entry_id = str(data.get("id") or f"kno_{uuid.uuid4().hex[:10]}")
        existing = await self.db.get("knowledge_entries", entry_id)
        now = utc_now_iso()
        redactor = get_redactor()
        actor_name = actor.name if isinstance(actor, Principal) else actor
        source = str(data.get("source") or (actor.actor_type if isinstance(actor, Principal) else "manual"))

        record = {
            "id": entry_id,
            "category": str(data.get("category", "runbook")).lower(),
            "title": redactor.redact_text(str(data["title"]).strip()),
            "content": redactor.redact_text(str(data["content"])),
            "tags_json": json.dumps(data.get("tags", [])),
            "source": source,
            "project_id": data.get("project_id") or None,
            "created_by": actor_name,
            "created_at": str(existing["created_at"]) if existing else now,
            "updated_at": now,
        }
        await self.db.save("knowledge_entries", record)
        if source in ("mcp", "agy"):
            await self.record_sync(actor_name)
        await self.audit.record(
            action="knowledge.save",
            actor=actor,
            target_type="knowledge",
            target_id=entry_id,
            details={"category": record["category"], "title": record["title"], "source": source},
        )
        return self._deserialize(record)

    async def record_sync(self, actor_name: str) -> None:
        now = utc_now_iso()
        await self.db.save(
            "settings",
            {
                "key": "last_agy_sync",
                "value_json": json.dumps({"actor": actor_name, "synced_at": now}),
                "updated_at": now,
            },
            pk="key",
        )

    async def get_last_sync(self) -> dict[str, Any] | None:
        row = await self.db.get("settings", "last_agy_sync", pk="key")
        if row is None:
            return None
        return json.loads(row["value_json"])  # type: ignore[no-any-return]

    async def list_entries(
        self,
        *,
        category: str | None = None,
        project_id: str | None = None,
        query: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        filters: dict[str, Any] = {}
        if category:
            filters["category"] = category.lower()
        if project_id:
            filters["project_id"] = project_id
        rows = await self.db.list(
            "knowledge_entries",
            filters=filters or None,
            order_by="updated_at DESC",
            limit=limit,
        )
        items = [self._deserialize(r) for r in rows]
        if query and query.strip():
            q = query.strip().lower()
            items = [
                it
                for it in items
                if q in it["title"].lower()
                or q in it["content"].lower()
                or any(q in str(t).lower() for t in it["tags"])
            ]
        return items

    async def search(self, query: str, *, limit: int = 8) -> list[dict[str, Any]]:
        return await self.list_entries(query=query, limit=limit)

    async def delete_entry(self, entry_id: str, *, actor: Principal | str = "system") -> bool:
        deleted = await self.db.delete("knowledge_entries", entry_id)
        if deleted:
            await self.audit.record(
                action="knowledge.delete",
                actor=actor,
                target_type="knowledge",
                target_id=entry_id,
            )
        return deleted

    @staticmethod
    def _deserialize(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "category": row["category"],
            "title": row["title"],
            "content": row["content"],
            "tags": json.loads(row.get("tags_json") or "[]"),
            "source": row.get("source", "manual"),
            "project_id": row.get("project_id"),
            "created_by": row.get("created_by", "system"),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
