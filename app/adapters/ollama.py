"""Ollama provider adapter."""

from __future__ import annotations

import httpx

from app.adapters.base import CapabilityReport, ModelInfo, ProviderError
from app.adapters.openaicompatible import OpenAICompatibleAdapter


class OllamaAdapter(OpenAICompatibleAdapter):
    """Connects to Ollama (/api/version, /api/tags, and /v1/chat/completions)."""

    provider_type = "ollama"
    is_cloud = False
    default_health_path = "/api/version"

    async def list_models(self) -> list[ModelInfo]:
        try:
            resp = await self._get_client().get("/api/tags", timeout=15.0)
            if resp.status_code == 404:
                return await super().list_models()
            if resp.status_code in (401, 403):
                raise ProviderError(
                    f"Ollama auth failed (HTTP {resp.status_code})",
                    status_code=resp.status_code,
                    retryable=False,
                    error_code="auth_error",
                )
            if resp.status_code >= 400:
                raise ProviderError(
                    f"Ollama model discovery failed (HTTP {resp.status_code})",
                    status_code=resp.status_code,
                    retryable=resp.status_code >= 500,
                )
            data = resp.json()
            raw_models = data.get("models", []) if isinstance(data, dict) else []
            models: list[ModelInfo] = []
            for item in raw_models:
                if isinstance(item, dict) and item.get("name"):
                    details = item.get("details", {}) if isinstance(item.get("details"), dict) else {}
                    models.append(
                        ModelInfo(
                            id=str(item["name"]),
                            owned_by="ollama",
                            capabilities={"family": details.get("family"), "parameter_size": details.get("parameter_size")},
                            raw=item,
                        )
                    )
            return models
        except httpx.TimeoutException as exc:
            raise ProviderError("Ollama model discovery timed out", error_code="timeout") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Ollama network error: {exc}", error_code="network_error") from exc

    async def get_capabilities(self) -> CapabilityReport:
        report = await super().get_capabilities()
        report.provider_type = self.provider_type
        report.streaming = True
        report.tool_calling = True
        return report
