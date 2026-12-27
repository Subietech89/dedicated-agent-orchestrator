"""Tests for media generation (images/videos + ComfyUI), OpsDiagnosticsService, Brain Memory, failover briefing & new MCP tools."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse

from app.adapters.base import ProviderConfig
from app.adapters.comfyui import ComfyUIAdapter
from app.ops.diagnostics import OpsDiagnosticsService
from app.workers.mock_provider import MockProviderState, create_mock_provider_app


@pytest.mark.asyncio
async def test_image_generation_and_artifact_saving(app_client: tuple[Any, httpx.AsyncClient]) -> None:
    _, client = app_client
    await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})

    await client.post(
        "/api/resources",
        json={
            "id": "node-1",
            "display_name": "Node 1 LocalAI",
            "provider_type": "localai",
            "base_url": "http://node1.mock:8080",
            "is_gpu": True,
            "gpu_slot_limit": 1,
        },
    )
    val = (await client.post("/api/resources/node-1/validate")).json()
    assert val["observed_capabilities"]["image_generation"] is True
    await client.post("/api/resources/node-1/activate")

    # OpenAI-compatible endpoint
    img = await client.post("/v1/images/generations", json={"prompt": "neon cyber cat"})
    assert img.status_code == 200
    assert img.json()["data"][0]["b64_json"]

    # Project-scoped generation saves PNG artifact and exposes download
    proj = (await client.post("/api/projects", json={"name": "Art Studio", "category": "media"})).json()
    pid = proj["id"]
    pimg = await client.post(f"/api/projects/{pid}/media/generate", json={"media_type": "image", "prompt": "futuristic city"})
    assert pimg.status_code == 201
    assert len(pimg.json()["output_artifact_ids"]) == 1
    aid = pimg.json()["output_artifact_ids"][0]
    dl = await client.get(f"/api/projects/{pid}/artifacts/{aid}/download")
    assert dl.status_code == 200
    assert dl.headers["content-type"].startswith("image/png")


@pytest.mark.asyncio
async def test_comfyui_adapter_image_and_video() -> None:
    state = MockProviderState(name="comfy-mock")
    mock_app = create_mock_provider_app(state)
    adapter = ComfyUIAdapter(
        ProviderConfig(resource_id="comfy-1", provider_type="comfyui", base_url="http://comfy.mock:8188"),
        transport=httpx.ASGITransport(app=mock_app),
        poll_interval=0.01,
    )
    try:
        hc = await adapter.health_check()
        assert hc.healthy
        caps = await adapter.get_capabilities()
        assert caps.image_generation and caps.video_generation
        img = await adapter.generate_image({"prompt": "cyberpunk alley"})
        assert img["data"][0]["b64_json"]
        vid = await adapter.generate_video({"prompt": "flying cars"})
        assert vid["media_type"] == "video"
        assert vid["data"][0]["filename"].endswith(".mp4")
    finally:
        await adapter.close()


@pytest.mark.asyncio
async def test_ops_diagnostics_knowledge_failover_and_mcp(app_client: tuple[Any, httpx.AsyncClient]) -> None:
    app, client = app_client
    await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})

    # Wire a mock read-only Docker Socket Proxy into app.state.container.ops
    proxy = FastAPI()

    @proxy.get("/containers/json")
    async def _list() -> list[dict[str, Any]]:
        return [{"Id": "abcdef1234567890", "Names": ["/caddy"], "Image": "caddy:2", "State": "exited", "Status": "Exited (1)"}]

    @proxy.get("/containers/{cid}/json")
    async def _inspect(cid: str) -> dict[str, Any]:
        return {
            "Id": "abcdef1234567890",
            "Name": "/caddy",
            "Config": {"Image": "caddy:2"},
            "State": {"Status": "exited", "Running": False, "OOMKilled": False, "ExitCode": 1, "Error": "bind failed"},
            "RestartCount": 3,
            "Mounts": [],
        }

    @proxy.get("/containers/{cid}/logs")
    async def _logs(cid: str) -> PlainTextResponse:
        return PlainTextResponse("fatal error Bearer sk-supersecret1234567890")

    c = app.state.container
    c.ops = OpsDiagnosticsService(
        c.db,
        c.audit,
        c.events,
        docker_proxy_url="http://docker-proxy.mock:2375",
        allow_approved_actions=False,
        transport=httpx.ASGITransport(app=proxy),
    )

    containers = (await client.get("/api/ops/containers")).json()
    assert containers["configured"] is True
    assert containers["containers"][0]["names"] == ["caddy"]

    logs = (await client.get("/api/ops/containers/abcdef123456/logs")).json()
    assert "sk-supersecret1234567890" not in logs["logs"]
    assert "[REDACTED]" in logs["logs"]

    # Create & approve an advisory action proposal
    prp = await c.ops.propose_action(
        action_type="restart_container",
        target="caddy",
        impact_summary="Restart stopped Caddy proxy",
        command_preview="docker restart caddy",
        rollback_note="Check Caddyfile syntax first",
    )
    approved = (await client.post(f"/api/ops/proposals/{prp['id']}/approve")).json()
    assert approved["status"] == "APPROVED"
    assert "docker restart caddy" in approved["execution_result"]

    # Use new MCP tools to mirror agy Brain Memory & inspect failover briefing
    mcp_cred = (await client.post("/api/auth/mcp-credentials", json={"name": "agy-sync"})).json()["secret"]
    headers = {"Authorization": f"Bearer {mcp_cred}"}
    save_k = await client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {
                "name": "orchestrator.save_knowledge",
                "arguments": {"category": "topology", "title": "Gateway Network", "content": "Caddy fronts port 8000 on gateway net"},
            },
        },
    )
    assert save_k.json()["result"]["isError"] is False

    briefing = (await client.get("/api/failover/briefing")).json()
    assert briefing["last_agy_sync"] is not None
    assert briefing["docker_proxy"]["unhealthy_containers"][0]["names"] == ["caddy"]


@pytest.mark.asyncio
async def test_media_alias_resolution_2d_default_and_url_download(
    app_client: tuple[Any, httpx.AsyncClient],
) -> None:
    app, client = app_client
    await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})

    captured_requests: list[dict[str, Any]] = []
    png_bytes = b"\x89PNG\r\n\x1a\nfake-png-content"
    media_mock = FastAPI()

    @media_mock.get("/readyz")
    async def _readyz() -> dict[str, str]:
        return {"status": "ok"}

    @media_mock.get("/v1/models")
    async def _models() -> dict[str, Any]:
        return {
            "data": [
                {"id": "trellis2-4b-geometry"},
                {"id": "whisper-large"},
                {"id": "sd-dreamshaper-8"},
                {"id": "flux-dev"},
            ]
        }

    @media_mock.post("/v1/images/generations")
    async def _gen(payload: dict[str, Any]) -> dict[str, Any]:
        captured_requests.append(dict(payload))
        return {"data": [{"url": "http://media-dl.mock/out.png"}]}

    dl_mock = FastAPI()

    @dl_mock.get("/out.png")
    async def _out() -> Any:
        from fastapi.responses import Response

        return Response(content=png_bytes, media_type="image/png")

    c = app.state.container
    c.resources._transport_factory = lambda _res: httpx.ASGITransport(app=media_mock)
    c.media._download_transport = httpx.ASGITransport(app=dl_mock)

    await client.post(
        "/api/resources",
        json={
            "id": "multi-node",
            "display_name": "Multi-model LocalAI",
            "provider_type": "localai",
            "base_url": "http://multi.mock:8080",
            "is_gpu": True,
            "gpu_slot_limit": 1,
            "declared_capabilities": {"image_generation": True},
        },
    )
    await client.post("/api/resources/multi-node/validate")
    await client.post("/api/resources/multi-node/activate")

    proj = (await client.post("/api/projects", json={"name": "Media Regression", "category": "media"})).json()
    pid = proj["id"]

    # 1. No model & no alias -> skips trellis2/whisper, picks sd-dreamshaper-8, defaults size/response_format, downloads URL artifact
    r1 = await client.post(f"/api/projects/{pid}/media/generate", json={"media_type": "image", "prompt": "synthwave grid"})
    assert r1.status_code == 201
    assert captured_requests[-1]["model"] == "sd-dreamshaper-8"
    assert captured_requests[-1]["size"] == "512x512"
    assert captured_requests[-1]["response_format"] == "b64_json"
    assert all(v is not None for v in captured_requests[-1].values())
    assert len(r1.json()["output_artifact_ids"]) == 1
    aid1 = r1.json()["output_artifact_ids"][0]
    dl1 = await client.get(f"/api/projects/{pid}/artifacts/{aid1}/download")
    assert dl1.status_code == 200
    assert dl1.content == png_bytes

    # 2. Explicit enabled alias 'image-gen' resolves to target_model 'flux-dev'
    await client.post("/api/models/aliases", json={"alias": "image-gen", "target_model": "flux-dev"})
    r2 = await client.post(
        f"/api/projects/{pid}/media/generate",
        json={"media_type": "image", "prompt": "cyber skyline", "model": "image-gen"},
    )
    assert r2.status_code == 201
    assert captured_requests[-1]["model"] == "flux-dev"

    # 3. Omitting model with enabled 'image-gen' alias uses alias target_model
    r3 = await client.post(
        f"/api/projects/{pid}/media/generate",
        json={"media_type": "image", "prompt": "neon owl"},
    )
    assert r3.status_code == 201
    assert captured_requests[-1]["model"] == "flux-dev"

