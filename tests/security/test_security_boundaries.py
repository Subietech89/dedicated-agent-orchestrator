"""Security boundary tests: login rate limiting, cloud opt-in denial, handoff redaction, MCP scope denial."""

from __future__ import annotations

from typing import Any

import httpx
import pytest


async def _login_admin(client: httpx.AsyncClient) -> None:
    resp = await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_login_rate_limiting_returns_429(app_client: tuple[Any, httpx.AsyncClient]) -> None:
    _, client = app_client
    for _ in range(5):
        r = await client.post("/api/auth/login", json={"username": "admin", "password": "wrong-password"})
        assert r.status_code == 401
    limited = await client.post("/api/auth/login", json={"username": "admin", "password": "wrong-password"})
    assert limited.status_code == 429


@pytest.mark.asyncio
async def test_cloud_provider_blocked_by_default_during_routing(
    app_client: tuple[Any, httpx.AsyncClient],
) -> None:
    app, client = app_client
    await _login_admin(client)

    # Register and store a dummy credential for an OpenAI cloud node
    await client.post(
        "/api/resources/credentials",
        json={"ref": "openai-test-ref", "secret_value": "sk-dummy-cloud-test-123456789"},
    )
    res = await client.post(
        "/api/resources",
        json={
            "id": "cloud-node",
            "display_name": "Cloud OpenAI",
            "provider_type": "openai",
            "base_url": "http://node1.mock:8080",
            "network_location": "cloud",
            "auth_ref": "openai-test-ref",
            "priority": 100,
        },
    )
    assert res.status_code == 201

    # Simulate validated/enabled cloud resource to ensure routing policy itself blocks it
    await app.state.container.db.execute(
        "UPDATE resources SET state = 'HEALTHY', enabled = 1, supported_models_json = '[\"shared-model\"]' WHERE id = 'cloud-node'"
    )

    resp = await client.post(
        "/v1/chat/completions",
        headers={"X-Orchestrator-Allow-Cloud": "true"},
        json={"model": "shared-model", "messages": [{"role": "user", "content": "private data"}]},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_handoff_redacts_secrets_and_readonly_mcp_denied_with_audit(
    app_client: tuple[Any, httpx.AsyncClient],
) -> None:
    _, client = app_client
    await _login_admin(client)

    pipe = await client.post(
        "/api/pipelines",
        json={"name": "Sec Pipe", "brief": "test", "auto_start": False},
    )
    assert pipe.status_code == 201
    pid = pipe.json()["id"]

    secret = "sk-leak-attempt-9876543210abcdef"
    handoff = await client.post(
        f"/api/pipelines/{pid}/handoffs",
        json={"author": "Coder", "handoff_report": f"used key {secret}", "pass_fail": "PASS"},
    )
    assert handoff.status_code == 201
    assert secret not in handoff.text
    assert "[REDACTED]" in handoff.json()["handoff_report"]

    # Read-only MCP credential must be denied on mutating tool with audit record
    mcp_resp = await client.post("/api/auth/mcp-credentials", json={"name": "ro-agy", "scopes": ["read"]})
    assert mcp_resp.status_code == 201
    mcp_token = mcp_resp.json()["secret"]

    denied = await client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {mcp_token}"},
        json={
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "orchestrator.set_mode", "arguments": {"mode": "PROJECT_MODE"}},
        },
    )
    assert denied.status_code == 200
    assert denied.json()["error"]["code"] == -32003

    audit_resp = await client.get("/api/audit?action=mcp.orchestrator.set_mode")
    assert any(item["status"] == "denied" and item["actor"] == "ro-agy" for item in audit_resp.json()["items"])
