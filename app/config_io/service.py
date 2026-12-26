"""Declarative YAML/JSON configuration import with secret rejection and idempotent upserts."""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any

import yaml

from app.audit.service import AuditService
from app.database.sqlite import SQLitePersistenceBackend
from app.models.service import ModelRegistryService
from app.pipelines.personas import PersonaService
from app.pipelines.runner import PipelineRunner
from app.resources.service import ResourceService
from app.schedules.scheduler import SchedulerService
from app.schemas import Principal, utc_now_iso

logger = logging.getLogger(__name__)

_FORBIDDEN_SECRET_KEYS = frozenset(
    {
        "api_key",
        "secret",
        "secret_value",
        "password",
        "password_hash",
        "encrypted_value",
        "token",
    }
)
_FORBIDDEN_TABLES = frozenset(
    {
        "users",
        "sessions",
        "api_keys",
        "mcp_credentials",
        "provider_credentials",
    }
)


def _scan_for_secrets(obj: Any, path: str = "$") -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            key_str = str(key).lower()
            child_path = f"{path}.{key}"
            if key_str in _FORBIDDEN_SECRET_KEYS and value not in (None, "", False):
                raise ValueError(
                    f"Plaintext secret field '{child_path}' is not allowed in declarative config import; "
                    "use encrypted credential references ('auth_ref') instead."
                )
            _scan_for_secrets(value, child_path)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _scan_for_secrets(item, f"{path}[{idx}]")


def _safe_json_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []
    return []


def _safe_json_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


