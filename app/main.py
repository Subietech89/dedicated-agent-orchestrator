"""FastAPI application entrypoint for Dedicated Agent Orchestrator."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api.auth import router as auth_router
from app.api.control import router as control_router
from app.api.gateway import router as gateway_router
from app.api.projects import router as projects_router
from app.api.resources import router as resources_router
from app.config import Settings, get_settings
from app.container import AppContainer
from app.logging import configure_logging, request_id_var
from app.mcp.server import router as mcp_router


def create_app(
    settings: Settings | None = None,
    *,
    transport_factory: Any = None,
    docker_proxy_transport: Any = None,
    callback_transport: Any = None,
    oidc_transport: Any = None,
) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(cfg.log_level, cfg.log_format)
    container = AppContainer(
        cfg,
        transport_factory=transport_factory,
        docker_proxy_transport=docker_proxy_transport,
        callback_transport=callback_transport,
        oidc_transport=oidc_transport,
    )

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        await container.startup()
        try:
            yield
        finally:
            await container.shutdown()

    application = FastAPI(
        title="Dedicated Agent Orchestrator",
        version=__version__,
        description="Provider-neutral AI orchestration control plane & Workspace Studio.",
        lifespan=lifespan,
    )
    application.state.container = container

    @application.middleware("http")
    async def correlation_id_middleware(request: Request, call_next: Any) -> Any:
        req_id = request.headers.get("X-Request-ID") or f"req_{uuid.uuid4().hex[:12]}"
        token = request_id_var.set(req_id)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            request_id_var.reset(token)

    @application.get("/health", tags=["health"])
    async def health() -> dict[str, Any]:
        schema_ver = await container.db.current_schema_version()
        return {
            "status": "ok",
            "version": __version__,
            "schema_version": schema_ver,
        }

    application.include_router(auth_router)
    application.include_router(gateway_router)
    application.include_router(resources_router)
    application.include_router(control_router)
    application.include_router(projects_router)
    application.include_router(mcp_router)

    # Serve compiled React dashboard if present
    dist_dir = Path(cfg.frontend_dist_dir)
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        assets_dir = dist_dir / "assets"
        if assets_dir.exists():
            application.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @application.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str) -> Any:
            if full_path.startswith(("api/", "v1/", "mcp", "health")):
                return JSONResponse(status_code=404, content={"detail": "Not found"})
            target = dist_dir / full_path
            if full_path and target.is_file() and dist_dir.resolve() in target.resolve().parents:
                return FileResponse(str(target))
            return FileResponse(str(dist_dir / "index.html"))

    return application


app = create_app()
