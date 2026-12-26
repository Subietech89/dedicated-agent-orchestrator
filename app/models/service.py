"""Model registry separating provider models, aliases, availability, and routing hints (Section 13)."""

from __future__ import annotations

import json
import time
from typing import Any

from app.audit.service import AuditService
from app.database.sqlite import SQLitePersistenceBackend
from app.schemas import Principal, ResourceState, utc_now_iso


class ModelRegistryService:
    def __init__(self, db: SQLitePersistenceBackend, audit: AuditService) -> None:
        self.db = db
        self.audit = audit

    async def list_all_models(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            """
            SELECT m.*, r.display_name AS resource_name, r.state AS resource_state,
                   r.enabled AS resource_enabled, r.paused AS resource_paused,
                   r.priority AS resource_priority
            FROM models m
            JOIN resources r ON r.id = m.resource_id
            ORDER BY r.priority DESC, m.provider_model_name ASC
            """
        )
        return [self._deserialize_model(r) for r in rows]

    async def list_available_models(self) -> list[dict[str, Any]]:
        """Return ONLY models currently available on eligible healthy/degraded resources."""
        rows = await self.db.fetch_all(
            """
            SELECT m.*, r.display_name AS resource_name, r.state AS resource_state,
                   r.provider_type, r.priority AS resource_priority
            FROM models m
            JOIN resources r ON r.id = m.resource_id
            WHERE m.enabled = 1
              AND r.enabled = 1
              AND r.paused = 0
              AND r.state IN (?, ?)
            ORDER BY r.priority DESC, m.provider_model_name ASC
            """,
            (ResourceState.HEALTHY.value, ResourceState.DEGRADED.value),
        )
        seen: dict[str, dict[str, Any]] = {}
        now_ts = int(time.time())
        for r in rows:
            name = str(r["provider_model_name"])
            if name not in seen:
                seen[name] = {
                    "id": name,
                    "object": "model",
                    "created": now_ts,
                    "owned_by": "orchestrator",
                    "resources": [r["resource_id"]],
                    "capabilities": json.loads(r.get("capabilities_json") or "{}"),
                }
            else:
                seen[name]["resources"].append(r["resource_id"])

        # Include enabled aliases whose target model is currently available
        aliases = await self.list_aliases()
        for alias in aliases:
            if alias["enabled"] and alias["target_model"] in seen:
                seen[alias["alias"]] = {
                    "id": alias["alias"],
                    "object": "model",
                    "created": now_ts,
                    "owned_by": "orchestrator-alias",
                    "alias_for": alias["target_model"],
                    "resources": seen[alias["target_model"]]["resources"],
                }
        return list(seen.values())

    async def set_model_enabled(
        self,
        model_id: str,
        enabled: bool,
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        row = await self.db.get("models", model_id)
        if row is None:
            raise KeyError(f"Model not found: {model_id}")
        row["enabled"] = 1 if enabled else 0
        row["updated_at"] = utc_now_iso()
        await self.db.save("models", row)
        await self.audit.record(
            action="model.update",
            actor=actor,
            target_type="model",
            target_id=model_id,
            details={"enabled": enabled},
        )
        return self._deserialize_model(row)

    async def upsert_alias(
        self,
        data: dict[str, Any],
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        alias = str(data["alias"]).strip()
        target_model = str(data["target_model"]).strip()
        if not alias or not target_model:
            raise ValueError("Alias and target_model are required")
        now = utc_now_iso()
        existing = await self.db.get("model_aliases", alias, pk="alias")
        record = {
            "alias": alias,
            "target_model": target_model,
            "preferred_resource_ids_json": json.dumps(data.get("preferred_resource_ids", [])),
            "fallback_resource_ids_json": json.dumps(data.get("fallback_resource_ids", [])),
            "required_capabilities_json": json.dumps(data.get("required_capabilities", [])),
            "enabled": 1 if data.get("enabled", True) else 0,
            "description": str(data.get("description", "")),
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
        await self.db.save("model_aliases", record, pk="alias")
        await self.audit.record(
            action="model_alias.upsert",
            actor=actor,
            target_type="model_alias",
            target_id=alias,
            details={"target_model": target_model},
        )
        return self._deserialize_alias(record)

    async def get_alias(self, alias: str) -> dict[str, Any] | None:
        row = await self.db.get("model_aliases", alias, pk="alias")
        return self._deserialize_alias(row) if row else None

    async def list_aliases(self) -> list[dict[str, Any]]:
        rows = await self.db.list("model_aliases", order_by="alias ASC")
        return [self._deserialize_alias(r) for r in rows]

    async def delete_alias(self, alias: str, *, actor: Principal | str = "system") -> bool:
        deleted = await self.db.delete("model_aliases", alias, pk="alias")
        if deleted:
            await self.audit.record(
                action="model_alias.delete",
                actor=actor,
                target_type="model_alias",
                target_id=alias,
            )
        return deleted

    @staticmethod
    def _deserialize_model(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "resource_id": row["resource_id"],
            "resource_name": row.get("resource_name"),
            "resource_state": row.get("resource_state"),
            "provider_model_name": row["provider_model_name"],
            "display_name": row["display_name"],
            "enabled": bool(row.get("enabled", 1)),
            "capabilities": json.loads(row.get("capabilities_json") or "{}"),
            "tags": json.loads(row.get("tags_json") or "[]"),
            "background_eligible": bool(row.get("background_eligible", 1)),
            "project_eligible": bool(row.get("project_eligible", 1)),
            "discovered_at": row["discovered_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _deserialize_alias(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "alias": row["alias"],
            "target_model": row["target_model"],
            "preferred_resource_ids": json.loads(row.get("preferred_resource_ids_json") or "[]"),
            "fallback_resource_ids": json.loads(row.get("fallback_resource_ids_json") or "[]"),
            "required_capabilities": json.loads(row.get("required_capabilities_json") or "[]"),
            "enabled": bool(row.get("enabled", 1)),
            "description": row.get("description", ""),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
