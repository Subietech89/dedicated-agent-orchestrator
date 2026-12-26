"""Structured JSON logging with centralized secret redaction and correlation IDs."""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from app.safety.redaction import get_redactor

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)
job_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("job_id", default=None)
pipeline_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "pipeline_id", default=None
)


class RedactingJsonFormatter(logging.Formatter):
    """Formats logs as single-line JSON while scrubbing secrets."""

    def format(self, record: logging.LogRecord) -> str:
        redactor = get_redactor()
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redactor.redact_text(record.getMessage()),
        }
        req_id = request_id_var.get()
        job_id = job_id_var.get()
        pipe_id = pipeline_id_var.get()
        if req_id:
            payload["request_id"] = req_id
        if job_id:
            payload["job_id"] = job_id
        if pipe_id:
            payload["pipeline_id"] = pipe_id
        if hasattr(record, "extra_fields") and isinstance(record.extra_fields, dict):
            payload["data"] = redactor.redact_value(record.extra_fields)
        if record.exc_info:
            payload["exception"] = redactor.redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=True, default=str)


class RedactingTextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        redactor = get_redactor()
        base = super().format(record)
        return redactor.redact_text(base)


def configure_logging(level: str = "INFO", fmt: str = "json") -> None:
    """Configure root application logging."""
    root = logging.getLogger()
    root.setLevel(level.upper())
    handler = logging.StreamHandler(sys.stdout)
    if fmt.lower() == "json":
        handler.setFormatter(RedactingJsonFormatter())
    else:
        handler.setFormatter(
            RedactingTextFormatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        )
    root.handlers = [handler]
    # Reduce chatty library logs
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("aiosqlite").setLevel(logging.WARNING)