class ConfigImportService:
    """Idempotently imports declarative YAML configs or secret-free JSON exports."""

    def __init__(
        self,
        db: SQLitePersistenceBackend,
        resources: ResourceService,
        models: ModelRegistryService,
        personas: PersonaService,
        schedules: SchedulerService,
        pipelines: PipelineRunner,
        audit: AuditService,
    ) -> None:
        self.db = db
        self.resources = resources
        self.models = models
        self.personas = personas
        self.schedules = schedules
        self.pipelines = pipelines
        self.audit = audit

    @staticmethod
    def parse_content(content: str | dict[str, Any], fmt: str = "auto") -> dict[str, Any]:
        if isinstance(content, dict):
            return content
        raw = content.strip()
        if not raw:
            raise ValueError("Configuration content is empty")
        chosen = (fmt or "auto").lower()
        parsed: Any
        if chosen == "json" or (chosen == "auto" and raw.startswith("{")):
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON config: {exc}") from exc
        elif chosen in ("yaml", "yml", "auto"):
            try:
                parsed = yaml.safe_load(raw)
            except yaml.YAMLError as exc:
                raise ValueError(f"Invalid YAML config: {exc}") from exc
        else:
            raise ValueError(f"Unsupported config format: {fmt!r}")
        if not isinstance(parsed, dict):
            raise ValueError("Configuration root must be a YAML/JSON mapping object")
        return parsed

    @staticmethod
    def _normalize(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        """Normalize export JSON format, declarative YAML format, or single-pipeline YAML."""
        tables = data.get("tables")
        if isinstance(tables, dict):
            for bad_table in _FORBIDDEN_TABLES:
                if bad_table in tables:
                    raise ValueError(
                        f"Secret/auth table '{bad_table}' cannot be imported via declarative config"
                    )
            source_workspaces = list(tables.get("workspaces") or [])
            source_resources = list(tables.get("resources") or [])
            source_aliases = list(tables.get("model_aliases") or [])
            source_personas = list(tables.get("personas") or [])
            source_schedules = list(tables.get("schedules") or [])
            raw_pipes = list(tables.get("pipelines") or [])
            raw_steps = list(tables.get("pipeline_steps") or [])
            steps_by_pipe: dict[str, list[dict[str, Any]]] = {}
            for st in raw_steps:
                pid = str(st.get("pipeline_id", ""))
                steps_by_pipe.setdefault(pid, []).append(st)
            source_pipelines: list[dict[str, Any]] = []
            for p in raw_pipes:
                p_copy = dict(p)
                p_steps = sorted(
                    steps_by_pipe.get(str(p.get("id", "")), []),
                    key=lambda s: int(s.get("step_index", 0)),
                )
                if p_steps:
                    p_copy["steps"] = [
                        {
                            "name": s.get("name"),
                            "persona": s.get("persona_id"),
                            "model": s.get("model_preference"),
                            "prompt_template": s.get("prompt_template", ""),
                            "requires_human_approval": bool(s.get("requires_human_approval", 0)),
                            "allow_skip_on_fail": bool(s.get("allow_skip_on_fail", 0)),
                            "timeout_seconds": float(s.get("timeout_seconds", 120.0)),
                            "max_retries": int(s.get("max_retries", 1)),
                        }
                        for s in p_steps
                    ]
                source_pipelines.append(p_copy)
            return {
                "workspaces": source_workspaces,
                "resources": source_resources,
                "model_aliases": source_aliases,
                "personas": source_personas,
                "schedules": source_schedules,
                "pipelines": source_pipelines,
            }

        for bad_table in _FORBIDDEN_TABLES:
            if bad_table in data:
                raise ValueError(
                    f"Secret/auth section '{bad_table}' cannot be imported via declarative config"
                )

        # Single-pipeline shorthand matching examples/pipelines.example.yaml
        pipelines_list = list(data.get("pipelines") or [])
        if not pipelines_list and "name" in data and isinstance(data.get("steps"), list):
            pipelines_list = [
                {
                    "name": data["name"],
                    "brief": data.get("brief", ""),
                    "workspace": data.get("workspace", "[Home]"),
                    "priority": data.get("priority", 80),
                    "model": data.get("model"),
                    "allow_cloud": bool(data.get("allow_cloud", False)),
                    "callback_url": data.get("callback_url"),
                    "steps": data["steps"],
                    "metadata": data.get("metadata", {}),
                }
            ]

        return {
            "workspaces": list(data.get("workspaces") or []),
            "resources": list(data.get("resources") or []),
            "model_aliases": list(data.get("model_aliases") or []),
            "personas": list(data.get("personas") or []),
            "schedules": list(data.get("schedules") or []),
            "pipelines": pipelines_list,
        }

    async def import_config(
        self,
        content: str | dict[str, Any],
        *,
        fmt: str = "auto",
        actor: Principal | str = "system",
        dry_run: bool = False,
        auto_start_pipelines: bool = False,
        skip_existing_pipelines: bool = True,
    ) -> dict[str, Any]:
        raw_data = self.parse_content(content, fmt=fmt)
        _scan_for_secrets(raw_data)
        normalized = self._normalize(raw_data)

        summary: dict[str, Any] = {
            "dry_run": dry_run,
            "imported": {},
            "updated": {},
            "skipped": {},
        }

        def _inc(bucket: str, key: str) -> None:
            summary[bucket][key] = int(summary[bucket].get(key, 0)) + 1

        # 1. Workspaces
        for ws in normalized["workspaces"]:
            name = str(ws.get("name", "")).strip()
            if not name:
                raise ValueError("Workspace entry missing 'name'")
            existing = await self.db.fetch_one("SELECT id FROM workspaces WHERE name = ?", (name,))
            if dry_run:
                _inc("updated" if existing else "imported", "workspaces")
                continue
            now = utc_now_iso()
            await self.db.save(
                "workspaces",
                {
                    "id": str(existing["id"]) if existing else str(ws.get("id") or f"ws_{uuid.uuid4().hex[:8]}"),
                    "name": name,
                    "tag": str(ws.get("tag") or f"[{name}]"),
                    "description": str(ws.get("description") or ""),
                    "allow_cloud": 1 if ws.get("allow_cloud", False) else 0,
                    "created_at": str(ws.get("created_at") or now),
                    "updated_at": now,
                },
            )
            _inc("updated" if existing else "imported", "workspaces")

        # 2. Resources
        for res in normalized["resources"]:
            res_payload = dict(res)
            for field, dest in (
                ("tags_json", "tags"),
                ("declared_capabilities_json", "declared_capabilities"),
            ):
                if field in res_payload and dest not in res_payload:
                    res_payload[dest] = (
                        _safe_json_list(res_payload.pop(field))
                        if dest == "tags"
                        else _safe_json_dict(res_payload.pop(field))
                    )
            for drop_key in (
                "supported_models_json",
                "observed_capabilities_json",
                "last_health_check_at",
                "last_capability_check_at",
                "last_successful_request_at",
                "last_error",
                "created_at",
                "updated_at",
                "state",
                "enabled",
                "paused",
                "pause_reason",
            ):
                res_payload.pop(drop_key, None)

            if not res_payload.get("display_name") or not res_payload.get("provider_type") or not res_payload.get("base_url"):
                raise ValueError("Resource entry requires 'display_name', 'provider_type', and 'base_url'")

            res_id = res_payload.get("id")
            existing = await self.db.get("resources", str(res_id)) if res_id else None
            if dry_run:
                _inc("updated" if existing else "imported", "resources")
                continue
            if existing is not None:
                update_fields = {k: v for k, v in res_payload.items() if k != "id"}
                await self.resources.update_resource(str(res_id), update_fields, actor=actor)
                _inc("updated", "resources")
            else:
                await self.resources.create_resource(res_payload, actor=actor)
                _inc("imported", "resources")

        # 3. Model Aliases
        for alias in normalized["model_aliases"]:
            alias_payload = {
                "alias": alias.get("alias"),
                "target_model": alias.get("target_model"),
                "preferred_resource_ids": alias.get("preferred_resource_ids")
                if "preferred_resource_ids" in alias
                else _safe_json_list(alias.get("preferred_resource_ids_json")),
                "fallback_resource_ids": alias.get("fallback_resource_ids")
                if "fallback_resource_ids" in alias
                else _safe_json_list(alias.get("fallback_resource_ids_json")),
                "required_capabilities": alias.get("required_capabilities")
                if "required_capabilities" in alias
                else _safe_json_list(alias.get("required_capabilities_json")),
                "enabled": bool(alias.get("enabled", True)),
                "description": str(alias.get("description") or ""),
            }
            if not alias_payload["alias"] or not alias_payload["target_model"]:
                raise ValueError("Model alias entry requires 'alias' and 'target_model'")
            existing = await self.db.get("model_aliases", str(alias_payload["alias"]))
            if dry_run:
                _inc("updated" if existing else "imported", "model_aliases")
                continue
            await self.models.upsert_alias(alias_payload, actor=actor)
            _inc("updated" if existing else "imported", "model_aliases")

        # 4. Personas
        for persona in normalized["personas"]:
            p_payload = dict(persona)
            if "allowed_tools_json" in p_payload and "allowed_tools" not in p_payload:
                p_payload["allowed_tools"] = _safe_json_list(p_payload.pop("allowed_tools_json"))
            if not p_payload.get("name"):
                raise ValueError("Persona entry requires 'name'")
            existing = await self.db.fetch_one(
                "SELECT id FROM personas WHERE name = ? OR id = ?",
                (str(p_payload["name"]), str(p_payload.get("id", ""))),
            )
            if dry_run:
                _inc("updated" if existing else "imported", "personas")
                continue
            await self.personas.create_or_update(p_payload)
            _inc("updated" if existing else "imported", "personas")

        # 5. Schedules
        existing_schedules = {s["name"]: s for s in await self.schedules.list_schedules()}
        for sched in normalized["schedules"]:
            name = str(sched.get("name", "")).strip()
            if not name or not sched.get("expression"):
                raise ValueError("Schedule entry requires 'name' and 'expression'")
            s_payload = {
                "name": name,
                "target_type": sched.get("target_type", "job"),
                "target_payload": sched.get("target_payload")
                if "target_payload" in sched
                else _safe_json_dict(sched.get("target_payload_json")),
                "workspace": sched.get("workspace", "[Home]"),
                "priority": int(sched.get("priority", 20)),
                "allowed_modes": sched.get("allowed_modes")
                if "allowed_modes" in sched
                else (_safe_json_list(sched.get("allowed_modes_json")) or ["DAILY_SCHEDULE"]),
                "expression": str(sched["expression"]),
                "expression_type": str(sched.get("expression_type", "interval")),
                "max_overlap": int(sched.get("max_overlap", 1)),
                "retry_limit": int(sched.get("retry_limit", 1)),
                "enabled": bool(sched.get("enabled", True)),
            }
            existing_s = existing_schedules.get(name)
            if dry_run:
                _inc("updated" if existing_s else "imported", "schedules")
                continue
            if existing_s is not None:
                await self.schedules.update_schedule(str(existing_s["id"]), s_payload, actor=actor)
                _inc("updated", "schedules")
            else:
                await self.schedules.create_schedule(s_payload, actor=actor)
                _inc("imported", "schedules")

        # 6. Pipelines
        for pipe in normalized["pipelines"]:
            name = str(pipe.get("name", "")).strip()
            workspace = str(pipe.get("workspace", "[Home]")).strip() or "[Home]"
            if not name:
                raise ValueError("Pipeline entry requires 'name'")
            existing_p = await self.db.fetch_one(
                "SELECT id FROM pipelines WHERE name = ? AND workspace = ?",
                (name, workspace),
            )
            if existing_p is not None and skip_existing_pipelines:
                _inc("skipped", "pipelines")
                continue
            if dry_run:
                _inc("imported", "pipelines")
                continue
            p_data = {
                "name": name,
                "brief": str(pipe.get("brief") or ""),
                "workspace": workspace,
                "priority": int(pipe.get("priority", 80)),
                "model": pipe.get("model"),
                "allow_cloud": bool(pipe.get("allow_cloud", False)),
                "callback_url": pipe.get("callback_url"),
                "steps": pipe.get("steps"),
                "metadata": pipe.get("metadata")
                if "metadata" in pipe
                else _safe_json_dict(pipe.get("metadata_json")),
            }
            await self.pipelines.create_pipeline(
                p_data,
                actor=actor,
                auto_start=auto_start_pipelines,
            )
            _inc("imported", "pipelines")

        if not dry_run:
            await self.audit.record(
                action="config.import",
                actor=actor,
                target_type="system",
                details={"imported": summary["imported"], "updated": summary["updated"], "skipped": summary["skipped"]},
            )
        return summary

    async def import_directory(
        self,
        dir_path: str | Path,
        *,
        actor: Principal | str = "bootstrap",
    ) -> list[dict[str, Any]]:
        target = Path(dir_path)
        if not target.exists() or not target.is_dir():
            return []
        files = sorted(
            p for p in target.iterdir() if p.is_file() and p.suffix.lower() in (".yaml", ".yml", ".json")
        )
        results: list[dict[str, Any]] = []
        for path in files:
            try:
                content = path.read_text(encoding="utf-8")
                res = await self.import_config(
                    content,
                    fmt="json" if path.suffix.lower() == ".json" else "yaml",
                    actor=actor,
                    dry_run=False,
                    auto_start_pipelines=False,
                    skip_existing_pipelines=True,
                )
                results.append({"file": path.name, "ok": True, "summary": res})
                logger.info("Bootstrapped config file %s", path.name)
            except Exception as exc:
                logger.warning("Failed to bootstrap config file %s: %s", path.name, exc)
                results.append({"file": path.name, "ok": False, "error": str(exc)})
        return results
