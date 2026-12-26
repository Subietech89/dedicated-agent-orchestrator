"""Models, jobs, pipelines, handoffs, continuity, mode, schedules, personas, events, audit, settings."""

from __future__ import annotations

import socket
import ssl
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app import __version__
from app.api.deps import get_container, require_scope
from app.safety.policies import InfrastructureGuardrail
from app.safety.ssrf import UnsafeURLError
from app.schemas import (
    InvalidStateTransitionError,
    JobState,
    OrchestratorMode,
    PermissionScope,
    Principal,
    utc_now_iso,
)

router = APIRouter(prefix="/api", tags=["control-plane"])


# ── Status ──

@router.get("/status")
async def get_status(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    resources = await container.resources.list_resources()
    mode = await container.mode.get_mode()
    avail_models = await container.models.list_available_models()
    queue = await container.jobs.queue_summary()
    pipelines = await container.pipelines.list_pipelines(limit=25)
    return {
        "status": "ok",
        "version": __version__,
        "mode": mode,
        "resources": {
            "total": len(resources),
            "healthy": sum(1 for r in resources if r["state"] == "HEALTHY" and r["enabled"] and not r["paused"]),
            "paused": sum(1 for r in resources if r["paused"] or r["state"] == "PAUSED"),
            "unavailable": sum(1 for r in resources if r["state"] == "UNAVAILABLE"),
        },
        "available_models_count": len(avail_models),
        "queue": queue,
        "queued_requests": container.router.queued_count,
        "active_pipelines": sum(1 for p in pipelines if p["state"] in ("QUEUED", "RUNNING", "WAITING")),
        "cloud_enabled": container.settings.allow_cloud_providers,
        "timestamp": utc_now_iso(),
    }


# ── Models & Aliases ──

class ModelToggleRequest(BaseModel):
    enabled: bool


class AliasUpsertRequest(BaseModel):
    alias: str
    target_model: str
    preferred_resource_ids: list[str] = Field(default_factory=list)
    fallback_resource_ids: list[str] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    enabled: bool = True
    description: str = ""


@router.get("/models")
async def list_models(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {
        "items": await container.models.list_all_models(),
        "available": await container.models.list_available_models(),
        "aliases": await container.models.list_aliases(),
    }


@router.patch("/models/{model_id}")
async def toggle_model(
    model_id: str,
    payload: ModelToggleRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.models.set_model_enabled(model_id, payload.enabled, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/models/aliases")
async def upsert_model_alias(
    payload: AliasUpsertRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    return await container.models.upsert_alias(payload.model_dump(), actor=principal)


@router.delete("/models/aliases/{alias}")
async def delete_model_alias(
    alias: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    ok = await container.models.delete_alias(alias, actor=principal)
    if not ok:
        raise HTTPException(status_code=404, detail="Alias not found")
    return {"deleted": True, "alias": alias}


# ── Jobs ──

class CreateJobRequest(BaseModel):
    request_type: str = "generic"
    workspace: str = "[Home]"
    priority: int = 50
    workload_class: str = "project"
    requested_model: str | None = None
    idempotency_key: str | None = None
    callback_url: str | None = None
    max_retries: int = 1
    timeout_seconds: float = 120.0
    payload: dict[str, Any] = Field(default_factory=dict)


@router.get("/jobs")
async def list_jobs(
    request: Request,
    state: str | None = None,
    workspace: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {
        "items": await container.jobs.list_jobs(state=state, workspace=workspace, limit=limit),
        "queue": await container.jobs.queue_summary(),
    }


@router.post("/jobs", status_code=201)
async def create_job(
    payload: CreateJobRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.jobs.create_job(payload.model_dump(), actor=principal)
    except (UnsafeURLError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/jobs/{job_id}")
async def get_job(
    job_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    job = await container.jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(
    job_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.jobs.transition_job(job_id, JobState.CANCELED, actor=principal, reason="canceled by caller")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/pause")
async def pause_job(
    job_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.jobs.transition_job(job_id, JobState.PAUSED, actor=principal, reason="paused by caller")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/resume")
async def resume_job(
    job_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.jobs.transition_job(job_id, JobState.QUEUED, actor=principal, reason="resumed by caller")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/retry")
async def retry_job(
    job_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.jobs.transition_job(
            job_id,
            JobState.QUEUED,
            actor=principal,
            reason="retried by caller",
            increment_retry=True,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# ── Pipelines & Continuity ──

class CreatePipelineRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    brief: str = ""
    workspace: str = "[Home]"
    priority: int = 80
    model: str | None = None
    allow_cloud: bool = False
    callback_url: str | None = None
    auto_start: bool = True
    steps: list[dict[str, Any]] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class PostHandoffRequest(BaseModel):
    author: str = "agent"
    what_changed: str = ""
    files_changed: list[str] = Field(default_factory=list)
    handoff_report: str
    pass_fail: str = "INFO"
    open_issues: list[str] = Field(default_factory=list)
    recommended_next_action: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class RetryStepRequest(BaseModel):
    step_index: int | None = None


@router.get("/pipelines")
async def list_pipelines(
    request: Request,
    workspace: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {"items": await container.pipelines.list_pipelines(workspace=workspace, limit=limit)}


@router.post("/pipelines", status_code=201)
async def create_pipeline(
    payload: CreatePipelineRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.pipelines.create_pipeline(
            payload.model_dump(),
            actor=principal,
            auto_start=payload.auto_start,
        )
    except (UnsafeURLError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/pipelines/{pipeline_id}")
async def get_pipeline(
    pipeline_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    item = await container.pipelines.get_pipeline(pipeline_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    return item


@router.post("/pipelines/{pipeline_id}/pause")
async def pause_pipeline(
    pipeline_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.pipelines.pause_pipeline(pipeline_id, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/pipelines/{pipeline_id}/resume")
async def resume_pipeline(
    pipeline_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.pipelines.resume_pipeline(pipeline_id, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/pipelines/{pipeline_id}/cancel")
async def cancel_pipeline(
    pipeline_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.pipelines.cancel_pipeline(pipeline_id, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/pipelines/{pipeline_id}/retry")
async def retry_pipeline_step(
    pipeline_id: str,
    request: Request,
    payload: RetryStepRequest | None = None,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        idx = payload.step_index if payload else None
        return await container.pipelines.retry_step(pipeline_id, step_index=idx, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/pipelines/{pipeline_id}/approve")
async def approve_pipeline_step(
    pipeline_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.pipelines.approve_waiting_step(pipeline_id, actor=principal)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/pipelines/{pipeline_id}/handoffs")
async def list_pipeline_handoffs(
    pipeline_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {"items": await container.pipelines.list_handoffs(pipeline_id)}


@router.post("/pipelines/{pipeline_id}/handoffs", status_code=201)
async def post_pipeline_handoff(
    pipeline_id: str,
    payload: PostHandoffRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.pipelines.post_handoff(
            pipeline_id=pipeline_id,
            actor=principal,
            **payload.model_dump(),
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/pipelines/{pipeline_id}/summary")
async def get_pipeline_summary(
    pipeline_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.pipelines.build_summary(pipeline_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/continuity")
async def get_continuity(
    request: Request,
    workspace: str | None = None,
    limit: int = Query(default=10, ge=1, le=50),
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return await container.pipelines.continuity_snapshot(workspace=workspace, limit=limit)


# ── Mode Controller ──

class SetModeRequest(BaseModel):
    mode: OrchestratorMode
    manual_override: bool | None = None
    reason: str = ""
    grace_period_seconds: int | None = None


@router.get("/mode")
async def get_mode(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return await container.mode.get_mode()


@router.post("/mode")
async def set_mode(
    payload: SetModeRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    return await container.mode.set_mode(
        payload.mode,
        manual_override=payload.manual_override,
        reason=payload.reason,
        grace_period_seconds=payload.grace_period_seconds,
        actor=principal,
    )


# ── Schedules ──

class CreateScheduleRequest(BaseModel):
    name: str
    target_type: str = "job"
    target_payload: dict[str, Any] = Field(default_factory=dict)
    workspace: str = "[Home]"
    priority: int = 20
    allowed_modes: list[str] = Field(default_factory=lambda: ["DAILY_SCHEDULE"])
    expression: str
    expression_type: str = "interval"
    max_overlap: int = 1
    retry_limit: int = 1
    enabled: bool = True


@router.get("/schedules")
async def list_schedules(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {"items": await container.scheduler.list_schedules()}


@router.post("/schedules", status_code=201)
async def create_schedule(
    payload: CreateScheduleRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.scheduler.create_schedule(payload.model_dump(), actor=principal)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/schedules/{schedule_id}")
async def update_schedule(
    schedule_id: str,
    updates: dict[str, Any],
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.scheduler.update_schedule(schedule_id, updates, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/schedules/{schedule_id}")
async def delete_schedule(
    schedule_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    ok = await container.scheduler.delete_schedule(schedule_id, actor=principal)
    if not ok:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return {"deleted": True, "id": schedule_id}


@router.post("/schedules/{schedule_id}/trigger")
async def trigger_schedule(
    schedule_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    row = await container.db.get("schedules", schedule_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    sched = container.scheduler.deserialize(row)
    job = await container.jobs.create_job(
        {
            "request_type": f"scheduled:{sched['target_type']}",
            "workspace": sched["workspace"],
            "priority": sched["priority"],
            "workload_class": "background",
            "max_retries": sched["retry_limit"],
            "payload": sched["target_payload"],
        },
        actor=principal,
    )
    now_iso = utc_now_iso()
    await container.db.execute(
        "UPDATE schedules SET last_run_at = ?, last_status = ?, updated_at = ? WHERE id = ?",
        (now_iso, f"manual:{job['id']}", now_iso, schedule_id),
    )
    await container.audit.record(
        action="schedule.trigger",
        actor=principal,
        target_type="schedule",
        target_id=schedule_id,
        details={"job_id": job["id"]},
    )
    await container.events.publish("schedule.triggered", {"schedule_id": schedule_id, "job_id": job["id"], "manual": True})
    return {"triggered": True, "schedule_id": schedule_id, "job": job}


# ── Backups ──

@router.get("/backups")
async def list_backups(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    import json
    from datetime import UTC, datetime

    container = get_container(request)
    backup_dir = container.settings.backup_path
    if not backup_dir.exists():
        return {"backup_dir": str(backup_dir), "items": []}
    items: list[dict[str, Any]] = []
    for path in sorted(backup_dir.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True):
        stat = path.stat()
        checksum = ""
        checksum_file = path.with_suffix(".db.sha256")
        if checksum_file.exists():
            parts = checksum_file.read_text(encoding="utf-8").split()
            checksum = parts[0] if parts else ""
        meta: dict[str, Any] = {}
        meta_file = path.with_suffix(".db.meta.json")
        if meta_file.exists():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        items.append(
            {
                "filename": path.name,
                "size_bytes": stat.st_size,
                "checksum_sha256": checksum or meta.get("checksum_sha256", ""),
                "schema_version": meta.get("schema_version", ""),
                "label": meta.get("label", ""),
                "created_at": meta.get("created_at") or datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
            }
        )
    return {"backup_dir": str(backup_dir), "items": items}


@router.post("/backups", status_code=201)
async def create_backup(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    meta = await container.db.backup(container.settings.backup_dir, label="ui")
    await container.audit.record(
        action="backup.create",
        actor=principal,
        target_type="backup",
        target_id=meta.backup_path,
        details={"checksum_sha256": meta.checksum_sha256, "size_bytes": meta.size_bytes},
    )
    return {
        "backup_path": meta.backup_path,
        "checksum_sha256": meta.checksum_sha256,
        "schema_version": meta.schema_version,
        "created_at": meta.created_at,
        "size_bytes": meta.size_bytes,
    }


# ── Personas ──

@router.get("/personas")
async def list_personas(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {"items": await container.personas.list_personas()}


@router.post("/personas", status_code=201)
async def create_persona(
    payload: dict[str, Any],
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    res = await container.personas.create_or_update(payload)
    await container.audit.record(action="persona.upsert", actor=principal, target_type="persona", target_id=res["id"])
    return res


# ── SSE Events & Polling Fallback ──

@router.get("/events")
async def stream_events(
    request: Request,
    last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
    last_event_id_query: int | None = Query(default=None, alias="last_event_id"),
    max_messages: int | None = Query(default=None, ge=1, le=500),
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> StreamingResponse:
    container = get_container(request)
    last_id: int | None = last_event_id_query
    if last_id is None and last_event_id_header is not None:
        try:
            last_id = int(last_event_id_header)
        except ValueError:
            last_id = None
    return StreamingResponse(
        container.events.subscribe(last_event_id=last_id, max_messages=max_messages),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/events/history")
async def events_history(
    request: Request,
    since_id: int | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    if since_id is not None:
        msgs = await container.events.replay_since(since_id, limit=limit)
    else:
        msgs = await container.events.recent(limit=limit)
    return {"items": [m.to_dict() for m in msgs]}


# ── Audit ──

@router.get("/audit")
async def list_audit_events(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    action: str | None = None,
    actor: str | None = None,
    target_type: str | None = None,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    items = await container.audit.list_events(
        limit=limit,
        offset=offset,
        action=action,
        actor=actor,
        target_type=target_type,
    )
    return {"items": items}


# ── Settings, Config Export & Read-only Network Verification ──

@router.get("/settings")
async def get_settings_view(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    s = container.settings
    return {
        "env": s.env,
        "public_url": s.public_url,
        "verify_hostname": s.resolved_verify_hostname,
        "database_backend": s.database_backend,
        "schema_version": await container.db.current_schema_version(),
        "health_interval_seconds": s.health_interval_seconds,
        "queue_timeout_seconds": s.queue_timeout_seconds,
        "request_timeout_seconds": s.request_timeout_seconds,
        "mode_grace_period_seconds": s.mode_grace_period_seconds,
        "allow_cloud_providers": s.allow_cloud_providers,
        "allow_private_callbacks": s.allow_private_callbacks,
        "log_prompts": s.log_prompts,
        "protected_infrastructure": list(InfrastructureGuardrail.PROTECTED_SYSTEMS),
        "runtime_settings": await container.db.list("settings"),
    }


@router.get("/settings/export")
async def export_config(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    await container.audit.record(action="config.export", actor=principal, target_type="system")
    return await container.db.export_configuration()


class ConfigImportRequest(BaseModel):
    content: str | dict[str, Any]
    format: str = "auto"
    dry_run: bool = False
    auto_start_pipelines: bool = False
    skip_existing_pipelines: bool = True


@router.post("/settings/import")
async def import_config(
    payload: ConfigImportRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.config_io.import_config(
            payload.content,
            fmt=payload.format,
            actor=principal,
            dry_run=payload.dry_run,
            auto_start_pipelines=payload.auto_start_pipelines,
            skip_existing_pipelines=payload.skip_existing_pipelines,
        )
    except (ValueError, UnsafeURLError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/callbacks")
async def list_callback_deliveries(
    request: Request,
    target_type: str | None = None,
    target_id: str | None = None,
    status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    items = await container.callbacks.list_deliveries(
        target_type=target_type,
        target_id=target_id,
        status=status,
        limit=limit,
    )
    return {"items": items}


@router.post("/callbacks/{delivery_id}/retry")
async def retry_callback_delivery(
    delivery_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    res = await container.callbacks.retry_delivery(delivery_id)
    if res.get("status") == "unknown":
        raise HTTPException(status_code=404, detail="Callback delivery not found")
    await container.audit.record(
        action="callback.retry",
        actor=principal,
        target_type="callback",
        target_id=delivery_id,
        details={"status": res.get("status")},
    )
    return res


class NetworkVerifyRequest(BaseModel):
    hostname: str | None = None
    target_url: str | None = None


@router.post("/network/verify")
async def verify_network_posture(
    payload: NetworkVerifyRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    """Read-only advisory network/DNS/TLS posture check. Never modifies infrastructure."""
    container = get_container(request)
    hostname = payload.hostname or container.settings.resolved_verify_hostname
    checks: dict[str, Any] = {"read_only": True, "hostname": hostname}

    # DNS resolution
    try:
        infos = socket.getaddrinfo(hostname, None)
        ips = sorted({str(info[4][0]) for info in infos})
        checks["dns"] = {"ok": True, "resolved_ips": ips}
    except socket.gaierror as exc:
        checks["dns"] = {"ok": False, "error": str(exc)}

    # Optional HTTPS/TLS check on target_url
    if payload.target_url:
        parsed = urlparse(payload.target_url)
        checks["https_url"] = payload.target_url
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=True) as client:
                resp = await client.get(payload.target_url)
                checks["http_probe"] = {"ok": resp.status_code < 500, "status_code": resp.status_code}
        except (httpx.HTTPError, ssl.SSLError) as exc:
            checks["http_probe"] = {"ok": False, "error": str(exc)}
        checks["scheme"] = parsed.scheme
    else:
        checks["advisory"] = (
            "Verify LAN DNS, HTTPS, reverse-proxy routing, and WAN denial externally "
            "or via deploy/verify.sh. Orchestrator never edits DNS/Caddy/VPN/firewall automatically."
        )

    return checks
