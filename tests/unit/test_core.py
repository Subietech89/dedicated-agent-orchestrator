"""Unit tests for state machines, redaction, SSRF, cloud policies, migrations, and backups."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from app.callbacks.base import HttpCallbackProvider
from app.database.migrations.runner import MigrationError, run_migrations
from app.database.sqlite import SQLitePersistenceBackend
from app.safety.crypto import SecretCipher
from app.safety.policies import CloudRoutingPolicy, InfrastructureGuardrail, PolicyViolationError
from app.safety.redaction import REDACTED, SecretRedactor
from app.safety.ssrf import UnsafeURLError, validate_callback_url
from app.schemas import (
    InvalidStateTransitionError,
    JobState,
    NetworkLocation,
    ResourceState,
    validate_job_transition,
    validate_resource_transition,
)


def test_state_machines_enforce_valid_transitions() -> None:
    validate_resource_transition(ResourceState.CONFIGURED, ResourceState.VALIDATING)
    validate_resource_transition(ResourceState.VALIDATING, ResourceState.HEALTHY)
    with pytest.raises(InvalidStateTransitionError):
        validate_resource_transition(ResourceState.CONFIGURED, ResourceState.HEALTHY)

    validate_job_transition(JobState.QUEUED, JobState.RUNNING)
    validate_job_transition(JobState.RUNNING, JobState.SUCCEEDED)
    with pytest.raises(InvalidStateTransitionError):
        validate_job_transition(JobState.SUCCEEDED, JobState.RUNNING)


def test_secret_redactor_scrubs_values_and_tokens() -> None:
    redactor = SecretRedactor()
    redactor.register("super-secret-value-99")
    cleaned = redactor.redact_text(
        "auth Bearer sk-1234567890abcdef and orch_abcdef123456 and super-secret-value-99"
    )
    assert "sk-1234567890abcdef" not in cleaned
    assert "orch_abcdef123456" not in cleaned
    assert "super-secret-value-99" not in cleaned
    assert REDACTED in cleaned

    nested = redactor.redact_value({"api_key": "raw", "auth_ref": "node1-ref", "nested": {"password": "pw"}})
    assert nested["api_key"] == REDACTED
    assert nested["auth_ref"] == "node1-ref"
    assert nested["nested"]["password"] == REDACTED


def test_crypto_roundtrip_and_mismatch() -> None:
    cipher = SecretCipher("key-one-1234567890")
    enc = cipher.encrypt("provider-secret-token")
    assert enc != "provider-secret-token"
    assert cipher.decrypt(enc) == "provider-secret-token"
    with pytest.raises(ValueError):
        SecretCipher("wrong-key-987654321").decrypt(enc)


def test_ssrf_and_callback_allowlist() -> None:
    with pytest.raises(UnsafeURLError):
        validate_callback_url("http://127.0.0.1:8080/hook", ["127.0.0.1"])
    with pytest.raises(UnsafeURLError):
        validate_callback_url("http://169.254.169.254/latest/meta-data", ["169.254.169.254"])
    with pytest.raises(UnsafeURLError):
        validate_callback_url("https://example.com/hook", [])
    with pytest.raises(UnsafeURLError):
        validate_callback_url("https://evil.com/hook", ["jarvis.example.com"])


def test_cloud_policy_and_infrastructure_guardrail() -> None:
    policy = CloudRoutingPolicy(allow_cloud_global=False)
    ok, reason = policy.is_resource_allowed(
        provider_type="openai",
        network_location=NetworkLocation.CLOUD,
        is_cloud_provider=True,
        workspace_allow_cloud=True,
        request_allow_cloud=True,
    )
    assert not ok
    assert reason == "cloud_disabled_globally"

    enabled_policy = CloudRoutingPolicy(allow_cloud_global=True)
    ok2, _ = enabled_policy.is_resource_allowed(
        provider_type="openai",
        network_location=NetworkLocation.CLOUD,
        is_cloud_provider=True,
        workspace_allow_cloud=False,
        request_allow_cloud=None,
    )
    assert not ok2

    with pytest.raises(PolicyViolationError):
        InfrastructureGuardrail.check_mutation("tailscale", approved=False)
    InfrastructureGuardrail.check_mutation("tailscale", approved=True)


@pytest.mark.asyncio
async def test_migration_backup_restore_and_abort_on_backup_failure(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    backup_dir = tmp_path / "backups"
    db = SQLitePersistenceBackend(db_path, default_backup_dir=backup_dir)
    await db.initialize()
    applied = await db.migrate()
    assert "0001" in applied
    assert "0002" in applied
    assert "0003" in applied
    assert await db.current_schema_version() == "0003"

    await db.save(
        "settings",
        {"key": "theme", "value_json": '"cyberpunk"', "updated_at": "2026-12-26T00:00:00+00:00"},
        pk="key",
    )
    meta = await db.backup(str(backup_dir), label="unit")
    assert Path(meta.backup_path).exists()
    assert Path(meta.backup_path).with_suffix(".db.sha256").exists()

    # Mutate, then restore
    await db.delete("settings", "theme", pk="key")
    assert await db.get("settings", "theme", pk="key") is None
    await db.restore(meta.backup_path)
    restored = await db.get("settings", "theme", pk="key")
    assert restored is not None
    assert restored["value_json"] == '"cyberpunk"'

    # Verify export never leaks secret tables
    exported = await db.export_configuration()
    assert "users" not in exported["tables"]
    assert "api_keys" not in exported["tables"]
    assert "provider_credentials" not in exported["tables"]

    # Verify migration aborts if pre-migration backup callback fails
    await db.execute("DELETE FROM schema_migrations WHERE version = '0001'")
    # Insert a dummy applied marker so runner treats DB as existing with applied schema
    await db.execute(
        "INSERT INTO schema_migrations (version, name, applied_at) VALUES ('0000', 'marker', '2026-01-01T00:00:00Z')"
    )

    async def _failing_backup(_label: str) -> None:
        raise OSError("disk full")

    with pytest.raises(MigrationError, match="pre-migration backup failed"):
        await run_migrations(db.conn, db_path=db_path, backup_callback=_failing_backup)

    await db.close()


@pytest.mark.asyncio
async def test_lan_callback_allowlist_and_http_delivery() -> None:
    # Private LAN IP blocked by default, allowed ONLY with allow_private=True + explicit allowlist
    with pytest.raises(UnsafeURLError):
        validate_callback_url("http://10.10.10.20:9000/hook", ["10.10.10.20"], allow_private=False)
    assert (
        validate_callback_url("http://10.10.10.20:9000/hook", ["10.10.10.20"], allow_private=True)
        == "http://10.10.10.20:9000/hook"
    )
    # Link-local metadata always blocked even when allow_private=True
    with pytest.raises(UnsafeURLError):
        validate_callback_url("http://169.254.169.254/latest", ["169.254.169.254"], allow_private=True)

    # Real HTTP delivery with HMAC signature and transient 503 retry
    attempts = 0
    seen_sig = ""
    hook_app = FastAPI()

    @hook_app.post("/hook")
    async def _hook(request: Request, x_orchestrator_signature: str = Header(default="")) -> JSONResponse:
        nonlocal attempts, seen_sig
        attempts += 1
        seen_sig = x_orchestrator_signature
        if attempts == 1:
            return JSONResponse({"ok": False}, status_code=503)
        return JSONResponse({"ok": True}, status_code=200)

    provider = HttpCallbackProvider(
        allowlist=["10.10.10.20"],
        allow_private=True,
        callback_secret="cb-secret-123",
        max_retries=2,
        backoff_seconds=0.0,
        transport=httpx.ASGITransport(app=hook_app),
    )
    result = await provider.send_result(
        "http://10.10.10.20:9000/hook",
        {"job_id": "job_1", "status": "SUCCEEDED"},
        idempotency_key="idem-1",
    )
    assert result["status"] == "delivered"
    assert result["attempts"] == 2
    assert seen_sig.startswith("sha256=")
    verified = await provider.verify_delivery(result["delivery_id"])
    assert verified["status"] == "delivered"
