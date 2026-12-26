"""CallbackProvider interface (Section 8.4) with real HttpCallbackProvider and NoOp stub."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import uuid
from abc import ABC, abstractmethod
from typing import Any

import httpx

from app.safety.ssrf import validate_callback_url
from app.schemas import utc_now_iso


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


class HttpCallbackProvider(CallbackProvider):
    """Real async HTTP callback delivery with allowlist enforcement, HMAC signing, and retries."""

    def __init__(
        self,
        *,
        allowlist: list[str] | None = None,
        allow_private: bool = False,
        callback_secret: str = "",
        timeout_seconds: float = 10.0,
        max_retries: int = 2,
        backoff_seconds: float = 0.25,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.allowlist = allowlist or []
        self.allow_private = allow_private
        self.callback_secret = callback_secret
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(0, max_retries)
        self.backoff_seconds = backoff_seconds
        self._transport = transport
        self._records: dict[str, dict[str, Any]] = {}

    def validate_destination(self, destination_url: str) -> str:
        return validate_callback_url(
            destination_url,
            self.allowlist,
            allow_private=self.allow_private,
        )

    def _build_headers(self, body_bytes: bytes, idempotency_key: str | None) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        if self.callback_secret:
            sig = hmac.new(
                self.callback_secret.encode("utf-8"),
                body_bytes,
                hashlib.sha256,
            ).hexdigest()
            headers["X-Orchestrator-Signature"] = f"sha256={sig}"
        return headers

    async def send_result(
        self,
        destination_url: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        validated_url = self.validate_destination(destination_url)
        delivery_id = f"cb_{uuid.uuid4().hex[:12]}"
        body_bytes = json.dumps(payload, default=str).encode("utf-8")
        headers = self._build_headers(body_bytes, idempotency_key)

        record: dict[str, Any] = {
            "delivery_id": delivery_id,
            "destination_url": validated_url,
            "payload": payload,
            "idempotency_key": idempotency_key,
            "attempts": 0,
            "status": "pending",
            "status_code": None,
            "error": None,
            "created_at": utc_now_iso(),
            "updated_at": utc_now_iso(),
        }
        self._records[delivery_id] = record
        return await self._deliver(delivery_id, body_bytes, headers)

    async def _deliver(
        self,
        delivery_id: str,
        body_bytes: bytes,
        headers: dict[str, str],
    ) -> dict[str, Any]:
        record = self._records[delivery_id]
        last_error: str | None = None
        async with httpx.AsyncClient(
            timeout=self.timeout_seconds,
            transport=self._transport,
        ) as client:
            for attempt in range(self.max_retries + 1):
                record["attempts"] += 1
                try:
                    resp = await client.post(
                        record["destination_url"],
                        content=body_bytes,
                        headers=headers,
                    )
                    record["status_code"] = resp.status_code
                    record["updated_at"] = utc_now_iso()
                    if 200 <= resp.status_code < 300:
                        record["status"] = "delivered"
                        record["error"] = None
                        return {k: v for k, v in record.items() if k != "payload"}
                    last_error = f"Callback HTTP {resp.status_code}"
                    if 400 <= resp.status_code < 500 and resp.status_code != 429:
                        break
                except httpx.HTTPError as exc:
                    last_error = f"Callback network error: {exc}"
                if attempt < self.max_retries and self.backoff_seconds > 0:
                    await asyncio.sleep(self.backoff_seconds * (2**attempt))

        record["status"] = "failed"
        record["error"] = last_error
        record["updated_at"] = utc_now_iso()
        return {k: v for k, v in record.items() if k != "payload"}

    async def retry_delivery(self, delivery_id: str) -> dict[str, Any]:
        record = self._records.get(delivery_id)
        if record is None:
            return {"delivery_id": delivery_id, "status": "unknown"}
        body_bytes = json.dumps(record["payload"], default=str).encode("utf-8")
        headers = self._build_headers(body_bytes, record.get("idempotency_key"))
        return await self._deliver(delivery_id, body_bytes, headers)

    async def verify_delivery(self, delivery_id: str) -> dict[str, Any]:
        record = self._records.get(delivery_id)
        if record is None:
            return {"delivery_id": delivery_id, "status": "unknown"}
        return {k: v for k, v in record.items() if k != "payload"}

    async def record_delivery_status(
        self,
        delivery_id: str,
        status: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        existing = self._records.setdefault(delivery_id, {"delivery_id": delivery_id, "payload": {}})
        existing["status"] = status
        existing["details"] = details or {}
        existing["updated_at"] = utc_now_iso()


class NoOpCallbackProvider(CallbackProvider):
    """Lightweight stub enforcing SSRF allowlist validation when HTTP callbacks are disabled."""

    def __init__(self, allowlist: list[str] | None = None, *, allow_private: bool = False) -> None:
        self.allowlist = allowlist or []
        self.allow_private = allow_private
        self._records: dict[str, dict[str, Any]] = {}

    def validate_destination(self, destination_url: str) -> str:
        return validate_callback_url(destination_url, self.allowlist, allow_private=self.allow_private)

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
            "reason": "Callback delivery bridge is disabled.",
            "idempotency_key": idempotency_key,
        }

    async def retry_delivery(self, delivery_id: str) -> dict[str, Any]:
        return {"delivery_id": delivery_id, "status": "unsupported"}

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
