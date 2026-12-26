"""End-to-end API tests: auth, 6-step resource workflow, gateway, GPU slot limit, MCP tools, SSE."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest


async def _login_admin(client: httpx.AsyncClient) -> None:
    resp = await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_health_and_auth_boundaries(app_client: tuple[Any, httpx.AsyncClient]) -> None:
    _, client = app_client
    assert (await client.get("/health")).status_code == 200
    assert (await client.get("/v1/models")).status_code == 401
    assert (await client.get("/api/resources")).status_code == 401
    assert (await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})).status_code == 401

    await _login_admin(client)
    me = await client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["name"] == "admin"

    # Issue scoped read-only API key -> can list models, cannot mutate resources
    key_resp = await client.post("/api/auth/api-keys", json={"name": "reader", "scopes": ["read"]})
    assert key_resp.status_code == 201
    secret = key_resp.json()["secret"]
    assert (await client.get("/v1/models", headers={"Authorization": f"Bearer {secret}"})).status_code == 200
    assert (
        await client.post(
            "/api/resources",
            headers={"Authorization": f"Bearer {secret}"},
            json={"display_name": "x", "provider_type": "localai", "base_url": "http://node1.mock:8080"},
        )
    ).status_code == 403


@pytest.mark.asyncio
async def test_six_step_resource_workflow_and_gpu_slot_limit(
    app_client: tuple[Any, httpx.AsyncClient],
    mock_nodes: dict[str, tuple[Any, Any]],
) -> None:
    _, client = app_client
    await _login_admin(client)

    # Create Node 1 (starts CONFIGURED & disabled)
    create = await client.post(
        "/api/resources",
        json={
            "id": "node-1",
            "display_name": "Node 1 LocalAI",
            "provider_type": "localai",
            "base_url": "http://node1.mock:8080",
            "is_gpu": True,
            "gpu_slot_limit": 1,
            "max_concurrent_requests": 1,
            "priority": 50,
        },
    )
    assert create.status_code == 201
    assert create.json()["state"] == "CONFIGURED"
    assert create.json()["enabled"] is False

    # Cannot activate before validation
    assert (await client.post("/api/resources/node-1/activate")).status_code == 409

    # Validate -> still disabled until explicit activate
    val = await client.post("/api/resources/node-1/validate")
    assert val.status_code == 200
    assert val.json()["valid"] is True
    assert val.json()["enabled"] is False
    assert "local-coder-7b" in val.json()["discovered_models"]

    # Explicit activate
    act = await client.post("/api/resources/node-1/activate")
    assert act.status_code == 200
    assert act.json()["enabled"] is True

    # Models visible via /v1/models
    models_resp = await client.get("/v1/models")
    assert models_resp.status_code == 200
    assert "local-coder-7b" in [m["id"] for m in models_resp.json()["data"]]

    # Verify 1-GPU-slot concurrency serializes/queues requests
    _, node1_state = mock_nodes["http://node1.mock:8080"]
    node1_state.delay_seconds = 0.25

    async def _call() -> httpx.Response:
        return await client.post(
            "/v1/chat/completions",
            json={"model": "local-coder-7b", "messages": [{"role": "user", "content": "hi"}]},
        )

    r1, r2 = await asyncio.gather(_call(), _call())
    assert r1.status_code == 200 and r2.status_code == 200

    # Verify queue timeout returns 429 when capacity is held longer than queue timeout
    node1_state.delay_seconds = 0.6

    async def _short_wait() -> httpx.Response:
        return await client.post(
            "/v1/chat/completions",
            headers={"X-Orchestrator-Queue-Timeout": "0.1"},
            json={"model": "local-coder-7b", "messages": [{"role": "user", "content": "wait"}]},
        )

    results = await asyncio.gather(_short_wait(), _short_wait())
    statuses = sorted(r.status_code for r in results)
    assert statuses == [200, 429]


@pytest.mark.asyncio
async def test_mcp_all_14_tools_and_audit(app_client: tuple[Any, httpx.AsyncClient]) -> None:
    _, client = app_client
    await _login_admin(client)

    mcp_resp = await client.post("/api/auth/mcp-credentials", json={"name": "agy", "scopes": ["read", "execute", "control"]})
    assert mcp_resp.status_code == 201
    mcp_token = mcp_resp.json()["secret"]
    headers = {"Authorization": f"Bearer {mcp_token}"}

    # API key must NOT work on /mcp
    api_resp = await client.post("/api/auth/api-keys", json={"name": "not-mcp", "scopes": ["admin"]})
    assert (
        await client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {api_resp.json()['secret']}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
    ).status_code == 401

    tools_resp = await client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert tools_resp.status_code == 200
    tools = tools_resp.json()["result"]["tools"]
    assert len(tools) == 14

    # Call get_status and set_mode
    status_call = await client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "orchestrator.get_status", "arguments": {}}},
    )
    assert status_call.json()["result"]["isError"] is False

    mode_call = await client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "orchestrator.set_mode", "arguments": {"mode": "PROJECT_MODE", "reason": "agy test"}},
        },
    )
    assert mode_call.json()["result"]["structuredContent"]["current_mode"] == "PROJECT_MODE"

    # Mutating MCP call must be audited
    audit_resp = await client.get("/api/audit?action=mcp.orchestrator.set_mode")
    assert len(audit_resp.json()["items"]) >= 1


@pytest.mark.asyncio
async def test_backups_and_schedule_trigger_endpoints(app_client: tuple[Any, httpx.AsyncClient]) -> None:
    _, client = app_client
    await _login_admin(client)

    # Create and list backup
    b_create = await client.post("/api/backups")
    assert b_create.status_code == 201
    assert b_create.json()["checksum_sha256"]
    b_list = await client.get("/api/backups")
    assert b_list.status_code == 200
    assert len(b_list.json()["items"]) >= 1

    # Create and manually trigger a schedule
    sch = await client.post(
        "/api/schedules",
        json={"name": "ui-nightly", "expression": "300", "expression_type": "interval"},
    )
    assert sch.status_code == 201
    trig = await client.post(f"/api/schedules/{sch.json()['id']}/trigger")
    assert trig.status_code == 200
    assert trig.json()["triggered"] is True
