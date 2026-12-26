"""Adapter contract tests against all mock provider scenarios (Section 28)."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI, Header, Request
from fastapi.responses import StreamingResponse

from app.adapters.base import ProviderConfig, ProviderError
from app.adapters.cloud import ANTHROPIC_API_VERSION, AnthropicAdapter
from app.adapters.lmstudio import LMStudioAdapter
from app.adapters.localai import LocalAIAdapter
from app.adapters.ollama import OllamaAdapter
from app.adapters.openaicompatible import OpenAICompatibleAdapter
from app.workers.mock_provider import MockProviderState, create_mock_provider_app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "adapter_cls,ptype",
    [
        (LocalAIAdapter, "localai"),
        (OllamaAdapter, "ollama"),
        (LMStudioAdapter, "lmstudio"),
        (OpenAICompatibleAdapter, "openai_compatible"),
    ],
)
async def test_adapter_contracts_healthy_and_streaming(adapter_cls: type[OpenAICompatibleAdapter], ptype: str) -> None:
    state = MockProviderState(name=f"mock-{ptype}", models=["local-coder-7b"])
    mock_app = create_mock_provider_app(state)
    adapter = adapter_cls(
        ProviderConfig(resource_id="r1", provider_type=ptype, base_url="http://mock:8080"),
        transport=httpx.ASGITransport(app=mock_app),
    )
    try:
        ok, errs = adapter.validate_configuration()
        assert ok and not errs

        hc = await adapter.health_check()
        assert hc.healthy and hc.network_reachable and hc.backend_ready

        models = await adapter.list_models()
        assert [m.id for m in models] == ["local-coder-7b"]

        comp = await adapter.create_completion(
            {"model": "local-coder-7b", "messages": [{"role": "user", "content": "ping"}]}
        )
        assert "ping" in comp["choices"][0]["message"]["content"]

        chunks = [line async for line in adapter.stream_completion({"model": "local-coder-7b", "messages": [{"role": "user", "content": "stream test"}]})]
        assert any("[DONE]" in c for c in chunks)

        cancel_resp = await adapter.cancel_request("req-1")
        assert cancel_resp["supported"] is False
    finally:
        await adapter.close()


@pytest.mark.asyncio
async def test_adapter_failure_scenarios() -> None:
    state = MockProviderState(name="mock-failures", models=["m1"])
    mock_app = create_mock_provider_app(state)
    adapter = LocalAIAdapter(
        ProviderConfig(resource_id="r1", provider_type="localai", base_url="http://mock:8080"),
        transport=httpx.ASGITransport(app=mock_app),
    )
    try:
        # Offline
        state.mode = "offline"
        assert not (await adapter.health_check()).healthy

        # Auth fail
        state.mode = "auth_fail"
        hc_auth = await adapter.health_check()
        assert not hc_auth.healthy and "auth" in (hc_auth.error or "").lower()

        # Model not found
        state.mode = "model_not_found"
        with pytest.raises(ProviderError) as exc_404:
            await adapter.create_completion({"model": "missing", "messages": [{"role": "user", "content": "hi"}]})
        assert exc_404.value.status_code == 404 and not exc_404.value.retryable

        # Capacity exhaustion (429)
        state.mode = "capacity_exhaustion"
        with pytest.raises(ProviderError) as exc_429:
            await adapter.create_completion({"model": "m1", "messages": [{"role": "user", "content": "hi"}]})
        assert exc_429.value.status_code == 429 and exc_429.value.retryable

        # Slow / timeout
        state.mode = "slow"
        state.delay_seconds = 0.5
        with pytest.raises(ProviderError) as exc_to:
            await adapter.create_completion(
                {"model": "m1", "messages": [{"role": "user", "content": "hi"}]},
                timeout_seconds=0.05,
            )
        assert exc_to.value.error_code == "timeout"
    finally:
        await adapter.close()


@pytest.mark.asyncio
async def test_anthropic_native_adapter() -> None:
    fake = FastAPI()
    seen_headers: dict[str, str] = {}
    seen_body: dict[str, object] = {}

    @fake.get("/v1/models")
    async def _models(x_api_key: str = Header(default=""), anthropic_version: str = Header(default="")) -> dict[str, object]:
        assert x_api_key == "sk-ant-test"
        assert anthropic_version == ANTHROPIC_API_VERSION
        return {"data": [{"id": "claude-sonnet-4"}]}

    @fake.post("/v1/messages")
    async def _messages(request: Request, x_api_key: str = Header(default=""), anthropic_version: str = Header(default="")) -> object:
        seen_headers["x-api-key"] = x_api_key
        seen_headers["anthropic-version"] = anthropic_version
        body = await request.json()
        seen_body.update(body)
        if body.get("stream"):
            async def _gen():
                yield f"event: content_block_delta\ndata: {json.dumps({'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': 'hello '}})}\n\n"
                yield f"event: content_block_delta\ndata: {json.dumps({'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': 'claude'}})}\n\n"
                yield f"event: message_stop\ndata: {json.dumps({'type': 'message_stop'})}\n\n"
            return StreamingResponse(_gen(), media_type="text/event-stream")
        return {
            "id": "msg_123",
            "model": body["model"],
            "content": [{"type": "text", "text": "native reply"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }

    adapter = AnthropicAdapter(
        ProviderConfig(
            resource_id="ant-1",
            provider_type="anthropic",
            base_url="http://anthropic.mock",
            api_key="sk-ant-test",
        ),
        transport=httpx.ASGITransport(app=fake),
    )
    try:
        assert adapter.is_cloud is True
        hc = await adapter.health_check()
        assert hc.healthy
        models = await adapter.list_models()
        assert [m.id for m in models] == ["claude-sonnet-4"]

        comp = await adapter.create_completion(
            {
                "model": "claude-sonnet-4",
                "messages": [
                    {"role": "system", "content": "Be concise."},
                    {"role": "user", "content": "Hi"},
                ],
            }
        )
        assert seen_headers["x-api-key"] == "sk-ant-test"
        assert seen_headers["anthropic-version"] == ANTHROPIC_API_VERSION
        assert seen_body["system"] == "Be concise."
        assert comp["choices"][0]["message"]["content"] == "native reply"
        assert comp["usage"]["total_tokens"] == 15

        chunks = [
            line
            async for line in adapter.stream_completion(
                {"model": "claude-sonnet-4", "messages": [{"role": "user", "content": "Hi"}]}
            )
        ]
        assert any("hello " in c for c in chunks)
        assert any("claude" in c for c in chunks)
        assert chunks[-1] == "data: [DONE]"
    finally:
        await adapter.close()
