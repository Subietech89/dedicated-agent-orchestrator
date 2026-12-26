"""CallbackProvider interface (Section 8.4) with persisted HttpCallbackProvider and NoOp stub."""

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
    """Contract for authenticated background-job and pipeline result delivery."""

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
        target_type: str = "generic",
        target_id: str = "",
        event_type: str = "completed",
    ) -> dict[str, Any]:
        """Deliver result payload to an allowlisted callback destination."""

    @abstractmethod
    async def retry_delivery(self, delivery_id: str) -> dict[str, Any]:
        """Retry a previously failed callback delivery."""

    @abstractmethod
    async def verify_delivery(self, delivery_id: str) -> dict[str, Any]:
        """Check delivery status."""

    @abstractmethod
    async def list_deliveries(
        self,
        *,
        target_type: str | None = None,
        target_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List callback delivery records."""

    @abstractmethod
    async def record_delivery_status(
        self,
        delivery_id: str,
        status: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Persist delivery outcome metadata."""


class HttpCallbackProvider(CallbackProvider):
    """Async HTTP callback delivery with allowlist enforcement, HMAC signing, retries, and optional SQLite persistence."""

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
        db: Any = None,
        audit: Any = None,
        events: Any = None,
    ) -> None:
        self.allowlist = allowlist or []
        self.allow_private = allow_private
        self.callback_secret = callback_secret
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(0, max_retries)
        self.backoff_seconds = backoff_seconds
        self._transport = transport
        self.db = db
        self.audit = audit
        self.events = events
        self._records: dict[str, dict[str, Any]] = {}

    def validate_destination(self, destination_url: str) -> str:
        return validate_callback_url(
            destination_url,
            self.allowlist,
            allow_private=self.allow_private,
        )

    def _build_headers(
        self,
        body_bytes: bytes,
        idempotency_key: str | None,
        event_type: str = "completed",
    ) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "X-Orchestrator-Event": event_type,
        }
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

    @staticmethod
    def _public_record(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "delivery_id": record.get("delivery_id") or record.get("id"),
            "target_type": record.get("target_type", "generic"),
            "target_id": record.get("target_id", ""),
            "event_type": record.get("event_type", "completed"),
            "destination_url": record.get("destination_url", ""),
            "idempotency_key": record.get("idempotency_key"),
            "attempts": int(record.get("attempts", 0)),
            "status": record.get("status", "pending"),
            "status_code": record.get("status_code"),
            "error": record.get("error"),
            "created_at": record.get("created_at"),
            "updated_at": record.get("updated_at"),
        }

    async def _persist_record(self, record: dict[str, Any]) -> None:
        delivery_id = str(record["delivery_id"])
        self._records[delivery_id] = record
        if self.db is None:
            return
        payload_json = record.get("payload_json")
        if payload_json is None:
            payload_json = json.dumps(record.get("payload", {}), default=str)
        await self.db.save(
            "callback_deliveries",
            {
                "id": delivery_id,
                "target_type": str(record.get("target_type", "generic")),
                "target_id": str(record.get("target_id", "")),
                "event_type": str(record.get("event_type", "completed")),
                "destination_url": str(record["destination_url"]),
                "idempotency_key": record.get("idempotency_key"),
                "payload_json": payload_json,
                "status": str(record.get("status", "pending")),
                "attempts": int(record.get("attempts", 0)),
                "status_code": record.get("status_code"),
                "error": record.get("error"),
                "created_at": str(record.get("created_at") or utc_now_iso()),
                "updated_at": str(record.get("updated_at") or utc_now_iso()),
            },
        )

    async def _load_record(self, delivery_id: str) -> dict[str, Any] | None:
        if self.db is not None:
            row = await self.db.get("callback_deliveries", delivery_id)
            if row is not None:
                return {
                    "delivery_id": str(row["id"]),
                    "target_type": str(row["target_type"]),
                    "target_id": str(row["target_id"]),
                    "event_type": str(row["event_type"]),
                    "destination_url": str(row["destination_url"]),
                    "idempotency_key": row.get("idempotency_key"),
                    "payload": json.loads(row.get("payload_json") or "{}"),
                    "payload_json": row.get("payload_json") or "{}",
                    "status": str(row["status"]),
                    "attempts": int(row.get("attempts", 0)),
                    "status_code": row.get("status_code"),
                    "error": row.get("error"),
                    "created_at": str(row["created_at"]),
                    "updated_at": str(row["updated_at"]),
                }
        return self._records.get(delivery_id)

    async def send_result(
        self,
        destination_url: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        target_type: str = "generic",
        target_id: str = "",
        event_type: str = "completed",
    ) -> dict[str, Any]:
        validated_url = self.validate_destination(destination_url)
        delivery_id = f"cb_{uuid.uuid4().hex[:12]}"
        payload_json = json.dumps(payload, default=str)
        body_bytes = payload_json.encode("utf-8")
        headers = self._build_headers(body_bytes, idempotency_key, event_type=event_type)
        now = utc_now_iso()

        record: dict[str, Any] = {
            "delivery_id": delivery_id,
            "target_type": target_type,
            "target_id": target_id,
            "event_type": event_type,
            "destination_url": validated_url,
            "payload": payload,
            "payload_json": payload_json,
            "idempotency_key": idempotency_key,
            "attempts": 0,
            "status": "pending",
            "status_code": None,
            "error": None,
            "created_at": now,
            "updated_at": now,
        }
        await self._persist_record(record)
        return await self._deliver(record, body_bytes, headers)

    async def _deliver(
        self,
        record: dict[str, Any],
        body_bytes: bytes,
        headers: dict[str, str],
    ) -> dict[str, Any]:
        last_error: str | None = None
        delivered = False
        async with httpx.AsyncClient(
            timeout=self.timeout_seconds,
            transport=self._transport,
        ) as client:
            for attempt in range(self.max_retries + 1):
                record["attempts"] = int(record.get("attempts", 0)) + 1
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
                        delivered = True
                        break
                    last_error = f"Callback HTTP {resp.status_code}"
                    if 400 <= resp.status_code < 500 and resp.status_code != 429:
                        break
                except httpx.HTTPError as exc:
                    last_error = f"Callback network error: {exc}"
                    record["updated_at"] = utc_now_iso()
                if attempt < self.max_retries and self.backoff_seconds > 0:
                    await asyncio.sleep(self.backoff_seconds * (2**attempt))

        if not delivered:
            record["status"] = "failed"
            record["error"] = last_error
            record["updated_at"] = utc_now_iso()

        await self._persist_record(record)
        public = self._public_record(record)
        event_name = "callback.delivered" if delivered else "callback.failed"
        if self.audit is not None:
            await self.audit.record(
                action=event_name,
                actor="system",
                target_type="callback",
                target_id=str(record["delivery_id"]),
                status="success" if delivered else "failure",
                details={
                    "target_type": public["target_type"],
                    "target_id": public["target_id"],
                    "status_code": public["status_code"],
                    "attempts": public["attempts"],
                },
            )
        if self.events is not None:
            await self.events.publish(event_name, public)
        return public

    async def retry_delivery(self, delivery_id: str) -> dict[str, Any]:
        record = await self._load_record(delivery_id)
        if record is None:
            return {"delivery_id": delivery_id, "status": "unknown"}
        payload_json = str(record.get("payload_json") or json.dumps(record.get("payload", {}), default=str))
        body_bytes = payload_json.encode("utf-8")
        headers = self._build_headers(
            body_bytes,
            record.get("idempotency_key"),
            event_type=str(record.get("event_type", "completed")),
        )
        return await self._deliver(record, body_bytes, headers)

    async def verify_delivery(self, delivery_id: str) -> dict[str, Any]:
        record = await self._load_record(delivery_id)
        if record is None:
            return {"delivery_id": delivery_id, "status": "unknown"}
        return self._public_record(record)

    async def list_deliveries(
        self,
        *,
        target_type: str | None = None,
        target_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if self.db is not None:
            filters: dict[str, Any] = {}
            if target_type:
                filters["target_type"] = target_type
            if target_id:
                filters["target_id"] = target_id
            if status:
                filters["status"] = status
            rows = await self.db.list(
                "callback_deliveries",
                filters=filters or None,
                order_by="created_at DESC",
                limit=limit,
            )
            return [self._public_record(r) for r in rows]

        items = list(self._records.values())
        if target_type:
            items = [i for i in items if i.get("target_type") == target_type]
        if target_id:
            items = [i for i in items if i.get("target_id") == target_id]
        if status:
            items = [i for i in items if i.get("status") == status]
        items.sort(key=lambda i: str(i.get("created_at") or ""), reverse=True)
        return [self._public_record(i) for i in items[:limit]]

    async def record_delivery_status(
        self,
        delivery_id: str,
        status: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        existing = await self._load_record(delivery_id)
        if existing is None:
            existing = {
                "delivery_id": delivery_id,
                "target_type": "generic",
                "target_id": "",
                "event_type": "completed",
                "destination_url": "",
                "payload": {},
                "payload_json": "{}",
                "created_at": utc_now_iso(),
            }
        existing["status"] = status
        if details and details.get("error"):
            existing["error"] = str(details["error"])
        existing["details"] = details or {}
        existing["updated_at"] = utc_now_iso()
        await self._persist_record(existing)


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
        target_type: str = "generic",
        target_id: str = "",
        event_type: str = "completed",
    ) -> dict[str, Any]:
        self.validate_destination(destination_url)
        return {
            "status": "deferred",
            "reason": "Callback delivery bridge is disabled.",
            "idempotency_key": idempotency_key,
            "target_type": target_type,
            "target_id": target_id,
            "event_type": event_type,
        }

    async def retry_delivery(self, delivery_id: str) -> dict[str, Any]:
        return {"delivery_id": delivery_id, "status": "unsupported"}

    async def verify_delivery(self, delivery_id: str) -> dict[str, Any]:
        return self._records.get(delivery_id, {"delivery_id": delivery_id, "status": "unknown"})

    async def list_deliveries(
        self,
        *,
        target_type: str | None = None,
        target_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        return list(self._records.values())[:limit]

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
