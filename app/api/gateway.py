"""OpenAI-compatible gateway routes: GET /v1/models and POST /v1/chat/completions (Section 12)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.api.deps import get_container, require_scope
from app.gateway.router import QueueTimeoutError, RoutingError
from app.schemas import PermissionScope, Principal

router = APIRouter(prefix="/v1", tags=["gateway"])


@router.get("/models")
async def list_v1_models(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.READ)),
) -> dict[str, Any]:
    container = get_container(request)
    items = await container.models.list_available_models()
    return {"object": "list", "data": items}


@router.post("/chat/completions")
async def create_chat_completion(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> Any:
    container = get_container(request)
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "invalid_json", "message": "Invalid JSON body"}},
        ) from exc

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "invalid_request", "message": "Request body must be a JSON object"}},
        )

    stream = bool(payload.get("stream", False))
    workspace = request.headers.get("X-Orchestrator-Workspace", "[Home]")
    workload_class = request.headers.get("X-Orchestrator-Workload", "project").lower()
    allow_cloud_hdr = request.headers.get("X-Orchestrator-Allow-Cloud")
    request_allow_cloud = (
        allow_cloud_hdr.lower() == "true" if allow_cloud_hdr is not None else None
    )
    idempotency_key = request.headers.get("Idempotency-Key") or None
    queue_timeout_hdr = request.headers.get("X-Orchestrator-Queue-Timeout")
    queue_timeout = float(queue_timeout_hdr) if queue_timeout_hdr else None

    if stream:
        try:
            gen = container.gateway.stream_chat_completion(
                payload,
                actor=principal,
                workspace=workspace,
                workload_class=workload_class,
                queue_timeout_seconds=queue_timeout,
                request_allow_cloud=request_allow_cloud,
            )
            # Prime? We return StreamingResponse directly; errors before first chunk yield SSE error or 404/429
            return StreamingResponse(
                gen,
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )
        except RoutingError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"error": {"code": exc.error_code, "message": str(exc)}},
            ) from exc

    try:
        result, meta = await container.gateway.chat_completion(
            payload,
            actor=principal,
            workspace=workspace,
            workload_class=workload_class,
            queue_timeout_seconds=queue_timeout,
            request_allow_cloud=request_allow_cloud,
            idempotency_key=idempotency_key,
        )
    except QueueTimeoutError as exc:
        raise HTTPException(
            status_code=429,
            detail={"error": {"code": exc.error_code, "message": str(exc)}},
        ) from exc
    except RoutingError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": {"code": exc.error_code, "message": str(exc)}},
        ) from exc

    headers = {
        "X-Orchestrator-Job-Id": meta["job_id"],
        "X-Orchestrator-Resource-Id": meta["resource_id"],
        "X-Orchestrator-Model": meta["target_model"],
    }
    return JSONResponse(content=result, headers=headers)


@router.post("/images/generations")
async def create_image_generation(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.EXECUTE)),
) -> Any:
    container = get_container(request)
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
    if not isinstance(payload, dict) or not payload.get("prompt"):
        raise HTTPException(status_code=400, detail="Missing required 'prompt' field")
    try:
        result = await container.media.generate(
            media_type="image",
            prompt=str(payload["prompt"]),
            negative_prompt=str(payload.get("negative_prompt", "")),
            model=payload.get("model"),
            params={k: v for k, v in payload.items() if k not in ("prompt", "negative_prompt", "model")},
            project_id=request.headers.get("X-Orchestrator-Project-Id") or None,
            actor=principal,
        )
        return JSONResponse(
            content={"created": result.get("created", 0), "data": result["data"], "media_id": result["id"]},
            headers={"X-Orchestrator-Resource-Id": result["resource_id"]},
        )
    except RoutingError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": {"code": exc.error_code, "message": str(exc)}},
        ) from exc
