"""Adapter contract tests against all mock provider scenarios (Section 28)."""

from __future__ import annotations

import httpx
import pytest

from app.adapters.base import ProviderConfig, ProviderError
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
