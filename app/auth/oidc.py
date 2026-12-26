"""Generic OIDC SSO provider (Pocket ID, Authentik, Authelia, Keycloak, etc.) with PKCE + JWKS."""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from app.auth.local import LocalIdentityProvider
from app.auth.scopes import ALL_SCOPES, parse_scopes
from app.config import Settings
from app.database.sqlite import SQLitePersistenceBackend
from app.schemas import PermissionScope, Principal, utc_now_iso


class OIDCAuthError(RuntimeError):
    """Raised when OIDC discovery, state validation, token exchange, or ID token verification fails."""


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _extract_groups(claims: dict[str, Any], claim_name: str) -> set[str]:
    raw = claims.get(claim_name)
    if raw is None:
        return set()
    if isinstance(raw, list):
        return {str(item).strip() for item in raw if str(item).strip()}
    if isinstance(raw, str):
        parts = raw.replace(",", " ").split()
        return {p.strip() for p in parts if p.strip()}
    return set()


def _sanitize_redirect(redirect_to: str) -> str:
    value = (redirect_to or "/").strip()
    if not value.startswith("/") or value.startswith("//"):
        return "/"
    return value


class OIDCProvider:
    """Standards-compliant OpenID Connect Authorization Code + PKCE (S256) client."""

    def __init__(
        self,
        db: SQLitePersistenceBackend,
        identity: LocalIdentityProvider,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.db = db
        self.identity = identity
        self.settings = settings
        self._transport = transport
        self._discovery_cache: dict[str, Any] | None = None
        self._discovery_cached_at: float = 0.0
        self._jwks_cache: dict[str, Any] | None = None
        self._jwks_cached_at: float = 0.0

    @property
    def is_enabled(self) -> bool:
        return (
            self.settings.oidc_enabled
            and bool(self.settings.oidc_issuer_url.strip())
            and bool(self.settings.oidc_client_id.strip())
        )

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=15.0,
            verify=self.settings.oidc_tls_verify,
            transport=self._transport,
        )

    async def discover(self, *, force_refresh: bool = False) -> dict[str, Any]:
        if not self.is_enabled:
            raise OIDCAuthError("OIDC SSO is not enabled")
        now = time.monotonic()
        if not force_refresh and self._discovery_cache and (now - self._discovery_cached_at) < 600:
            return self._discovery_cache
        issuer = self.settings.oidc_issuer_url.rstrip("/")
        url = f"{issuer}/.well-known/openid-configuration"
        try:
            async with self._client() as client:
                resp = await client.get(url)
                resp.raise_for_status()
                doc: dict[str, Any] = resp.json()
        except Exception as exc:
            raise OIDCAuthError(f"OIDC discovery failed at {url}: {exc}") from exc

        for required in ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not doc.get(required):
                raise OIDCAuthError(f"OIDC discovery document missing '{required}'")
        self._discovery_cache = doc
        self._discovery_cached_at = now
        return doc

    async def _fetch_jwks(self, jwks_uri: str, *, force_refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force_refresh and self._jwks_cache and (now - self._jwks_cached_at) < 300:
            return self._jwks_cache
        try:
            async with self._client() as client:
                resp = await client.get(jwks_uri)
                resp.raise_for_status()
                data: dict[str, Any] = resp.json()
        except Exception as exc:
            raise OIDCAuthError(f"Failed to fetch OIDC JWKS: {exc}") from exc
        self._jwks_cache = data
        self._jwks_cached_at = now
        return data

    async def begin_login(self, redirect_to: str = "/") -> str:
        doc = await self.discover()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(48)
        code_challenge = _pkce_challenge(code_verifier)
        safe_redirect = _sanitize_redirect(redirect_to)

        now_dt = datetime.now(UTC)
        expires_at = (now_dt + timedelta(minutes=10)).isoformat()
        await self.db.execute(
            "DELETE FROM oidc_auth_states WHERE expires_at <= ?",
            (now_dt.isoformat(),),
        )
        await self.db.save(
            "oidc_auth_states",
            {
                "state": state,
                "nonce": nonce,
                "code_verifier": code_verifier,
                "redirect_to": safe_redirect,
                "expires_at": expires_at,
                "created_at": utc_now_iso(),
            },
            pk="state",
        )
        params = {
            "response_type": "code",
            "client_id": self.settings.oidc_client_id.strip(),
            "redirect_uri": self.settings.resolved_oidc_redirect_uri,
            "scope": self.settings.oidc_scopes.strip() or "openid profile email",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        sep = "&" if "?" in str(doc["authorization_endpoint"]) else "?"
        return f"{doc['authorization_endpoint']}{sep}{urlencode(params)}"

    async def _verify_id_token(
        self,
        id_token: str,
        doc: dict[str, Any],
        expected_nonce: str,
    ) -> dict[str, Any]:
        jwks_uri = str(doc["jwks_uri"])
        issuer = str(doc["issuer"])
        client_id = self.settings.oidc_client_id.strip()
        allowed_algs = ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "EdDSA"]

        try:
            unverified_header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise OIDCAuthError(f"Invalid ID token header: {exc}") from exc
        kid = unverified_header.get("kid")

        jwks_data = await self._fetch_jwks(jwks_uri)
        key_set = jwt.PyJWKSet.from_dict(jwks_data)
        signing_key = self._match_signing_key(key_set, kid)
        if signing_key is None:
            # Refresh once in case the IdP rotated keys.
            jwks_data = await self._fetch_jwks(jwks_uri, force_refresh=True)
            key_set = jwt.PyJWKSet.from_dict(jwks_data)
            signing_key = self._match_signing_key(key_set, kid)
        if signing_key is None:
            raise OIDCAuthError("No matching JWK found to verify ID token signature")

        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                signing_key.key,
                algorithms=allowed_algs,
                audience=client_id,
                issuer=issuer,
                options={"require": ["exp", "iss", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise OIDCAuthError(f"ID token verification failed: {exc}") from exc

        token_nonce = claims.get("nonce")
        if not token_nonce or not secrets.compare_digest(str(token_nonce), expected_nonce):
            raise OIDCAuthError("OIDC nonce mismatch")
        return claims

    @staticmethod
    def _match_signing_key(key_set: jwt.PyJWKSet, kid: str | None) -> Any:
        if not key_set.keys:
            return None
        if kid:
            for key in key_set.keys:
                if key.key_id == kid:
                    return key
            return None
        if len(key_set.keys) == 1:
            return key_set.keys[0]
        return None

    async def complete_callback(
        self,
        *,
        code: str,
        state: str,
    ) -> tuple[Principal, str, str]:
        if not code or not state:
            raise OIDCAuthError("Missing OIDC authorization code or state")

        saved = await self.db.get("oidc_auth_states", state, pk="state")
        if saved is None:
            raise OIDCAuthError("Invalid or already-used OIDC state")
        await self.db.delete("oidc_auth_states", state, pk="state")

        if datetime.fromisoformat(str(saved["expires_at"])) <= datetime.now(UTC):
            raise OIDCAuthError("OIDC login session expired; please try again")

        doc = await self.discover()
        token_form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.settings.resolved_oidc_redirect_uri,
            "client_id": self.settings.oidc_client_id.strip(),
            "code_verifier": str(saved["code_verifier"]),
        }
        if self.settings.oidc_client_secret.strip():
            token_form["client_secret"] = self.settings.oidc_client_secret.strip()

        try:
            async with self._client() as client:
                token_resp = await client.post(str(doc["token_endpoint"]), data=token_form)
                token_resp.raise_for_status()
                token_data: dict[str, Any] = token_resp.json()
        except Exception as exc:
            raise OIDCAuthError(f"OIDC token exchange failed: {exc}") from exc

        id_token = token_data.get("id_token")
        if not id_token:
            raise OIDCAuthError("OIDC token response did not include an id_token")

        claims = await self._verify_id_token(str(id_token), doc, str(saved["nonce"]))

        # Optional /userinfo enrichment if email or groups claim is absent from ID token.
        access_token = token_data.get("access_token")
        userinfo_endpoint = doc.get("userinfo_endpoint")
        groups_claim = self.settings.oidc_groups_claim.strip() or "groups"
        if access_token and userinfo_endpoint and (not claims.get("email") or groups_claim not in claims):
            try:
                async with self._client() as client:
                    ui_resp = await client.get(
                        str(userinfo_endpoint),
                        headers={"Authorization": f"Bearer {access_token}"},
                    )
                    if ui_resp.status_code == 200:
                        ui_data = ui_resp.json()
                        if isinstance(ui_data, dict):
                            merged = dict(ui_data)
                            merged.update(claims)
                            claims = merged
            except Exception:
                pass

        email = str(claims.get("email") or "").strip().lower()
        allowed_emails = self.settings.oidc_allowed_email_set
        if allowed_emails and email not in allowed_emails:
            raise OIDCAuthError("Account email is not allowed by ORCHESTRATOR_OIDC_ALLOWED_EMAILS")

        scopes = self._resolve_scopes(claims)
        subject = str(claims["sub"])
        username_hint = str(
            claims.get("preferred_username") or email or subject
        ).strip()
        display_name = str(claims.get("name") or username_hint).strip()

        try:
            principal, session_token = await self.identity.create_or_update_federated_session(
                provider="oidc",
                external_subject=f"{doc['issuer']}|{subject}",
                username_hint=username_hint,
                display_name=display_name,
                scopes=scopes,
            )
        except PermissionError as exc:
            raise OIDCAuthError(str(exc)) from exc

        return principal, session_token, _sanitize_redirect(str(saved.get("redirect_to") or "/"))

    def _resolve_scopes(self, claims: dict[str, Any]) -> list[PermissionScope]:
        admin_group = self.settings.oidc_admin_group.strip()
        groups_claim = self.settings.oidc_groups_claim.strip() or "groups"
        if admin_group:
            user_groups = _extract_groups(claims, groups_claim)
            if admin_group in user_groups:
                return list(ALL_SCOPES)
        default_list = self.settings.oidc_default_scope_list
        if not default_list:
            return [PermissionScope.READ]
        return parse_scopes(default_list)
