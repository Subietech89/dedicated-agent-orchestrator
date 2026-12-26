"""Abstract CallbackProvider interface (Section 8.4) for future integrations like jarvis."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.safety.ssrf import validate_callback_url


class CallbackProvider(ABC):
    """Contract for authenticated background-job result delivery."""

    @abstractmethod
    def validate_destination(self, destination_url: str) -> str:
        """Validate destination URL against SSRF and allowlist rules."""

    @abstractmethod
    async def send_result(
        self,
        destination_url: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Deliver job result payload to an allowlisted callback destination."""

    @abstractmethod
    async def retry_delivery(self, delivery_id: str) -> dict[str, Any]:
        """Retry a previously failed callback delivery."""

    @abstractmethod
    async def verify_delivery(self, delivery_id: str) -> dict[str, Any]:
        """Check delivery status."""

    @abstractmethod
    async def record_delivery_status(
        self,
        delivery_id: str,
        status: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Persist delivery outcome metadata."""


class NoOpCallbackProvider(CallbackProvider):
    """Default Phase 1-5 stub enforcing SSRF allowlist validation."""

    def __init__(self, allowlist: list[str] | None = None) -> None:
        self.allowlist = allowlist or []
        self._records: dict[str, dict[str, Any]] = {}

    def validate_destination(self, destination_url: str) -> str:
        return validate_callback_url(destination_url, self.allowlist)

    async def send_result(
        self,
        destination_url: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        self.validate_destination(destination_url)
        return {
            "status": "deferred",
            "reason": "Callback delivery bridge is scheduled for Phase 7 (jarvis integration).",
            "idempotency_key": idempotency_key,
        }

    async def retry_delivery(self, delivery_id: str) -> dict[str, Any]:
        return {"delivery_id": delivery_id, "status": "unsupported_in_mvp"}

    async def verify_delivery(self, delivery_id: str) -> dict[str, Any]:
        return self._records.get(delivery_id, {"delivery_id": delivery_id, "status": "unknown"})

    async def record_delivery_status(
        self,
        delivery_id: str,
        status: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._records[delivery_id] = {
            "delivery_id": delivery_id,
            "status": status,
            "details": details or {},
        }
