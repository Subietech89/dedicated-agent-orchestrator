"""LocalAI provider adapter."""

from __future__ import annotations

import time

import httpx

from app.adapters.base import CapabilityReport, HealthCheckResult
from app.adapters.openaicompatible import OpenAICompatibleAdapter


class LocalAIAdapter(OpenAICompatibleAdapter):
    """Connects to LocalAI using /readyz for health checks and OpenAI-compatible /v1 routes."""

    provider_type = "localai"
    is_cloud = False
    default_health_path = "/readyz"

    async def health_check(self) -> HealthCheckResult:
        started = time.perf_counter()
        target = self._health_target()
        try:
            resp = await self._get_client().get(target, timeout=10.0)
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            if resp.status_code == 404 and not self.config.health_url:
                # Fallback to /v1/models on older LocalAI versions without /readyz
                resp = await self._get_client().get("/v1/models", timeout=10.0)
                latency_ms = round((time.perf_counter() - started) * 1000, 2)
            if resp.status_code in (401, 403):
                return HealthCheckResult(
                    healthy=False,
                    network_reachable=True,
                    backend_ready=False,
                    latency_ms=latency_ms,
                    error=f"Authentication failed (HTTP {resp.status_code})",
                )
            if resp.status_code >= 400:
                return HealthCheckResult(
                    healthy=False,
                    network_reachable=True,
                    backend_ready=False,
                    latency_ms=latency_ms,
                    error=f"LocalAI readiness check returned HTTP {resp.status_code}",
                )
            return HealthCheckResult(
                healthy=True,
                network_reachable=True,
                backend_ready=True,
                latency_ms=latency_ms,
                details={"status_code": resp.status_code, "endpoint": target},
            )
        except httpx.TimeoutException:
            return HealthCheckResult(
                healthy=False,
                network_reachable=False,
                backend_ready=False,
                error="LocalAI health check timed out",
            )
        except httpx.HTTPError as exc:
            return HealthCheckResult(
                healthy=False,
                network_reachable=False,
                backend_ready=False,
                error=f"LocalAI unreachable: {exc}",
            )

    async def get_capabilities(self) -> CapabilityReport:
        report = await super().get_capabilities()
        report.provider_type = self.provider_type
        report.embeddings = True
        report.image_generation = True
        return report
