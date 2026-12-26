"""Shared test fixtures providing isolated SQLite DBs and in-process mock AI providers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from app.config import Settings
from app.main import create_app
from app.workers.mock_provider import MockProviderState, create_mock_provider_app


@pytest.fixture
def mock_nodes() -> dict[str, tuple[FastAPI, MockProviderState]]:
    s1 = MockProviderState(name="node1-localai", models=["local-coder-7b", "shared-model"])
    s2 = MockProviderState(name="node2-gaming", models=["shared-model", "gaming-xl"])
    return {
        "http://node1.mock:8080": (create_mock_provider_app(s1), s1),
        "http://node2.mock:11434": (create_mock_provider_app(s2), s2),
    }


@pytest.fixture
def transport_factory(mock_nodes: dict[str, tuple[FastAPI, MockProviderState]]) -> Any:
    def _factory(resource: dict[str, Any]) -> httpx.AsyncBaseTransport:
        base_url = str(resource["base_url"]).rstrip("/")
        app_tuple = mock_nodes.get(base_url)
        if app_tuple is None:
            # Default to node1 for unknown mock URLs only if explicitly matching
            raise AssertionError(f"Unexpected mock URL in test: {base_url}")
        return httpx.ASGITransport(app=app_tuple[0])

    return _factory


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    return Settings(
        env="test",
        secret_key="test-secret-key-for-orchestrator-unit-tests-123456",
        admin_username="admin",
        admin_password="test-admin-password",
        cookie_secure=False,
        database_path=str(tmp_path / "orchestrator.db"),
        backup_dir=str(tmp_path / "backups"),
        allow_cloud_providers=False,
        enable_background_tasks=False,
        queue_timeout_seconds=1.5,
        request_timeout_seconds=5.0,
        mode_grace_period_seconds=0,
        workspaces_dir=str(tmp_path / "workspaces"),
        scaffolds_dir=str(Path(__file__).resolve().parent.parent / "scaffolds"),
        enable_workspace_exec=True,
        frontend_dist_dir=str(tmp_path / "no-dist"),
    )


@pytest_asyncio.fixture
async def app_client(
    test_settings: Settings,
    transport_factory: Any,
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    application = create_app(test_settings, transport_factory=transport_factory)
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield application, client
