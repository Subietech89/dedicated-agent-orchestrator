"""Workspace Studio, Build Templates, Media, Brain Memory, Failover Briefing & Ops Diagnostics API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import get_container, require_scope
from app.gateway.router import RoutingError
from app.safety.ssrf import UnsafeURLError
from app.schemas import PermissionScope, Principal, utc_now_iso
from app.workspaces.files import WorkspaceSecurityError

router = APIRouter(prefix="/api", tags=["workspaces"])


# ── Projects ──

class CreateProjectRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=140)
    slug: str | None = None
    description: str = ""
    category: str = "coding"
    template_id: str | None = None
    template: str | None = None
    default_model: str | None = None
    default_resource_id: str | None = None
    persona: str = "Builder"


@router.get("/projects")
async def list_projects(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {"items": await container.workspace_agent.list_projects()}


@router.post("/projects", status_code=201)
async def create_project(
    payload: CreateProjectRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.workspace_agent.create_project(payload.model_dump(), actor=principal)
    except (KeyError, ValueError, FileNotFoundError, UnsafeURLError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/projects/{project_id}")
async def get_project(
    project_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    proj = await container.workspace_agent.get_project(project_id)
    if proj is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return proj


@router.patch("/projects/{project_id}")
async def update_project(
    project_id: str,
    updates: dict[str, Any],
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.workspace_agent.update_project(project_id, updates, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/projects/{project_id}")
async def delete_project(
    project_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    ok = await container.workspace_agent.delete_project(project_id, actor=principal)
    if not ok:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"deleted": True, "id": project_id}


# ── Threads & Streaming Chat ──

class CreateThreadRequest(BaseModel):
    title: str = "New Chat"
    model: str | None = None
    persona: str = "Builder"
    system_prompt: str = ""


class ChatTurnRequest(BaseModel):
    message: str = Field(..., min_length=1)
    mode: str = "agent"  # chat | agent | image | video
    model: str | None = None
    persona: str | None = None


@router.get("/projects/{project_id}/threads")
async def list_threads(
    project_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {"items": await container.workspace_agent.list_threads(project_id)}


@router.post("/projects/{project_id}/threads", status_code=201)
async def create_thread(
    project_id: str,
    payload: CreateThreadRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.workspace_agent.create_thread(project_id, payload.model_dump())
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/projects/{project_id}/threads/{thread_id}/messages")
async def list_messages(
    project_id: str,
    thread_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {"items": await container.workspace_agent.list_messages(thread_id)}


@router.post("/projects/{project_id}/threads/{thread_id}/chat")
async def chat_turn(
    project_id: str,
    thread_id: str,
    payload: ChatTurnRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> StreamingResponse:
    container = get_container(request)
    gen = container.workspace_agent.stream_chat_turn(
        project_id=project_id,
        thread_id=thread_id,
        user_message=payload.message,
        mode=payload.mode,
        model=payload.model,
        persona_name=payload.persona,
        actor=principal,
    )
    return StreamingResponse(
        gen,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── Workspace Files & Artifacts ──

class WriteFileRequest(BaseModel):
    path: str
    content: str


@router.get("/projects/{project_id}/files")
async def list_project_files(
    project_id: str,
    request: Request,
    sync: bool = Query(default=False),
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    if sync:
        await container.workspace_files.sync_index(project_id)
    return await container.workspace_files.list_files(project_id)


@router.get("/projects/{project_id}/files/content")
async def read_project_file(
    project_id: str,
    request: Request,
    path: str = Query(...),
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.workspace_files.read_file(project_id, path)
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.put("/projects/{project_id}/files/content")
async def write_project_file(
    project_id: str,
    payload: WriteFileRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.workspace_files.write_file(
            project_id,
            payload.path,
            payload.content,
            created_by=principal.name,
        )
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.delete("/projects/{project_id}/files/content")
async def delete_project_file(
    project_id: str,
    request: Request,
    path: str = Query(...),
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        ok = await container.workspace_files.delete_file(project_id, path)
        return {"deleted": ok, "path": path}
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/projects/{project_id}/files/upload", status_code=201)
async def upload_project_file(
    project_id: str,
    request: Request,
    file: UploadFile = File(...),
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> dict[str, Any]:
    container = get_container(request)
    filename = (file.filename or "upload.bin").replace("\\", "/").split("/")[-1]
    data = await file.read()
    try:
        return await container.workspace_files.save_bytes(
            project_id,
            f"uploads/{filename}",
            data,
            created_by=principal.name,
        )
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.get("/projects/{project_id}/artifacts/{artifact_id}/download")
async def download_artifact(
    project_id: str,
    artifact_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> FileResponse:
    container = get_container(request)
    try:
        target, art = await container.workspace_files.get_artifact_path(project_id, artifact_id)
        return FileResponse(str(target), media_type=art["mime_type"], filename=target.name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


# ── Build Templates ──

class RegisterTemplateRequest(BaseModel):
    name: str
    slug: str | None = None
    stack: str = "custom"
    description: str = ""
    source_type: str = "local_dir"
    source_ref: str
    commands: dict[str, str] = Field(default_factory=dict)
    conventions_prompt: str = ""


class ApplyTemplateRequest(BaseModel):
    template: str
    variables: dict[str, str] = Field(default_factory=dict)


@router.get("/templates")
async def list_templates(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {"items": await container.templates.list_templates()}


@router.post("/templates", status_code=201)
async def register_template(
    payload: RegisterTemplateRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.templates.register_template(payload.model_dump(), actor=principal)
    except (ValueError, UnsafeURLError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/projects/{project_id}/apply-template")
async def apply_template(
    project_id: str,
    payload: ApplyTemplateRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.templates.apply_template(
            payload.template,
            project_id,
            container.workspace_files,
            variables=payload.variables,
            actor=principal,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, UnsafeURLError, RuntimeError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── Project Media Generation ──

class MediaGenerateRequest(BaseModel):
    media_type: str = "image"  # image | video
    prompt: str = Field(..., min_length=1)
    negative_prompt: str = ""
    model: str | None = None
    thread_id: str | None = None
    preferred_resource_id: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)


@router.get("/projects/{project_id}/media")
async def list_project_media(
    project_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {"items": await container.media.list_media_jobs(project_id)}


@router.post("/projects/{project_id}/media/generate", status_code=201)
async def generate_project_media(
    project_id: str,
    payload: MediaGenerateRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.media.generate(
            media_type=payload.media_type,
            prompt=payload.prompt,
            negative_prompt=payload.negative_prompt,
            model=payload.model,
            params=payload.params,
            project_id=project_id,
            thread_id=payload.thread_id,
            preferred_resource_id=payload.preferred_resource_id,
            actor=principal,
        )
    except RoutingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


# ── Brain Memory / Knowledge Base & Failover Briefing ──

class SaveKnowledgeRequest(BaseModel):
    id: str | None = None
    category: str = "runbook"
    title: str = Field(..., min_length=1)
    content: str = Field(..., min_length=1)
    tags: list[str] = Field(default_factory=list)
    project_id: str | None = None


@router.get("/knowledge")
async def list_knowledge(
    request: Request,
    category: str | None = None,
    query: str | None = None,
    project_id: str | None = None,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {
        "items": await container.knowledge.list_entries(category=category, query=query, project_id=project_id),
        "last_agy_sync": await container.knowledge.get_last_sync(),
    }


@router.post("/knowledge", status_code=201)
async def save_knowledge(
    payload: SaveKnowledgeRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> dict[str, Any]:
    container = get_container(request)
    return await container.knowledge.save_entry(payload.model_dump(), actor=principal)


@router.delete("/knowledge/{entry_id}")
async def delete_knowledge(
    entry_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, Any]:
    container = get_container(request)
    ok = await container.knowledge.delete_entry(entry_id, actor=principal)
    if not ok:
        raise HTTPException(status_code=404, detail="Knowledge entry not found")
    return {"deleted": True, "id": entry_id}


@router.get("/failover/briefing")
async def get_failover_briefing(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    resources = await container.resources.list_resources()
    unhealthy_resources = [r for r in resources if r["state"] in ("UNAVAILABLE", "DEGRADED")]
    containers_res = await container.ops.list_containers()
    pending_proposals = await container.ops.list_proposals(status="PENDING")
    incidents = await container.knowledge.list_entries(category="incident", limit=5)
    projects = await container.workspace_agent.list_projects()
    return {
        "last_agy_sync": await container.knowledge.get_last_sync(),
        "mode": await container.mode.get_mode(),
        "unhealthy_resources": unhealthy_resources,
        "docker_proxy": {
            "configured": containers_res.get("configured", False),
            "containers_count": len(containers_res.get("containers", [])),
            "unhealthy_containers": [
                c for c in containers_res.get("containers", []) if c.get("state") != "running"
            ],
        },
        "pending_proposals": pending_proposals,
        "recent_incidents": incidents,
        "active_projects": [
            {
                "id": p["id"],
                "name": p["name"],
                "continuity_summary": p["continuity_summary"],
                "last_active_at": p["last_active_at"],
            }
            for p in projects[:6]
        ],
        "generated_at": utc_now_iso(),
    }


# ── Ops Diagnostics & Approval-Gated Action Proposals ──

class RejectProposalRequest(BaseModel):
    reason: str = "rejected by operator"


@router.get("/ops/containers")
async def ops_list_containers(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return await container.ops.list_containers()


@router.get("/ops/containers/{container_id}")
async def ops_inspect_container(
    container_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return await container.ops.inspect_container(container_id)


@router.get("/ops/containers/{container_id}/logs")
async def ops_container_logs(
    container_id: str,
    request: Request,
    tail: int = Query(default=100, ge=1, le=500),
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return await container.ops.container_logs(container_id, tail=tail)


@router.get("/ops/proposals")
async def ops_list_proposals(
    request: Request,
    status: str | None = None,
    project_id: str | None = None,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    return {"items": await container.ops.list_proposals(status=status, project_id=project_id)}


@router.post("/ops/proposals/{proposal_id}/approve")
async def ops_approve_proposal(
    proposal_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.ops.approve_proposal(proposal_id, actor=principal)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/ops/proposals/{proposal_id}/reject")
async def ops_reject_proposal(
    proposal_id: str,
    request: Request,
    payload: RejectProposalRequest | None = None,
    principal: Principal = Depends(require_scope(PermissionScope.CONTROL)),
) -> dict[str, Any]:
    container = get_container(request)
    try:
        return await container.ops.reject_proposal(
            proposal_id,
            reason=payload.reason if payload else "rejected by operator",
            actor=principal,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
