"""Standalone MCP HTTP server entrypoint: python -m app.mcp"""

from __future__ import annotations

import os

import uvicorn
from fastapi import FastAPI

from app.config import get_settings
from app.container import AppContainer
from app.mcp.server import router as mcp_router


def build_standalone_mcp_app() -> FastAPI:
    cfg = get_settings()
    container = AppContainer(cfg)
    mcp_app = FastAPI(title="Dedicated Agent Orchestrator MCP Server", version="0.1.0")
    mcp_app.state.container = container

    @mcp_app.on_event("startup")
    async def _startup() -> None:
        await container.startup()

    @mcp_app.on_event("shutdown")
    async def _shutdown() -> None:
        await container.shutdown()

    @mcp_app.get("/health")
    async def _health() -> dict[str, str]:
        return {"status": "ok", "service": "mcp"}

    mcp_app.include_router(mcp_router)
    return mcp_app


if __name__ == "__main__":
    port = int(os.environ.get("MCP_PORT", "8001"))
    uvicorn.run(build_standalone_mcp_app(), host="0.0.0.0", port=port)
