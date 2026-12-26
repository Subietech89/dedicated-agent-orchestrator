"""Centralized secret redaction across logs, audit records, handoffs, and SSE."""

from __future__ import annotations

import re
import threading
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "credential",
    "private_key",
)

_TOKEN_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-~+/=]{6,}", re.IGNORECASE),
    re.compile(r"\b(orch_[A-Za-z0-9_\-]{8,})\b"),
    re.compile(r"\b(mcp_[A-Za-z0-9_\-]{8,})\b"),
    re.compile(r"\b(sk-[A-Za-z0-9_\-]{12,})\b"),
    re.compile(r"\b(AIza[A-Za-z0-9_\-]{16,})\b"),
]


class SecretRedactor:
    """Thread-safe redactor for registered secret values and common token shapes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._secrets: set[str] = set()

    def register(self, value: str | None) -> None:
        if value and len(value) >= 6:
            with self._lock:
                self._secrets.add(value)

    def unregister(self, value: str | None) -> None:
        if value:
            with self._lock:
                self._secrets.discard(value)

    def redact_text(self, text: str) -> str:
        if not text:
            return text
        out = text
        with self._lock:
            secrets_snapshot = sorted(self._secrets, key=len, reverse=True)
        for secret in secrets_snapshot:
            if secret in out:
                out = out.replace(secret, REDACTED)
        out = _TOKEN_PATTERNS[0].sub(r"\1" + REDACTED, out)
        for pattern in _TOKEN_PATTERNS[1:]:
            out = pattern.sub(REDACTED, out)
        return out

    def redact_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            cleaned: dict[str, Any] = {}
            for k, v in value.items():
                key_l = str(k).lower()
                if any(part in key_l for part in _SENSITIVE_KEY_PARTS) and v is not None:
                    # Preserve non-secret reference names/ids/prefixes if explicitly suffixed
                    if key_l.endswith(("_ref", "_id", "_prefix", "_type", "_count")):
                        cleaned[str(k)] = self.redact_value(v)
                    else:
                        cleaned[str(k)] = REDACTED
                else:
                    cleaned[str(k)] = self.redact_value(v)
            return cleaned
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_value(item) for item in value)
        return value


_GLOBAL_REDACTOR = SecretRedactor()


def get_redactor() -> SecretRedactor:
    return _GLOBAL_REDACTOR


def mask_secret(secret: str, visible_prefix: int = 8) -> str:
    """Return a non-sensitive masked preview of a secret or credential."""
    if not secret:
        return ""
    if len(secret) <= visible_prefix:
        return "*" * len(secret)
    return f"{secret[:visible_prefix]}...{secret[-2:]}"
