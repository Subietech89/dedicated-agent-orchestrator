"""Generic OpenAI-compatible HTTP provider adapter."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.adapters.base import (
    CapabilityReport,
    HealthCheckResult,
    ModelInfo,
    ProviderConfig,
    ProviderError,
    ResourceProvider,
)
from app.safety.ssrf import UnsafeURLError, validate_http_url


class OpenAICompatibleAdapter(ResourceProvider):
    """Connects to any OpenAI-compatible HTTP endpoint (/v1/models, /v1/chat/completions)."""

    provider_type: str = "openai_compatible"
    is_cloud: bool = False
    default_health_path: str = "/v1/models"

    def __init__(
        self,
        config: ProviderConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(config)
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            headers = dict(self.config.extra_headers)
            if self.config.api_key:
                headers["Authorization"] = f"Bearer {self.config.api_key}"
            self._client = httpx.AsyncClient(
                base_url=self.config.base_url.rstrip("/"),
                headers=headers,
                verify=self.config.tls_verify,
                timeout=httpx.Timeout(self.config.timeout_seconds, connect=10.0),
                transport=self._transport,
            )
        return self._client

    def validate_configuration(self) -> tuple[bool, list[str]]:
        errors: list[str] = []
        try:
            validate_http_url(self.config.base_url, allow_private=True)
        except UnsafeURLError as exc:
            errors.append(str(exc))
        if self.config.health_url and not self.config.health_url.startswith("/"):
            try:
                validate_http_url(self.config.health_url, allow_private=True)
            except UnsafeURLError as exc:
                errors.append(f"health_url: {exc}")
        return (len(errors) == 0, errors)

    def _health_target(self) -> str:
        return self.config.health_url or self.default_health_path

    async def health_check(self) -> HealthCheckResult:
        started = time.perf_counter()
        target = self._health_target()
        try:
            resp = await self._get_client().get(target, timeout=10.0)
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            if resp.status_code in (401, 403):
                return HealthCheckResult(
                    healthy=False,
                    network_reachable=True,
                    backend_ready=False,
                    latency_ms=latency_ms,
                    error=f"Authentication failed (HTTP {resp.status_code})",
                )
            if resp.status_code >= 500:
                return HealthCheckResult(
                    healthy=False,
                    network_reachable=True,
                    backend_ready=False,
                    latency_ms=latency_ms,
                    error=f"Backend unavailable (HTTP {resp.status_code})",
                )
            if resp.status_code >= 400:
                return HealthCheckResult(
                    healthy=False,
                    network_reachable=True,
                    backend_ready=False,
                    latency_ms=latency_ms,
                    error=f"Health check HTTP {resp.status_code}",
                )
            return HealthCheckResult(
                healthy=True,
                network_reachable=True,
                backend_ready=True,
                models_available=(target.endswith("/models")),
                latency_ms=latency_ms,
                details={"status_code": resp.status_code, "endpoint": target},
            )
        except httpx.TimeoutException:
            return HealthCheckResult(
                healthy=False,
                network_reachable=False,
                backend_ready=False,
                error="Health check timed out",
            )
        except httpx.HTTPError as exc:
            return HealthCheckResult(
                healthy=False,
                network_reachable=False,
                backend_ready=False,
                error=f"Network error: {exc}",
            )

    async def readiness_check(self) -> HealthCheckResult:
        health = await self.health_check()
        if not health.healthy:
            return health
        try:
            models = await self.list_models()
            health.models_available = len(models) > 0
            health.details["model_count"] = len(models)
            return health
        except ProviderError as exc:
            health.healthy = False
            health.backend_ready = False
            health.models_available = False
            health.error = str(exc)
            return health

    async def list_models(self) -> list[ModelInfo]:
        try:
            resp = await self._get_client().get("/v1/models", timeout=15.0)
        except httpx.TimeoutException as exc:
            raise ProviderError("Model discovery timed out", error_code="timeout") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Model discovery failed: {exc}", error_code="network_error") from exc

        if resp.status_code in (401, 403):
            raise ProviderError(
                f"Authentication failed listing models (HTTP {resp.status_code})",
                status_code=resp.status_code,
                retryable=False,
                error_code="auth_error",
            )
        if resp.status_code >= 400:
            raise ProviderError(
                f"Model discovery failed (HTTP {resp.status_code})",
                status_code=resp.status_code,
                retryable=resp.status_code >= 500 or resp.status_code == 429,
            )

        body = resp.json()
        raw_items = body.get("data", []) if isinstance(body, dict) else []
        models: list[ModelInfo] = []
        for item in raw_items:
            if isinstance(item, dict) and item.get("id"):
                models.append(
                    ModelInfo(
                        id=str(item["id"]),
                        owned_by=str(item.get("owned_by", self.provider_type)),
                        capabilities=item.get("capabilities", {}) if isinstance(item.get("capabilities"), dict) else {},
                        raw=item,
                    )
                )
        return models

    async def get_capabilities(self) -> CapabilityReport:
        warnings: list[str] = []
        models: list[str] = []
        try:
            discovered = await self.list_models()
            models = [m.id for m in discovered]
        except ProviderError as exc:
            warnings.append(f"Model discovery warning: {exc}")
        return CapabilityReport(
            provider_type=self.provider_type,
            streaming=True,
            tool_calling=False,
            vision=False,
            embeddings=False,
            cancellation=False,
            discovered_models=models,
            warnings=warnings,
            raw={"endpoint": self.config.base_url},
        )

    async def create_completion(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        req_payload = dict(payload)
        req_payload["stream"] = False
        timeout = timeout_seconds or self.config.timeout_seconds
        try:
            resp = await asyncio.wait_for(
                self._get_client().post(
                    "/v1/chat/completions",
                    json=req_payload,
                    timeout=timeout,
                ),
                timeout=timeout,
            )
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ProviderError("Completion request timed out", error_code="timeout") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Completion network error: {exc}", error_code="network_error") from exc

        self._raise_for_status(resp)
        data = resp.json()
        if not isinstance(data, dict):
            raise ProviderError("Invalid completion response format", retryable=False)
        return data

    async def stream_completion(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> AsyncIterator[str]:
        req_payload = dict(payload)
        req_payload["stream"] = True
        timeout = timeout_seconds or self.config.timeout_seconds
        try:
            async with self._get_client().stream(
                "POST",
                "/v1/chat/completions",
                json=req_payload,
                timeout=timeout,
            ) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    self._raise_for_status(resp)
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    yield line
        except httpx.TimeoutException as exc:
            raise ProviderError("Streaming completion timed out", error_code="timeout") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Streaming error: {exc}", error_code="network_error") from exc

    async def generate_image(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        timeout = timeout_seconds or self.config.timeout_seconds
        try:
            resp = await asyncio.wait_for(
                self._get_client().post(
                    "/v1/images/generations",
                    json=payload,
                    timeout=timeout,
                ),
                timeout=timeout,
            )
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ProviderError("Image generation timed out", error_code="timeout") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Image generation error: {exc}", error_code="network_error") from exc

        self._raise_for_status(resp)
        data = resp.json()
        if not isinstance(data, dict):
            raise ProviderError("Invalid image generation response format", retryable=False)
        return data

    def _raise_for_status(self, resp: httpx.Response) -> None:
        if resp.status_code < 400:
            return
        detail = ""
        try:
            body = resp.json()
            if isinstance(body, dict):
                err = body.get("error")
                if isinstance(err, dict):
                    detail = str(err.get("message", ""))
                elif err:
                    detail = str(err)
        except Exception:
            detail = resp.text[:200]
        if resp.status_code in (401, 403):
            raise ProviderError(
                f"Provider auth failed (HTTP {resp.status_code}): {detail}",
                status_code=resp.status_code,
                retryable=False,
                error_code="auth_error",
            )
        if resp.status_code == 404:
            raise ProviderError(
                f"Model or endpoint not found (HTTP 404): {detail}",
                status_code=404,
                retryable=False,
                error_code="model_not_found",
            )
        if resp.status_code == 429:
            raise ProviderError(
                f"Provider capacity exhausted (HTTP 429): {detail}",
                status_code=429,
                retryable=True,
                error_code="capacity_exhausted",
            )
        raise ProviderError(
            f"Provider HTTP {resp.status_code}: {detail}",
            status_code=resp.status_code,
            retryable=resp.status_code >= 500,
            error_code="provider_http_error",
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
