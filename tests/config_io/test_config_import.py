"""Tests for declarative YAML/JSON config import, dry-run, secret rejection, and startup bootstrap."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


@pytest.mark.asyncio
async def test_config_import_examples_roundtrip_idempotency_and_secret_rejection(
    app_client: tuple[Any, httpx.AsyncClient],
) -> None:
    _, client = app_client
    login = await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})
    assert login.status_code == 200

    res_yaml = (REPO_ROOT / "examples" / "resources.example.yaml").read_text(encoding="utf-8")
    pipe_yaml = (REPO_ROOT / "examples" / "pipelines.example.yaml").read_text(encoding="utf-8")

    # 1. Dry-run validates without mutating database
    dry = await client.post("/api/settings/import", json={"content": res_yaml, "dry_run": True})
    assert dry.status_code == 200
    assert dry.json()["dry_run"] is True
    assert dry.json()["imported"]["resources"] == 2
    assert len((await client.get("/api/resources")).json()["items"]) == 0

    # 2. Real import creates resources
    imp = await client.post("/api/settings/import", json={"content": res_yaml, "dry_run": False})
    assert imp.status_code == 200
    assert imp.json()["imported"]["resources"] == 2
    assert len((await client.get("/api/resources")).json()["items"]) == 2

    # 3. Re-import is idempotent (updates rather than duplicates)
    imp2 = await client.post("/api/settings/import", json={"content": res_yaml, "dry_run": False})
    assert imp2.status_code == 200
    assert imp2.json()["updated"]["resources"] == 2
    assert len((await client.get("/api/resources")).json()["items"]) == 2

    # 4. Single-pipeline YAML shorthand matching examples/pipelines.example.yaml
    p_imp = await client.post("/api/settings/import", json={"content": pipe_yaml, "auto_start_pipelines": False})
    assert p_imp.status_code == 200
    assert p_imp.json()["imported"]["pipelines"] == 1
    p_imp2 = await client.post("/api/settings/import", json={"content": pipe_yaml, "auto_start_pipelines": False})
    assert p_imp2.status_code == 200
    assert p_imp2.json()["skipped"]["pipelines"] == 1

    # 5. Secret-free JSON export round-trip
    exported = (await client.get("/api/settings/export")).json()
    roundtrip = await client.post("/api/settings/import", json={"content": exported, "format": "json"})
    assert roundtrip.status_code == 200
    assert roundtrip.json()["updated"]["resources"] == 2

    # 6. Plaintext secrets and auth tables are rejected
    bad_secret = await client.post(
        "/api/settings/import",
        json={
            "content": "resources:\n  - id: bad\n    display_name: Bad\n    provider_type: openai\n    base_url: https://api.openai.com\n    api_key: sk-live-secret\n"
        },
    )
    assert bad_secret.status_code == 400
    assert "api_key" in bad_secret.json()["detail"]

    bad_table = await client.post(
        "/api/settings/import",
        json={"content": {"tables": {"provider_credentials": []}}, "format": "json"},
    )
    assert bad_table.status_code == 400


@pytest.mark.asyncio
async def test_startup_bootstrap_config_dir(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "bootstrap"
    cfg_dir.mkdir()
    (cfg_dir / "01-resources.yaml").write_text(
        (REPO_ROOT / "examples" / "resources.example.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    settings = Settings(
        env="test",
        secret_key="test-secret-key-bootstrap-1234567890",
        admin_username="admin",
        admin_password="test-admin-password",
        database_path=str(tmp_path / "boot.db"),
        backup_dir=str(tmp_path / "backups"),
        workspaces_dir=str(tmp_path / "workspaces"),
        bootstrap_config_dir=str(cfg_dir),
        enable_background_tasks=False,
        frontend_dist_dir=str(tmp_path / "no-dist"),
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        resources = await app.state.container.resources.list_resources()
        ids = {r["id"] for r in resources}
        assert "node-1-localai" in ids
        assert "node-2-gaming-pc" in ids
