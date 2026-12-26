"""Resource registry, encrypted credential refs, and 6-step validation workflow (Sections 10-11)."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx

from app.adapters.base import ProviderConfig, ResourceProvider
from app.adapters.registry import AdapterRegistry
from app.audit.service import AuditService
from app.database.sqlite import SQLitePersistenceBackend
from app.safety.crypto import SecretCipher
from app.safety.redaction import get_redactor, mask_secret
from app.safety.ssrf import validate_http_url
from app.schemas import (
    NetworkLocation,
    Principal,
    ResourceState,
    utc_now_iso,
    validate_resource_transition,
)
from app.workers.events import EventBus


class ResourceService:
    """Manages compute resources, validation, explicit activation, pause/resume/drain/disable."""

    def __init__(
        self,
        db: SQLitePersistenceBackend,
        registry: AdapterRegistry,
        cipher: SecretCipher,
        audit: AuditService,
        events: EventBus,
        *,
        transport_factory: Any = None,
    ) -> None:
        self.db = db
        self.registry = registry
        self.cipher = cipher
        self.audit = audit
        self.events = events
        self._transport_factory = transport_factory

    # ── Provider credential refs (encrypted at rest, never returned raw) ──

    async def store_credential(
        self,
        ref: str,
        secret_value: str,
        *,
        description: str = "",
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        if not ref or not secret_value:
            raise ValueError("Both credential ref and secret value are required")
        get_redactor().register(secret_value)
        now = utc_now_iso()
        preview = mask_secret(secret_value)
        await self.db.save(
            "provider_credentials",
            {
                "ref": ref,
                "description": description,
                "encrypted_value": self.cipher.encrypt(secret_value),
                "masked_preview": preview,
                "created_at": now,
                "updated_at": now,
            },
            pk="ref",
        )
        await self.audit.record(
            action="credential.store",
            actor=actor,
            target_type="provider_credential",
            target_id=ref,
            details={"description": description, "masked_preview": preview},
        )
        return {"ref": ref, "description": description, "masked_preview": preview, "updated_at": now}

    async def list_credentials(self) -> list[dict[str, Any]]:
        rows = await self.db.list("provider_credentials", order_by="ref ASC")
        return [
            {
                "ref": r["ref"],
                "description": r["description"],
                "masked_preview": r["masked_preview"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    async def delete_credential(self, ref: str, *, actor: Principal | str = "system") -> bool:
        deleted = await self.db.delete("provider_credentials", ref, pk="ref")
        if deleted:
            await self.audit.record(
                action="credential.delete",
                actor=actor,
                target_type="provider_credential",
                target_id=ref,
            )
        return deleted

    async def resolve_api_key(self, auth_ref: str | None) -> str | None:
        if not auth_ref:
            return None
        row = await self.db.get("provider_credentials", auth_ref, pk="ref")
        if row is None:
            return None
        secret = self.cipher.decrypt(str(row["encrypted_value"]))
        get_redactor().register(secret)
        return secret

    # ── Adapter instantiation ──

    async def build_adapter(self, resource: dict[str, Any]) -> ResourceProvider:
        api_key = await self.resolve_api_key(resource.get("auth_ref"))
        cfg = ProviderConfig(
            resource_id=str(resource["id"]),
            provider_type=str(resource["provider_type"]),
            base_url=str(resource["base_url"]),
            health_url=resource.get("health_url"),
            api_key=api_key,
            tls_verify=bool(resource.get("tls_verify", True)),
        )
        transport: httpx.AsyncBaseTransport | None = None
        if self._transport_factory is not None:
            transport = self._transport_factory(resource)
        return self.registry.create(cfg, transport=transport)

    # ── Resource CRUD ──

    async def create_resource(
        self,
        data: dict[str, Any],
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        provider_type = str(data["provider_type"]).strip().lower()
        # Verify provider type is registered
        self.registry.is_cloud_provider(provider_type)
        if not any(t["provider_type"] == provider_type for t in self.registry.supported_types()):
            raise ValueError(f"Unsupported provider type: {provider_type!r}")

        base_url = validate_http_url(str(data["base_url"]), allow_private=True)
        raw_health = str(data["health_url"]).strip() if data.get("health_url") else ""
        if raw_health.startswith("/"):
            health_url: str | None = raw_health
        elif raw_health:
            health_url = validate_http_url(raw_health, allow_private=True)
        else:
            health_url = None
        network_loc = NetworkLocation(str(data.get("network_location", "local_docker"))).value
        resource_id = str(data.get("id") or f"res_{uuid.uuid4().hex[:10]}")
        now = utc_now_iso()

        # New resources ALWAYS start CONFIGURED and disabled until validated & explicitly activated.
        record = {
            "id": resource_id,
            "display_name": str(data["display_name"]).strip(),
            "provider_type": provider_type,
            "base_url": base_url,
            "health_url": health_url,
            "network_location": network_loc,
            "tls_verify": 1 if data.get("tls_verify", True) else 0,
            "auth_ref": data.get("auth_ref") or None,
            "declared_vram_gb": data.get("declared_vram_gb"),
            "is_gpu": 1 if data.get("is_gpu", False) else 0,
            "priority": int(data.get("priority", 50)),
            "max_concurrent_requests": max(1, int(data.get("max_concurrent_requests", 1))),
            "gpu_slot_limit": max(0, int(data.get("gpu_slot_limit", 1 if data.get("is_gpu") else 0))),
            "state": ResourceState.CONFIGURED.value,
            "enabled": 0,
            "paused": 1 if data.get("paused", False) else 0,
            "pause_reason": data.get("pause_reason"),
            "background_eligible": 1 if data.get("background_eligible", True) else 0,
            "project_eligible": 1 if data.get("project_eligible", True) else 0,
            "description": get_redactor().redact_text(str(data.get("description", ""))),
            "supported_models_json": json.dumps(data.get("supported_models", [])),
            "declared_capabilities_json": json.dumps(data.get("declared_capabilities", {})),
            "observed_capabilities_json": json.dumps({}),
            "tags_json": json.dumps(data.get("tags", [])),
            "last_health_check_at": None,
            "last_capability_check_at": None,
            "last_successful_request_at": None,
            "last_error": None,
            "created_at": now,
            "updated_at": now,
        }
        await self.db.save("resources", record)
        result = self.deserialize(record)
        await self.audit.record(
            action="resource.create",
            actor=actor,
            target_type="resource",
            target_id=resource_id,
            details={"display_name": result["display_name"], "provider_type": provider_type, "base_url": base_url},
        )
        await self.events.publish("resource.created", {"resource": result})
        return result

    async def get_resource(self, resource_id: str) -> dict[str, Any] | None:
        row = await self.db.get("resources", resource_id)
        return self.deserialize(row) if row else None

    async def list_resources(self) -> list[dict[str, Any]]:
        rows = await self.db.list("resources", order_by="priority DESC")
        return [self.deserialize(r) for r in rows]

    async def update_resource(
        self,
        resource_id: str,
        updates: dict[str, Any],
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        row = await self.db.get("resources", resource_id)
        if row is None:
            raise KeyError(f"Resource not found: {resource_id}")

        allowed_fields = {
            "display_name",
            "base_url",
            "health_url",
            "network_location",
            "tls_verify",
            "auth_ref",
            "declared_vram_gb",
            "is_gpu",
            "priority",
            "max_concurrent_requests",
            "gpu_slot_limit",
            "background_eligible",
            "project_eligible",
            "description",
            "tags",
            "declared_capabilities",
        }
        for key, value in updates.items():
            if key not in allowed_fields:
                continue
            if key == "base_url" and value is not None:
                row["base_url"] = validate_http_url(str(value), allow_private=True)
            elif key == "health_url":
                raw_h = str(value).strip() if value else ""
                if raw_h.startswith("/"):
                    row["health_url"] = raw_h
                elif raw_h:
                    row["health_url"] = validate_http_url(raw_h, allow_private=True)
                else:
                    row["health_url"] = None
            elif key == "network_location" and value is not None:
                row["network_location"] = NetworkLocation(str(value)).value
            elif key in ("tls_verify", "is_gpu", "background_eligible", "project_eligible"):
                row[key] = 1 if value else 0
            elif key == "tags":
                row["tags_json"] = json.dumps(value or [])
            elif key == "declared_capabilities":
                row["declared_capabilities_json"] = json.dumps(value or {})
            elif key == "description":
                row["description"] = get_redactor().redact_text(str(value or ""))
            elif key == "max_concurrent_requests":
                row["max_concurrent_requests"] = max(1, int(value))
            elif key == "gpu_slot_limit":
                row["gpu_slot_limit"] = max(0, int(value))
            else:
                row[key] = value
        row["updated_at"] = utc_now_iso()
        await self.db.save("resources", row)
        result = self.deserialize(row)
        await self.audit.record(
            action="resource.update",
            actor=actor,
            target_type="resource",
            target_id=resource_id,
            details={"fields": sorted(k for k in updates if k in allowed_fields)},
        )
        await self.events.publish("resource.updated", {"resource": result})
        return result

    async def validate_resource(
        self,
        resource_id: str,
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        """Execute Section 11 Step 4 checks without automatically activating a CONFIGURED node."""
        row = await self.db.get("resources", resource_id)
        if row is None:
            raise KeyError(f"Resource not found: {resource_id}")
        current_state = ResourceState(str(row["state"]))
        validate_resource_transition(current_state, ResourceState.VALIDATING)
        row["state"] = ResourceState.VALIDATING.value
        row["updated_at"] = utc_now_iso()
        await self.db.save("resources", row)

        resource = self.deserialize(row)
        adapter = await self.build_adapter(resource)
        checks: dict[str, Any] = {}
        warnings: list[str] = []
        discovered_models: list[str] = []
        observed_caps: dict[str, Any] = {}
        valid = False
        error_msg: str | None = None

        try:
            cfg_ok, cfg_errors = adapter.validate_configuration()
            checks["url_and_config"] = {"ok": cfg_ok, "errors": cfg_errors}
            if not cfg_ok:
                error_msg = "; ".join(cfg_errors)
            else:
                health = await adapter.health_check()
                checks["health_endpoint"] = {
                    "ok": health.healthy,
                    "network_reachable": health.network_reachable,
                    "backend_ready": health.backend_ready,
                    "latency_ms": health.latency_ms,
                    "error": health.error,
                }
                checks["network_reachability"] = {"ok": health.network_reachable}
                checks["auth"] = {"ok": not (health.error and "auth" in health.error.lower())}
                if not health.healthy:
                    error_msg = health.error or "Health check failed"
                else:
                    try:
                        models = await adapter.list_models()
                        discovered_models = [m.id for m in models]
                        checks["model_list"] = {"ok": True, "count": len(discovered_models)}
                        await self._sync_discovered_models(resource_id, models)
                    except Exception as exc:
                        checks["model_list"] = {"ok": False, "error": str(exc)}
                        warnings.append(f"Model discovery issue: {exc}")

                    caps = await adapter.get_capabilities()
                    observed_caps = caps.to_dict()
                    warnings.extend(caps.warnings)
                    checks["capabilities"] = {
                        "ok": True,
                        "streaming": caps.streaming,
                        "tool_calling": caps.tool_calling,
                        "vision": caps.vision,
                        "embeddings": caps.embeddings,
                    }
                    valid = True
        finally:
            await adapter.close()

        now = utc_now_iso()
        new_state = ResourceState.HEALTHY if valid else ResourceState.UNAVAILABLE
        # Keep newly added disabled resources disabled until explicit activate().
        row["state"] = new_state.value
        row["last_health_check_at"] = now
        row["last_capability_check_at"] = now
        row["last_error"] = get_redactor().redact_text(error_msg) if error_msg else None
        if discovered_models:
            row["supported_models_json"] = json.dumps(discovered_models)
        if observed_caps:
            row["observed_capabilities_json"] = json.dumps(observed_caps)
        row["updated_at"] = now
        await self.db.save("resources", row)

        await self.db.execute_insert_rowid(
            """
            INSERT INTO health_results (
                resource_id, state, network_reachable, backend_ready,
                models_available, latency_ms, error, details_json, checked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                resource_id,
                new_state.value,
                1 if checks.get("network_reachability", {}).get("ok") else 0,
                1 if checks.get("health_endpoint", {}).get("backend_ready") else 0,
                1 if len(discovered_models) > 0 else 0,
                checks.get("health_endpoint", {}).get("latency_ms"),
                row["last_error"],
                json.dumps(checks, default=str),
                now,
            ),
        )

        result = {
            "resource_id": resource_id,
            "valid": valid,
            "state": new_state.value,
            "enabled": bool(row["enabled"]),
            "checks": checks,
            "discovered_models": discovered_models,
            "observed_capabilities": observed_caps,
            "warnings": warnings,
            "error": row["last_error"],
            "checked_at": now,
        }
        await self.audit.record(
            action="resource.validate",
            actor=actor,
            target_type="resource",
            target_id=resource_id,
            status="success" if valid else "failure",
            details={"valid": valid, "state": new_state.value, "model_count": len(discovered_models)},
        )
        await self.events.publish("resource.validated", result)
        return result

    async def activate_resource(
        self,
        resource_id: str,
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        row = await self.db.get("resources", resource_id)
        if row is None:
            raise KeyError(f"Resource not found: {resource_id}")
        if str(row["state"]) not in (ResourceState.HEALTHY.value, ResourceState.DEGRADED.value):
            raise ValueError(
                f"Resource '{resource_id}' must pass validation before activation (current state: {row['state']})"
            )
        row["enabled"] = 1
        row["paused"] = 0
        row["pause_reason"] = None
        row["updated_at"] = utc_now_iso()
        await self.db.save("resources", row)
        result = self.deserialize(row)
        await self.audit.record(
            action="resource.activate",
            actor=actor,
            target_type="resource",
            target_id=resource_id,
        )
        await self.events.publish("resource.activated", {"resource": result})
        return result

    async def pause_resource(
        self,
        resource_id: str,
        *,
        reason: str = "manual pause",
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        row = await self.db.get("resources", resource_id)
        if row is None:
            raise KeyError(f"Resource not found: {resource_id}")
        current = ResourceState(str(row["state"]))
        validate_resource_transition(current, ResourceState.PAUSED)
        row["paused"] = 1
        row["pause_reason"] = reason
        row["state"] = ResourceState.PAUSED.value
        row["updated_at"] = utc_now_iso()
        await self.db.save("resources", row)
        result = self.deserialize(row)
        await self.audit.record(
            action="resource.pause",
            actor=actor,
            target_type="resource",
            target_id=resource_id,
            details={"reason": reason},
        )
        await self.events.publish("resource.paused", {"resource": result, "reason": reason})
        return result

    async def resume_resource(
        self,
        resource_id: str,
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        row = await self.db.get("resources", resource_id)
        if row is None:
            raise KeyError(f"Resource not found: {resource_id}")
        row["paused"] = 0
        row["pause_reason"] = None
        if str(row["state"]) in (ResourceState.PAUSED.value, ResourceState.DRAINING.value):
            row["state"] = ResourceState.HEALTHY.value if row.get("last_health_check_at") and not row.get("last_error") else ResourceState.UNKNOWN.value
        row["updated_at"] = utc_now_iso()
        await self.db.save("resources", row)
        result = self.deserialize(row)
        await self.audit.record(
            action="resource.resume",
            actor=actor,
            target_type="resource",
            target_id=resource_id,
        )
        await self.events.publish("resource.resumed", {"resource": result})
        return result

    async def drain_resource(
        self,
        resource_id: str,
        *,
        reason: str = "draining",
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        row = await self.db.get("resources", resource_id)
        if row is None:
            raise KeyError(f"Resource not found: {resource_id}")
        current = ResourceState(str(row["state"]))
        validate_resource_transition(current, ResourceState.DRAINING)
        row["state"] = ResourceState.DRAINING.value
        row["pause_reason"] = reason
        row["updated_at"] = utc_now_iso()
        await self.db.save("resources", row)
        result = self.deserialize(row)
        await self.audit.record(
            action="resource.drain",
            actor=actor,
            target_type="resource",
            target_id=resource_id,
            details={"reason": reason},
        )
        await self.events.publish("resource.draining", {"resource": result, "reason": reason})
        return result

    async def disable_resource(
        self,
        resource_id: str,
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        row = await self.db.get("resources", resource_id)
        if row is None:
            raise KeyError(f"Resource not found: {resource_id}")
        row["enabled"] = 0
        row["state"] = ResourceState.DISABLED.value
        row["updated_at"] = utc_now_iso()
        await self.db.save("resources", row)
        result = self.deserialize(row)
        await self.audit.record(
            action="resource.disable",
            actor=actor,
            target_type="resource",
            target_id=resource_id,
        )
        await self.events.publish("resource.disabled", {"resource": result})
        return result

    async def mark_request_success(self, resource_id: str) -> None:
        now = utc_now_iso()
        await self.db.execute(
            "UPDATE resources SET last_successful_request_at = ?, last_error = NULL, updated_at = ? WHERE id = ?",
            (now, now, resource_id),
        )

    async def mark_request_error(self, resource_id: str, error: str) -> None:
        now = utc_now_iso()
        redacted = get_redactor().redact_text(error)
        await self.db.execute(
            "UPDATE resources SET last_error = ?, updated_at = ? WHERE id = ?",
            (redacted, now, resource_id),
        )

    async def _sync_discovered_models(self, resource_id: str, models: list[Any]) -> None:
        now = utc_now_iso()
        for info in models:
            existing = await self.db.fetch_one(
                "SELECT id, enabled FROM models WHERE resource_id = ? AND provider_model_name = ?",
                (resource_id, info.id),
            )
            model_id = str(existing["id"]) if existing else f"mdl_{uuid.uuid4().hex[:10]}"
            enabled = int(existing["enabled"]) if existing else 1
            await self.db.save(
                "models",
                {
                    "id": model_id,
                    "resource_id": resource_id,
                    "provider_model_name": info.id,
                    "display_name": info.id,
                    "enabled": enabled,
                    "capabilities_json": json.dumps(info.capabilities),
                    "tags_json": json.dumps([]),
                    "max_concurrent_requests": None,
                    "background_eligible": 1,
                    "project_eligible": 1,
                    "discovered_at": now,
                    "updated_at": now,
                },
            )

    @staticmethod
    def deserialize(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "display_name": row["display_name"],
            "provider_type": row["provider_type"],
            "base_url": row["base_url"],
            "health_url": row.get("health_url"),
            "network_location": row["network_location"],
            "tls_verify": bool(row.get("tls_verify", 1)),
            "auth_ref": row.get("auth_ref"),
            "declared_vram_gb": row.get("declared_vram_gb"),
            "is_gpu": bool(row.get("is_gpu", 0)),
            "priority": int(row.get("priority", 50)),
            "max_concurrent_requests": int(row.get("max_concurrent_requests", 1)),
            "gpu_slot_limit": int(row.get("gpu_slot_limit", 0)),
            "state": row["state"],
            "enabled": bool(row.get("enabled", 0)),
            "paused": bool(row.get("paused", 0)),
            "pause_reason": row.get("pause_reason"),
            "background_eligible": bool(row.get("background_eligible", 1)),
            "project_eligible": bool(row.get("project_eligible", 1)),
            "description": row.get("description", ""),
            "supported_models": json.loads(row.get("supported_models_json") or "[]"),
            "declared_capabilities": json.loads(row.get("declared_capabilities_json") or "{}"),
            "observed_capabilities": json.loads(row.get("observed_capabilities_json") or "{}"),
            "tags": json.loads(row.get("tags_json") or "[]"),
            "last_health_check_at": row.get("last_health_check_at"),
            "last_capability_check_at": row.get("last_capability_check_at"),
            "last_successful_request_at": row.get("last_successful_request_at"),
            "last_error": row.get("last_error"),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
