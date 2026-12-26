"""Standalone MCP HTTP server entrypoint: python -m app.mcp"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from app import __version__
from app.config import get_settings
from app.container import AppContainer
from app.mcp.server import router as mcp_router


def build_standalone_mcp_app() -> FastAPI:
    cfg = get_settings()
    container = AppContainer(cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await container.startup()
        try:
            yield
        finally:
            await container.shutdown()

    mcp_app = FastAPI(
        title="Dedicated Agent Orchestrator MCP Server",
        version=__version__,
        lifespan=lifespan,
    )
    mcp_app.state.container = container

    @mcp_app.get("/health")
    async def _health() -> dict[str, str]:
        return {"status": "ok", "service": "mcp"}

    mcp_app.include_router(mcp_router)
    return mcp_app


if __name__ == "__main__":
    port = int(os.environ.get("MCP_PORT", "8001"))
    uvicorn.run(build_standalone_mcp_app(), host="0.0.0.0", port=port)
