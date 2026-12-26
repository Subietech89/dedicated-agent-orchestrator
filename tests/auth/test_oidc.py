"""Tests for generic OIDC SSO (Discovery, PKCE S256, JWKS RS256, groups/emails, local fallback)."""

from __future__ import annotations

import base64
import hashlib
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import Settings
from app.main import create_app


def _b64uint(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _build_mock_oidc_server(
    issuer: str = "https://idp.test",
    client_id: str = "orch-client",
) -> tuple[FastAPI, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_nums = private_key.public_key().public_numbers()
    jwk = {
        "kty": "RSA",
        "use": "sig",
        "alg": "RS256",
        "kid": "test-key-1",
        "n": _b64uint(pub_nums.n),
        "e": _b64uint(pub_nums.e),
    }

    state: dict[str, Any] = {
        "last_code_challenge": "",
        "next_nonce": "",
        "next_claims": {
            "sub": "user-123",
            "preferred_username": "alice",
            "name": "Alice Admin",
            "email": "alice@example.com",
            "groups": ["orchestrator-admins"],
        },
        "auth_codes": {},
    }

    idp = FastAPI()

    @idp.get("/.well-known/openid-configuration")
    async def discovery() -> JSONResponse:
        return JSONResponse(
            {
                "issuer": issuer,
                "authorization_endpoint": f"{issuer}/authorize",
                "token_endpoint": f"{issuer}/token",
                "userinfo_endpoint": f"{issuer}/userinfo",
                "jwks_uri": f"{issuer}/jwks",
            }
        )

    @idp.get("/jwks")
    async def jwks() -> JSONResponse:
        return JSONResponse({"keys": [jwk]})

    @idp.post("/token")
    async def token(request: Request) -> JSONResponse:
        form = await request.form()
        code = str(form.get("code", ""))
        verifier = str(form.get("code_verifier", ""))
        expected = state["auth_codes"].pop(code, None)
        if expected is None:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        if digest != expected["code_challenge"]:
            return JSONResponse({"error": "invalid_pkce"}, status_code=400)

        now = int(time.time())
        claims = {
            "iss": issuer,
            "aud": client_id,
            "iat": now,
            "exp": now + 300,
            "nonce": expected["nonce"],
            **state["next_claims"],
        }
        id_token = jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": "test-key-1"})
        return JSONResponse(
            {
                "access_token": "mock-access-token",
                "token_type": "Bearer",
                "id_token": id_token,
            }
        )

    @idp.get("/userinfo")
    async def userinfo() -> JSONResponse:
        return JSONResponse(state["next_claims"])

    return idp, state


@pytest.mark.asyncio
async def test_oidc_pkce_flow_groups_email_allowlist_and_fallbacks(tmp_path: Path) -> None:
    idp_app, idp_state = _build_mock_oidc_server()
    idp_transport = httpx.ASGITransport(app=idp_app)

    settings = Settings(
        env="test",
        secret_key="test-secret-key-for-oidc-tests-1234567890",
        admin_username="admin",
        admin_password="local-admin-password",
        public_url="http://testserver",
        database_path=str(tmp_path / "oidc.db"),
        backup_dir=str(tmp_path / "backups"),
        workspaces_dir=str(tmp_path / "workspaces"),
        enable_background_tasks=False,
        allow_local_login=True,
        oidc_enabled=True,
        oidc_provider_name="Pocket ID",
        oidc_issuer_url="https://idp.test",
        oidc_client_id="orch-client",
        oidc_client_secret="oidc-test-secret",
        oidc_groups_claim="groups",
        oidc_admin_group="orchestrator-admins",
        oidc_allowed_emails="alice@example.com,bob@example.com",
        oidc_default_scopes="read,execute",
        frontend_dist_dir=str(tmp_path / "no-dist"),
    )

    app = create_app(settings, oidc_transport=idp_transport)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            follow_redirects=False,
        ) as client:
            # 1. Public discovery endpoint
            prov = (await client.get("/api/auth/providers")).json()
            assert prov["local_enabled"] is True
            assert prov["oidc"]["enabled"] is True
            assert prov["oidc"]["provider_name"] == "Pocket ID"

            # 2. Admin group user via OIDC PKCE flow
            login_resp = await client.get("/api/auth/oidc/login?redirect_to=/")
            assert login_resp.status_code == 302
            parsed = urlparse(login_resp.headers["location"])
            qs = parse_qs(parsed.query)
            state_val = qs["state"][0]
            assert qs["code_challenge_method"][0] == "S256"
            idp_state["auth_codes"]["code-admin"] = {
                "code_challenge": qs["code_challenge"][0],
                "nonce": qs["nonce"][0],
            }

            cb = await client.get(f"/api/auth/oidc/callback?code=code-admin&state={state_val}")
            assert cb.status_code == 302
            assert cb.headers["location"] == "/"
            cookie_val = cb.cookies.get(settings.cookie_name)
            assert cookie_val

            me = await client.get("/api/auth/me", cookies={settings.cookie_name: cookie_val})
            assert me.status_code == 200
            assert "admin" in me.json()["scopes"]
            assert me.json()["name"] == "alice"

            # 3. Replayed state must fail
            replay = await client.get(f"/api/auth/oidc/callback?code=code-admin&state={state_val}")
            assert replay.status_code == 302
            assert "oidc_error=" in replay.headers["location"]

            # 4. Non-admin SSO user receives default scopes only (no admin)
            idp_state["next_claims"] = {
                "sub": "user-456",
                "preferred_username": "bob",
                "name": "Bob Operator",
                "email": "bob@example.com",
                "groups": ["operators"],
            }
            login2 = await client.get("/api/auth/oidc/login")
            qs2 = parse_qs(urlparse(login2.headers["location"]).query)
            idp_state["auth_codes"]["code-bob"] = {
                "code_challenge": qs2["code_challenge"][0],
                "nonce": qs2["nonce"][0],
            }
            cb2 = await client.get(f"/api/auth/oidc/callback?code=code-bob&state={qs2['state'][0]}")
            bob_cookie = cb2.cookies.get(settings.cookie_name)
            assert bob_cookie
            bob_me = (await client.get("/api/auth/me", cookies={settings.cookie_name: bob_cookie})).json()
            assert set(bob_me["scopes"]) == {"read", "execute"}

            # 5. Disallowed email rejected
            idp_state["next_claims"] = {
                "sub": "user-999",
                "preferred_username": "eve",
                "email": "eve@evil.example",
                "groups": ["orchestrator-admins"],
            }
            login3 = await client.get("/api/auth/oidc/login")
            qs3 = parse_qs(urlparse(login3.headers["location"]).query)
            idp_state["auth_codes"]["code-eve"] = {
                "code_challenge": qs3["code_challenge"][0],
                "nonce": qs3["nonce"][0],
            }
            cb3 = await client.get(f"/api/auth/oidc/callback?code=code-eve&state={qs3['state'][0]}")
            assert cb3.status_code == 302
            assert "oidc_error=" in cb3.headers["location"]
            assert cb3.cookies.get(settings.cookie_name) is None

            # 6. Local break-glass admin login still works AND can issue independent API key
            local_resp = await client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "local-admin-password"},
            )
            assert local_resp.status_code == 200
            admin_cookie = local_resp.cookies.get(settings.cookie_name)
            assert admin_cookie
            key_resp = await client.post(
                "/api/auth/api-keys",
                json={"name": "automation", "scopes": ["read"]},
                cookies={settings.cookie_name: admin_cookie},
            )
            assert key_resp.status_code == 201
            api_key = key_resp.json()["secret"]
            api_me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {api_key}"})
            assert api_me.status_code == 200
            assert api_me.json()["actor_type"] == "api_key"
