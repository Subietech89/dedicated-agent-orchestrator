"""Integration & recovery tests: priority fallback, PROJECT_MODE deferral, pipelines, restart recovery, security."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.main import create_app


@pytest.mark.asyncio
async def test_priority_routing_fallback_pipeline_and_mode(
    app_client: tuple[Any, httpx.AsyncClient],
    mock_nodes: dict[str, tuple[Any, Any]],
) -> None:
    app, client = app_client
    await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})

    # Register Node 1 (priority 50) & Node 2 (priority 90)
    for rid, name, ptype, url, prio in (
        ("node-1", "Node 1 LocalAI", "localai", "http://node1.mock:8080", 50),
        ("node-2", "Node 2 Gaming PC", "ollama", "http://node2.mock:11434", 90),
    ):
        assert (
            await client.post(
                "/api/resources",
                json={"id": rid, "display_name": name, "provider_type": ptype, "base_url": url, "priority": prio, "is_gpu": True, "gpu_slot_limit": 1},
            )
        ).status_code == 201
        assert (await client.post(f"/api/resources/{rid}/validate")).json()["valid"] is True
        assert (await client.post(f"/api/resources/{rid}/activate")).status_code == 200

    # Higher-priority Node 2 should serve shared-model
    r_high = await client.post(
        "/v1/chat/completions",
        json={"model": "shared-model", "messages": [{"role": "user", "content": "route test"}]},
    )
    assert r_high.status_code == 200
    assert r_high.headers["X-Orchestrator-Resource-Id"] == "node-2"

    # Pause Node 2 -> seamless fallback to Node 1
    assert (await client.post("/api/resources/node-2/pause", json={"reason": "gaming"})).status_code == 200
    r_fb = await client.post(
        "/v1/chat/completions",
        json={"model": "shared-model", "messages": [{"role": "user", "content": "fallback test"}]},
    )
    assert r_fb.status_code == 200
    assert r_fb.headers["X-Orchestrator-Resource-Id"] == "node-1"

    # Launch full Architect -> Coder -> Reviewer -> Tester pipeline
    pip_resp = await client.post(
        "/api/pipelines",
        json={"name": "Integration Pipeline", "brief": "Build feature X", "workspace": "[Home]", "model": "shared-model"},
    )
    assert pip_resp.status_code == 201
    pip_id = pip_resp.json()["id"]
    completed = await app.state.container.pipelines.wait_for_pipeline(pip_id, timeout=10.0)
    assert completed["state"] == "SUCCEEDED"
    assert len(completed["steps"]) == 4
    assert len(completed["handoffs"]) == 4

    # PROJECT_MODE blocks/defers new background jobs
    assert (await client.get("/api/mode")).json()["current_mode"] == "PROJECT_MODE"
    bg_job = await client.post("/api/jobs", json={"request_type": "nightly", "workload_class": "background"})
    assert bg_job.status_code == 201
    assert bg_job.json()["state"] == "PAUSED"

    # Continuity "Where We Left Off" summary is populated
    cont = await client.get("/api/continuity?workspace=[Home]")
    assert cont.status_code == 200
    assert cont.json()["summaries"][0]["pipeline_id"] == pip_id

    # Auto-return returns to DAILY_SCHEDULE once idle & grace=0
    returned = await app.state.container.mode.check_auto_return()
    assert returned is not None and returned["current_mode"] == "DAILY_SCHEDULE"


@pytest.mark.asyncio
async def test_streaming_no_retry_after_first_chunk(
    app_client: tuple[Any, httpx.AsyncClient],
    mock_nodes: dict[str, tuple[Any, Any]],
) -> None:
    app, client = app_client
    await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})

    for rid, url, prio in (("node-1", "http://node1.mock:8080", 50), ("node-2", "http://node2.mock:11434", 90)):
        await client.post(
            "/api/resources",
            json={"id": rid, "display_name": rid, "provider_type": "localai", "base_url": url, "priority": prio},
        )
        await client.post(f"/api/resources/{rid}/validate")
        await client.post(f"/api/resources/{rid}/activate")

    _, s1 = mock_nodes["http://node1.mock:8080"]
    s1.request_count = 0

    orig_build = app.state.container.resources.build_adapter

    async def _streaming_build(resource: dict[str, Any]) -> Any:
        adapter = await orig_build(resource)
        if resource["id"] == "node-2":
            async def _failing_stream(payload: dict[str, Any], *, timeout_seconds: float | None = None) -> Any:
                yield 'data: {"choices":[{"index":0,"delta":{"content":"chunk1"}}]}'
                yield 'data: {"choices":[{"index":0,"delta":{"content":"chunk2"}}]}'
                raise RuntimeError("Simulated mid-stream drop")
            adapter.stream_completion = _failing_stream  # type: ignore[method-assign]
        return adapter

    app.state.container.resources.build_adapter = _streaming_build

    resp = await client.post(
        "/v1/chat/completions",
        json={"model": "shared-model", "stream": True, "messages": [{"role": "user", "content": "one two three four five"}]},
    )
    assert resp.status_code == 200
    assert "chunk1" in resp.text
    assert "stream_interrupted" in resp.text
    # Node 1 must NOT have been retried after Node 2 started streaming
    assert s1.request_count == 0


@pytest.mark.asyncio
async def test_restart_recovery_persists_state(tmp_path: Path, transport_factory: Any) -> None:
    settings = Settings(
        env="test",
        secret_key="recovery-test-secret-key-1234567890",
        admin_username="admin",
        admin_password="pw",
        database_path=str(tmp_path / "recover.db"),
        backup_dir=str(tmp_path / "backups"),
        workspaces_dir=str(tmp_path / "workspaces"),
        frontend_dist_dir=str(tmp_path / "no-dist"),
        enable_background_tasks=False,
    )

    app1 = create_app(settings, transport_factory=transport_factory)
    async with app1.router.lifespan_context(app1):
        c1 = app1.state.container
        await c1.mode.set_mode("PROJECT_MODE", manual_override=True, reason="before restart")
        res = await c1.resources.create_resource(
            {"id": "persist-1", "display_name": "Node 1", "provider_type": "localai", "base_url": "http://node1.mock:8080"}
        )
        await c1.resources.validate_resource(res["id"])
        # Simulate orphaned RUNNING job from crash
        job = await c1.jobs.create_job({"request_type": "crash-test"})
        await c1.db.execute("UPDATE jobs SET state = 'RUNNING' WHERE id = ?", (job["id"],))

    # Boot fresh app instance pointing at same SQLite file
    app2 = create_app(settings, transport_factory=transport_factory)
    async with app2.router.lifespan_context(app2):
        c2 = app2.state.container
        mode = await c2.mode.get_mode()
        assert mode["current_mode"] == "PROJECT_MODE"
        assert mode["manual_override"] is True
        assert await c2.resources.get_resource("persist-1") is not None
        recovered_job = await c2.jobs.get_job(job["id"])
        assert recovered_job is not None and recovered_job["state"] == "PAUSED"


@pytest.mark.asyncio
async def test_sse_last_event_id_replay_and_secret_masking(app_client: tuple[Any, httpx.AsyncClient]) -> None:
    app, client = app_client
    await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})

    # Store a provider credential; ensure raw value never leaks in list/audit/SSE
    secret_val = "sk-very-secret-provider-key-99999"
    store = await client.post(
        "/api/resources/credentials",
        json={"ref": "test-provider-key", "secret_value": secret_val, "description": "test"},
    )
    assert store.status_code == 201
    assert secret_val not in store.text

    e1 = await app.state.container.events.publish("test.one", {"token": secret_val, "ok": True})
    e2 = await app.state.container.events.publish("test.two", {"note": f"leaked {secret_val}"})
    assert secret_val not in str(e1.payload)
    assert secret_val not in str(e2.payload)

    replayed = await app.state.container.events.replay_since(e1.id)
    assert any(ev.id == e2.id for ev in replayed)
    assert all(secret_val not in str(ev.payload) for ev in replayed)
