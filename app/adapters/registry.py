"""Provider adapter registry keeping the core decoupled from concrete backends."""

from __future__ import annotations

import httpx

from app.adapters.base import ProviderConfig, ResourceProvider
from app.adapters.cloud import AnthropicAdapter, GeminiAdapter, OpenAIAdapter
from app.adapters.comfyui import ComfyUIAdapter
from app.adapters.lmstudio import LMStudioAdapter
from app.adapters.localai import LocalAIAdapter
from app.adapters.ollama import OllamaAdapter
from app.adapters.openaicompatible import OpenAICompatibleAdapter

_BUILTIN_ADAPTERS: dict[str, type[ResourceProvider]] = {
    "localai": LocalAIAdapter,
    "ollama": OllamaAdapter,
    "lmstudio": LMStudioAdapter,
    "openai_compatible": OpenAICompatibleAdapter,
    "comfyui": ComfyUIAdapter,
    "openai": OpenAIAdapter,
    "anthropic": AnthropicAdapter,
    "gemini": GeminiAdapter,
}


class AdapterRegistry:
    """Registry for creating provider adapters dynamically by provider_type."""

    def __init__(self) -> None:
        self._adapters: dict[str, type[ResourceProvider]] = dict(_BUILTIN_ADAPTERS)

    def register(self, provider_type: str, adapter_cls: type[ResourceProvider]) -> None:
        self._adapters[provider_type.strip().lower()] = adapter_cls

    def supported_types(self) -> list[dict[str, object]]:
        items: list[dict[str, object]] = []
        for ptype, cls in sorted(self._adapters.items()):
            items.append(
                {
                    "provider_type": ptype,
                    "is_cloud": bool(getattr(cls, "is_cloud", False)),
                    "default_health_path": getattr(cls, "default_health_path", "/v1/models"),
                }
            )
        return items

    def is_cloud_provider(self, provider_type: str) -> bool:
        cls = self._adapters.get(provider_type.strip().lower())
        return bool(cls and getattr(cls, "is_cloud", False))

    def create(
        self,
        config: ProviderConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> ResourceProvider:
        key = config.provider_type.strip().lower()
        cls = self._adapters.get(key)
        if cls is None:
            raise ValueError(f"Unsupported provider type: {config.provider_type!r}")
        if issubclass(cls, (OpenAICompatibleAdapter, ComfyUIAdapter)):
            return cls(config, transport=transport)  # type: ignore[call-arg]
        return cls(config)
