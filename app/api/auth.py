"""Authentication, session, API key, and MCP credential management endpoints."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.api.deps import get_container, get_current_principal, require_scope
from app.auth.local import AuthRateLimitedError
from app.auth.oidc import OIDCAuthError
from app.auth.scopes import DEFAULT_API_KEY_SCOPES, DEFAULT_MCP_SCOPES, parse_scopes
from app.container import AppContainer
from app.schemas import PermissionScope, Principal

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str
    password: str


class CreateCredentialRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    scopes: list[str] | None = None


@router.get("/providers")
async def auth_providers(request: Request) -> dict[str, object]:
    """Public discovery endpoint telling the login UI which sign-in methods are enabled."""
    container = get_container(request)
    return {
        "local_enabled": container.settings.allow_local_login,
        "oidc": {
            "enabled": container.oidc.is_enabled,
            "provider_name": container.settings.oidc_provider_name,
            "login_url": "/api/auth/oidc/login",
        },
    }


@router.get("/oidc/login")
async def oidc_login(
    request: Request,
    redirect_to: str = Query(default="/"),
) -> RedirectResponse:
    container = get_container(request)
    if not container.oidc.is_enabled:
        raise HTTPException(status_code=404, detail="OIDC SSO is not enabled")
    try:
        auth_url = await container.oidc.begin_login(redirect_to=redirect_to)
    except OIDCAuthError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return RedirectResponse(url=auth_url, status_code=302)


@router.get("/oidc/callback")
async def oidc_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    error_description: str | None = Query(default=None),
) -> RedirectResponse:
    container = get_container(request)
    if not container.oidc.is_enabled:
        raise HTTPException(status_code=404, detail="OIDC SSO is not enabled")
    if error:
        msg = error_description or error
        await container.audit.record(
            action="auth.oidc_login_failed",
            actor="oidc",
            actor_type="user",
            status="failure",
            details={"error": msg},
        )
        return RedirectResponse(url=f"/?oidc_error={quote(msg)}", status_code=302)

    try:
        principal, session_token, redirect_to = await container.oidc.complete_callback(
            code=code or "",
            state=state or "",
        )
    except OIDCAuthError as exc:
        await container.audit.record(
            action="auth.oidc_login_failed",
            actor="oidc",
            actor_type="user",
            status="failure",
            details={"error": str(exc)},
        )
        return RedirectResponse(url=f"/?oidc_error={quote(str(exc))}", status_code=302)

    resp = RedirectResponse(url=redirect_to, status_code=302)
    resp.set_cookie(
        key=container.settings.cookie_name,
        value=session_token,
        httponly=True,
        secure=container.settings.cookie_secure,
        samesite="lax",
        max_age=container.settings.session_ttl_seconds,
        path="/",
    )
    await container.audit.record(
        action="auth.oidc_login",
        actor=principal,
        target_type="session",
        target_id=principal.credential_id or "",
        details={"provider": container.settings.oidc_provider_name},
    )
    return resp


@router.post("/login")
async def login(payload: LoginRequest, request: Request, response: Response) -> dict[str, object]:
    container: AppContainer = get_container(request)
    if not container.settings.allow_local_login:
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "local_login_disabled", "message": "Local password login is disabled"}},
        )
    client_host = request.client.host if request.client else "unknown"
    try:
        result = await container.identity.authenticate_user(
            payload.username,
            payload.password,
            client_key=client_host,
        )
    except AuthRateLimitedError as exc:
        await container.audit.record(
            action="auth.login_rate_limited",
            actor=payload.username,
            actor_type="user",
            status="denied",
            details={"client": client_host},
        )
        raise HTTPException(status_code=429, detail={"error": {"code": "rate_limited", "message": str(exc)}}) from exc

    if result is None:
        await container.audit.record(
            action="auth.login_failed",
            actor=payload.username,
            actor_type="user",
            status="failure",
            details={"client": client_host},
        )
        raise HTTPException(status_code=401, detail={"error": {"code": "invalid_credentials", "message": "Invalid username or password"}})

    principal, session_token = result
    response.set_cookie(
        key=container.settings.cookie_name,
        value=session_token,
        httponly=True,
        secure=container.settings.cookie_secure,
        samesite="lax",
        max_age=container.settings.session_ttl_seconds,
        path="/",
    )
    await container.audit.record(
        action="auth.login",
        actor=principal,
        target_type="session",
        target_id=principal.credential_id or "",
    )
    return {
        "user": {
            "id": principal.id,
            "username": principal.name,
            "scopes": [s.value for s in principal.scopes],
        }
    }


@router.post("/logout")
async def logout(request: Request, response: Response) -> dict[str, bool]:
    container = get_container(request)
    token = request.cookies.get(container.settings.cookie_name)
    if token:
        await container.identity.logout_session(token)
    response.delete_cookie(key=container.settings.cookie_name, path="/")
    return {"ok": True}


@router.get("/me")
async def me(principal: Principal = Depends(get_current_principal)) -> dict[str, object]:
    return {
        "id": principal.id,
        "name": principal.name,
        "actor_type": principal.actor_type,
        "scopes": [s.value for s in principal.scopes],
    }


@router.get("/api-keys")
async def list_api_keys(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, object]:
    container = get_container(request)
    return {"items": await container.identity.list_api_keys()}


@router.post("/api-keys", status_code=201)
async def create_api_key(
    payload: CreateCredentialRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, object]:
    container = get_container(request)
    scopes = parse_scopes(payload.scopes) if payload.scopes else DEFAULT_API_KEY_SCOPES
    issued = await container.identity.create_api_key(
        payload.name,
        scopes,
        owner_user_id=principal.id if principal.actor_type == "user" else None,
    )
    await container.audit.record(
        action="api_key.create",
        actor=principal,
        target_type="api_key",
        target_id=issued.id,
        details={"name": issued.name, "key_prefix": issued.key_prefix, "scopes": [s.value for s in scopes]},
    )
    return {
        "id": issued.id,
        "name": issued.name,
        "key_prefix": issued.key_prefix,
        "secret": issued.plaintext_secret,  # Displayed ONCE only
        "scopes": [s.value for s in issued.scopes],
        "created_at": issued.created_at,
        "warning": "Store this key securely now. It will not be displayed again.",
    }


@router.post("/api-keys/{key_id}/revoke")
async def revoke_api_key(
    key_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, object]:
    container = get_container(request)
    ok = await container.identity.revoke_credential(key_id, credential_type="api_key")
    if not ok:
        raise HTTPException(status_code=404, detail="API key not found")
    await container.audit.record(action="api_key.revoke", actor=principal, target_type="api_key", target_id=key_id)
    return {"revoked": True, "id": key_id}


@router.post("/api-keys/{key_id}/rotate")
async def rotate_api_key(
    key_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, object]:
    container = get_container(request)
    try:
        issued = await container.identity.rotate_credential(key_id, credential_type="api_key")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await container.audit.record(
        action="api_key.rotate",
        actor=principal,
        target_type="api_key",
        target_id=issued.id,
        details={"previous_id": key_id},
    )
    return {
        "id": issued.id,
        "name": issued.name,
        "key_prefix": issued.key_prefix,
        "secret": issued.plaintext_secret,
        "scopes": [s.value for s in issued.scopes],
        "created_at": issued.created_at,
    }


@router.get("/mcp-credentials")
async def list_mcp_credentials(
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, object]:
    container = get_container(request)
    return {"items": await container.identity.list_mcp_credentials()}


@router.post("/mcp-credentials", status_code=201)
async def create_mcp_credential(
    payload: CreateCredentialRequest,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, object]:
    container = get_container(request)
    scopes = parse_scopes(payload.scopes) if payload.scopes else DEFAULT_MCP_SCOPES
    issued = await container.identity.create_mcp_credential(
        payload.name,
        scopes,
        owner_user_id=principal.id if principal.actor_type == "user" else None,
    )
    await container.audit.record(
        action="mcp_credential.create",
        actor=principal,
        target_type="mcp_credential",
        target_id=issued.id,
        details={"name": issued.name, "key_prefix": issued.key_prefix, "scopes": [s.value for s in scopes]},
    )
    return {
        "id": issued.id,
        "name": issued.name,
        "key_prefix": issued.key_prefix,
        "secret": issued.plaintext_secret,  # Displayed ONCE only
        "scopes": [s.value for s in issued.scopes],
        "created_at": issued.created_at,
        "warning": "Store this MCP credential securely now. It will not be displayed again.",
    }


@router.post("/mcp-credentials/{cred_id}/revoke")
async def revoke_mcp_credential(
    cred_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, object]:
    container = get_container(request)
    ok = await container.identity.revoke_credential(cred_id, credential_type="mcp")
    if not ok:
        raise HTTPException(status_code=404, detail="MCP credential not found")
    await container.audit.record(
        action="mcp_credential.revoke",
        actor=principal,
        target_type="mcp_credential",
        target_id=cred_id,
    )
    return {"revoked": True, "id": cred_id}


@router.post("/mcp-credentials/{cred_id}/rotate")
async def rotate_mcp_credential(
    cred_id: str,
    request: Request,
    principal: Principal = Depends(require_scope(PermissionScope.ADMIN)),
) -> dict[str, object]:
    container = get_container(request)
    try:
        issued = await container.identity.rotate_credential(cred_id, credential_type="mcp")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await container.audit.record(
        action="mcp_credential.rotate",
        actor=principal,
        target_type="mcp_credential",
        target_id=issued.id,
        details={"previous_id": cred_id},
    )
    return {
        "id": issued.id,
        "name": issued.name,
        "key_prefix": issued.key_prefix,
        "secret": issued.plaintext_secret,
        "scopes": [s.value for s in issued.scopes],
        "created_at": issued.created_at,
    }
