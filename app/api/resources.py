"""Resource registry, 6-step validation, pause/resume/drain/disable, and credential refs."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import get_container, require_scope
from app.safety.ssrf import UnsafeURLError
from app.schemas import InvalidStateTransitionError, PermissionScope, Principal

router = APIRouter(prefix="/api/resources", tags=["resources"])


class CreateResourceRequest(BaseModel):
    id: str | None = None
    display_name: str = Field(..., min_length=1, max_length=120)
    provider_type: str
    base_url: str
    health_url: str | None = None
    network_location: str = "local_docker"
    tls_verify: bool = True
    auth_ref: str | None = None
    declared_vram_gb: float | None = None
    is_gpu: bool = False
    priority: int = 50
    max_concurrent_requests: int = Field(default=1, ge=1)
    gpu_slot_limit: int = Field(default=0, ge=0)
    background_eligible: bool = True
    project_eligible: bool = True
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    declared_capabilities: dict[str, Any] = Field(default_factory=dict)


class PauseRequest(BaseModel):
    reason: str = "manual pause"


class StoreCredentialRequest(BaseModel):
    ref: str = Field(..., min_length=1, max_length=120)
    secret_value: str = Field(..., min_length=1)
    description: str = ""


@router.get("/providers")
async def list_provider_types(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {"items": container.registry.supported_types()}


@router.get("/credentials")
async def list_provider_credentials(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    return {"items": await container.resources.list_credentials()}


@router.post("/credentials", status_code=201)
async def store_provider_credential(
    payload: StoreCredentialRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    return await container.resources.store_credential(
        payload.ref,
        payload.secret_value,
        description=payload.description,
        actor=principal,
    )


@router.delete("/credentials/{ref}")
async def delete_provider_credential(
    ref: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    ok = await container.resources.delete_credential(ref, actor=principal)
    if not ok:
        raise HTTPException(status_code=404, detail="Credential reference not found")
    return {"deleted": True, "ref": ref}


@router.get("")
async def list_resources(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    usage = container.router.usage_snapshot()
    items = await container.resources.list_resources()
    for item in items:
        item["runtime_usage"] = usage.get(
            item["id"],
            {"active_requests": 0, "active_gpu_slots": 0, "peak_requests": 0, "total_served": 0},
        )
    return {"items": items}


@router.post("", status_code=201)
async def create_resource(
    payload: CreateResourceRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.resources.create_resource(payload.model_dump(), actor=principal)
    except (ValueError, UnsafeURLError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{resource_id}")
async def get_resource(
    resource_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    item = await container.resources.get_resource(resource_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Resource not found")
    item["runtime_usage"] = container.router.usage_snapshot().get(
        resource_id,
        {"active_requests": 0, "active_gpu_slots": 0, "peak_requests": 0, "total_served": 0},
    )
    return item


@router.patch("/{resource_id}")
async def update_resource(
    resource_id: str,
    updates: dict[str, Any],
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.resources.update_resource(resource_id, updates, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, UnsafeURLError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{resource_id}/validate")
async def validate_resource(
    resource_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.resources.validate_resource(resource_id, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{resource_id}/activate")
async def activate_resource(
    resource_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.resources.activate_resource(resource_id, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{resource_id}/pause")
async def pause_resource(
    resource_id: str,
    request: Request,
    payload: PauseRequest | None = None,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        reason = payload.reason if payload else "manual pause"
        return await container.resources.pause_resource(resource_id, reason=reason, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{resource_id}/resume")
async def resume_resource(
    resource_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.resources.resume_resource(resource_id, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{resource_id}/drain")
async def drain_resource(
    resource_id: str,
    request: Request,
    payload: PauseRequest | None = None,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        reason = payload.reason if payload else "draining"
        return await container.resources.drain_resource(resource_id, reason=reason, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{resource_id}/disable")
async def disable_resource(
    resource_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.resources.disable_resource(resource_id, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
