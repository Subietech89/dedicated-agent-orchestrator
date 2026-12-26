"""Local SQLite-backed IdentityProvider with scrypt hashing, sessions, API keys, MCP creds, and rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import uuid
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from typing import Any

from app.auth.base import IdentityProvider, IssuedCredential
from app.auth.scopes import ALL_SCOPES, parse_scopes
from app.database.sqlite import SQLitePersistenceBackend
from app.safety.redaction import get_redactor
from app.schemas import PermissionScope, Principal, utc_now_iso


class AuthRateLimitedError(RuntimeError):
    """Raised when too many failed authentication attempts occur."""


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt_bytes = salt or secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt_bytes, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt_bytes.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, salt_hex, hash_hex = stored_hash.split("$", 2)
        if algo != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class SlidingWindowRateLimiter:
    """Simple in-memory rate limiter for failed authentication attempts."""

    def __init__(self, max_failures: int = 5, window_seconds: int = 300) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, key: str, now: float) -> deque[float]:
        bucket = self._failures[key]
        cutoff = now - self.window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        return bucket

    def is_limited(self, key: str) -> bool:
        bucket = self._prune(key, time.monotonic())
        return len(bucket) >= self.max_failures

    def record_failure(self, key: str) -> None:
        bucket = self._prune(key, time.monotonic())
        bucket.append(time.monotonic())

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)


class LocalIdentityProvider(IdentityProvider):
    """Phase 1 local identity provider designed to coexist with Pocket ID later."""

    def __init__(
        self,
        db: SQLitePersistenceBackend,
        *,
        session_ttl_seconds: int = 86400,
        max_failures: int = 5,
        window_seconds: int = 300,
    ) -> None:
        self.db = db
        self.session_ttl_seconds = session_ttl_seconds
        self.rate_limiter = SlidingWindowRateLimiter(
            max_failures=max_failures,
            window_seconds=window_seconds,
        )

    async def ensure_bootstrap_admin(self, username: str, password: str) -> None:
        """Create initial admin user if no users exist yet."""
        existing = await self.db.list("users", limit=1)
        if existing:
            return
        now = utc_now_iso()
        get_redactor().register(password)
        await self.db.save(
            "users",
            {
                "id": f"usr_{uuid.uuid4().hex[:12]}",
                "username": username,
                "display_name": "Administrator",
                "password_hash": hash_password(password),
                "scopes_json": json.dumps([s.value for s in ALL_SCOPES]),
                "identity_provider": "local",
                "external_subject": None,
                "enabled": 1,
                "created_at": now,
                "updated_at": now,
            },
        )

    async def authenticate_user(
        self,
        username: str,
        password: str,
        *,
        client_key: str = "global",
    ) -> tuple[Principal, str] | None:
        limiter_key = f"{client_key}:{username.lower()}"
        if self.rate_limiter.is_limited(limiter_key):
            raise AuthRateLimitedError("Too many failed authentication attempts; try again later")

        user = await self.db.fetch_one(
            "SELECT * FROM users WHERE username = ? AND enabled = 1",
            (username,),
        )
        if user is None or not verify_password(password, str(user["password_hash"])):
            self.rate_limiter.record_failure(limiter_key)
            return None

        self.rate_limiter.reset(limiter_key)
        scopes = parse_scopes(json.loads(user["scopes_json"]))
        raw_token = secrets.token_urlsafe(32)
        get_redactor().register(raw_token)
        now_dt = datetime.now(UTC)
        expires_at = (now_dt + timedelta(seconds=self.session_ttl_seconds)).isoformat()
        now_iso = now_dt.isoformat()
        session_id = f"ses_{uuid.uuid4().hex[:12]}"
        await self.db.save(
            "sessions",
            {
                "id": session_id,
                "user_id": user["id"],
                "token_hash": _hash_token(raw_token),
                "expires_at": expires_at,
                "created_at": now_iso,
                "last_seen_at": now_iso,
                "revoked": 0,
            },
        )
        principal = Principal(
            id=str(user["id"]),
            name=str(user["username"]),
            actor_type="user",
            scopes=scopes,
            credential_id=session_id,
        )
        return principal, raw_token

    async def create_or_update_federated_session(
        self,
        *,
        provider: str,
        external_subject: str,
        username_hint: str,
        display_name: str,
        scopes: list[PermissionScope],
    ) -> tuple[Principal, str]:
        """Upsert a federated SSO user and issue a standard orchestrator session cookie token."""
        user = await self.db.fetch_one(
            "SELECT * FROM users WHERE identity_provider = ? AND external_subject = ?",
            (provider, external_subject),
        )
        now_dt = datetime.now(UTC)
        now_iso = now_dt.isoformat()
        scopes_json = json.dumps([s.value for s in scopes])

        if user is not None:
            if int(user["enabled"]) != 1:
                raise PermissionError("Federated user account is disabled")
            user_id = str(user["id"])
            username = str(user["username"])
            await self.db.execute(
                """
                UPDATE users
                SET display_name = ?, scopes_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (display_name or username, scopes_json, now_iso, user_id),
            )
        else:
            raw_hint = "".join(
                ch if (ch.isalnum() or ch in ("_", "-", ".", "@")) else "_"
                for ch in (username_hint or "sso-user").strip().lower()
            ).strip("_.-") or "sso-user"
            username = raw_hint[:64]
            conflict = await self.db.fetch_one("SELECT id FROM users WHERE username = ?", (username,))
            if conflict is not None:
                username = f"{username[:55]}-{secrets.token_hex(3)}"
            user_id = f"usr_{uuid.uuid4().hex[:12]}"
            await self.db.save(
                "users",
                {
                    "id": user_id,
                    "username": username,
                    "display_name": display_name or username,
                    "password_hash": hash_password(secrets.token_urlsafe(48)),
                    "scopes_json": scopes_json,
                    "identity_provider": provider,
                    "external_subject": external_subject,
                    "enabled": 1,
                    "created_at": now_iso,
                    "updated_at": now_iso,
                },
            )

        raw_token = secrets.token_urlsafe(32)
        get_redactor().register(raw_token)
        expires_at = (now_dt + timedelta(seconds=self.session_ttl_seconds)).isoformat()
        session_id = f"ses_{uuid.uuid4().hex[:12]}"
        await self.db.save(
            "sessions",
            {
                "id": session_id,
                "user_id": user_id,
                "token_hash": _hash_token(raw_token),
                "expires_at": expires_at,
                "created_at": now_iso,
                "last_seen_at": now_iso,
                "revoked": 0,
            },
        )
        principal = Principal(
            id=user_id,
            name=username,
            actor_type="user",
            scopes=scopes,
            credential_id=session_id,
        )
        return principal, raw_token

    async def validate_session(self, token: str) -> Principal | None:
        if not token:
            return None
        row = await self.db.fetch_one(
            """
            SELECT s.id AS session_id, s.expires_at, s.revoked, u.id AS user_id,
                   u.username, u.scopes_json, u.enabled
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (_hash_token(token),),
        )
        if row is None or int(row["revoked"]) != 0 or int(row["enabled"]) != 1:
            return None
        if datetime.fromisoformat(str(row["expires_at"])) <= datetime.now(UTC):
            return None
        await self.db.execute(
            "UPDATE sessions SET last_seen_at = ? WHERE id = ?",
            (utc_now_iso(), row["session_id"]),
        )
        return Principal(
            id=str(row["user_id"]),
            name=str(row["username"]),
            actor_type="user",
            scopes=parse_scopes(json.loads(row["scopes_json"])),
            credential_id=str(row["session_id"]),
        )

    async def logout_session(self, token: str) -> bool:
        if not token:
            return False
        row = await self.db.fetch_one(
            "SELECT id FROM sessions WHERE token_hash = ?",
            (_hash_token(token),),
        )
        if row is None:
            return False
        await self.db.execute("UPDATE sessions SET revoked = 1 WHERE id = ?", (row["id"],))
        return True

    async def create_api_key(
        self,
        name: str,
        scopes: list[PermissionScope],
        *,
        owner_user_id: str | None = None,
    ) -> IssuedCredential:
        return await self._create_machine_credential(
            table="api_keys",
            prefix="orch_",
            cred_type="api_key",
            name=name,
            scopes=scopes,
            owner_user_id=owner_user_id,
        )

    async def create_mcp_credential(
        self,
        name: str,
        scopes: list[PermissionScope],
        *,
        owner_user_id: str | None = None,
    ) -> IssuedCredential:
        return await self._create_machine_credential(
            table="mcp_credentials",
            prefix="mcp_",
            cred_type="mcp",
            name=name,
            scopes=scopes,
            owner_user_id=owner_user_id,
        )

    async def _create_machine_credential(
        self,
        *,
        table: str,
        prefix: str,
        cred_type: str,
        name: str,
        scopes: list[PermissionScope],
        owner_user_id: str | None,
    ) -> IssuedCredential:
        cred_id = f"{prefix}{uuid.uuid4().hex[:10]}"
        plaintext = f"{prefix}{secrets.token_urlsafe(24)}"
        get_redactor().register(plaintext)
        key_prefix = plaintext[: len(prefix) + 6]
        now = utc_now_iso()
        await self.db.save(
            table,
            {
                "id": cred_id,
                "name": name,
                "key_prefix": key_prefix,
                "key_hash": _hash_token(plaintext),
                "scopes_json": json.dumps([s.value for s in scopes]),
                "owner_user_id": owner_user_id,
                "revoked": 0,
                "last_used_at": None,
                "created_at": now,
                "updated_at": now,
            },
        )
        return IssuedCredential(
            id=cred_id,
            name=name,
            credential_type=cred_type,
            key_prefix=key_prefix,
            plaintext_secret=plaintext,
            scopes=list(scopes),
            created_at=now,
        )

    async def validate_api_key(self, api_key: str) -> Principal | None:
        return await self._validate_machine_credential("api_keys", "api_key", api_key)

    async def validate_mcp_credential(self, credential: str) -> Principal | None:
        return await self._validate_machine_credential("mcp_credentials", "mcp", credential)

    async def _validate_machine_credential(
        self,
        table: str,
        actor_type: str,
        raw_secret: str,
    ) -> Principal | None:
        if not raw_secret:
            return None
        row = await self.db.fetch_one(
            f"SELECT * FROM {table} WHERE key_hash = ?",
            (_hash_token(raw_secret),),
        )
        if row is None or int(row["revoked"]) != 0:
            return None
        await self.db.execute(
            f"UPDATE {table} SET last_used_at = ? WHERE id = ?",
            (utc_now_iso(), row["id"]),
        )
        return Principal(
            id=str(row["id"]),
            name=str(row["name"]),
            actor_type=actor_type,
            scopes=parse_scopes(json.loads(row["scopes_json"])),
            credential_id=str(row["id"]),
        )

    async def list_api_keys(self) -> list[dict[str, Any]]:
        rows = await self.db.list("api_keys", order_by="created_at DESC")
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "key_prefix": r["key_prefix"],
                "scopes": json.loads(r["scopes_json"]),
                "revoked": bool(r["revoked"]),
                "last_used_at": r["last_used_at"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    async def list_mcp_credentials(self) -> list[dict[str, Any]]:
        rows = await self.db.list("mcp_credentials", order_by="created_at DESC")
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "key_prefix": r["key_prefix"],
                "scopes": json.loads(r["scopes_json"]),
                "revoked": bool(r["revoked"]),
                "last_used_at": r["last_used_at"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    async def list_users(self) -> list[dict[str, Any]]:
        rows = await self.db.list("users", order_by="created_at ASC")
        return [
            {
                "id": r["id"],
                "username": r["username"],
                "display_name": r["display_name"],
                "scopes": json.loads(r["scopes_json"]),
                "identity_provider": r["identity_provider"],
                "enabled": bool(r["enabled"]),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    async def revoke_credential(
        self,
        credential_id: str,
        *,
        credential_type: str = "api_key",
    ) -> bool:
        table = {
            "api_key": "api_keys",
            "mcp": "mcp_credentials",
            "session": "sessions",
        }.get(credential_type)
        if not table:
            raise ValueError(f"Unsupported credential type: {credential_type!r}")
        existing = await self.db.get(table, credential_id)
        if existing is None:
            return False
        if table == "sessions":
            await self.db.execute("UPDATE sessions SET revoked = 1 WHERE id = ?", (credential_id,))
        else:
            await self.db.execute(
                f"UPDATE {table} SET revoked = 1, updated_at = ? WHERE id = ?",
                (utc_now_iso(), credential_id),
            )
        return True

    async def rotate_credential(
        self,
        credential_id: str,
        *,
        credential_type: str = "api_key",
    ) -> IssuedCredential:
        table = "mcp_credentials" if credential_type == "mcp" else "api_keys"
        prefix = "mcp_" if credential_type == "mcp" else "orch_"
        existing = await self.db.get(table, credential_id)
        if existing is None:
            raise KeyError(f"Credential not found: {credential_id}")
        await self.revoke_credential(credential_id, credential_type=credential_type)
        scopes = parse_scopes(json.loads(existing["scopes_json"]))
        return await self._create_machine_credential(
            table=table,
            prefix=prefix,
            cred_type=credential_type,
            name=str(existing["name"]),
            scopes=scopes,
            owner_user_id=existing.get("owner_user_id"),
        )
