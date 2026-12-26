"""Abstract ResourceProvider interface and shared adapter data contracts (Section 8.1)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any


class ProviderError(RuntimeError):
    """Base error raised by provider adapters."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = True,
        error_code: str = "provider_error",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable
        self.error_code = error_code


class UnsupportedOperationError(ProviderError):
    """Raised when a provider does not support a requested operation."""

    def __init__(self, operation: str, provider_type: str) -> None:
        super().__init__(
            f"Operation '{operation}' is not supported by provider '{provider_type}'",
            status_code=501,
            retryable=False,
            error_code="unsupported_operation",
        )


@dataclass
class ProviderConfig:
    """Configuration passed into an adapter instance."""

    resource_id: str
    provider_type: str
    base_url: str
    health_url: str | None = None
    api_key: str | None = None
    tls_verify: bool = True
    timeout_seconds: float = 120.0
    extra_headers: dict[str, str] = field(default_factory=dict)


@dataclass
class HealthCheckResult:
    healthy: bool
    network_reachable: bool
    backend_ready: bool
    models_available: bool = False
    latency_ms: float | None = None
    error: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class CapabilityReport:
    provider_type: str
    streaming: bool = False
    tool_calling: bool = False
    vision: bool = False
    embeddings: bool = False
    cancellation: bool = False
    image_generation: bool = False
    video_generation: bool = False
    discovered_models: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider_type": self.provider_type,
            "streaming": self.streaming,
            "tool_calling": self.tool_calling,
            "vision": self.vision,
            "embeddings": self.embeddings,
            "cancellation": self.cancellation,
            "image_generation": self.image_generation,
            "video_generation": self.video_generation,
            "discovered_models": list(self.discovered_models),
            "warnings": list(self.warnings),
            "raw": dict(self.raw),
        }


@dataclass
class ModelInfo:
    id: str
    owned_by: str = "provider"
    capabilities: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "owned_by": self.owned_by,
            "capabilities": dict(self.capabilities),
            "raw": dict(self.raw),
        }


class ResourceProvider(ABC):
    """Stable interface translating provider-specific APIs into uniform operations."""

    provider_type: str = "generic"
    is_cloud: bool = False

    def __init__(self, config: ProviderConfig) -> None:
        self.config = config

    @abstractmethod
    def validate_configuration(self) -> tuple[bool, list[str]]:
        """Validate URL, auth requirements, and adapter settings without network I/O."""

    @abstractmethod
    async def health_check(self) -> HealthCheckResult:
        """Check network reachability and basic provider health."""

    @abstractmethod
    async def readiness_check(self) -> HealthCheckResult:
        """Check whether the backend is ready to serve requests."""

    @abstractmethod
    async def list_models(self) -> list[ModelInfo]:
        """Discover models currently exposed by the provider."""

    @abstractmethod
    async def get_capabilities(self) -> CapabilityReport:
        """Return observed capabilities and warnings."""

    @abstractmethod
    async def create_completion(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Execute a non-streaming OpenAI-compatible chat completion."""

    @abstractmethod
    async def stream_completion(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> AsyncIterator[str]:
        """Yield SSE data lines (OpenAI format) for a streaming completion."""
        yield ""  # pragma: no cover

    async def generate_image(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Optional OpenAI-compatible image generation."""
        raise UnsupportedOperationError("generate_image", self.provider_type)

    async def generate_video(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Optional async video generation."""
        raise UnsupportedOperationError("generate_video", self.provider_type)

    async def cancel_request(self, request_id: str) -> dict[str, Any]:
        """Optional request cancellation; explicit unsupported response by default."""
        return {
            "supported": False,
            "request_id": request_id,
            "provider_type": self.provider_type,
            "message": f"Cancellation is not supported by provider '{self.provider_type}'",
        }

    @abstractmethod
    async def close(self) -> None:
        """Release underlying network clients."""
