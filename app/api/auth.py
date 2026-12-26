"""Authentication, session, API key, and MCP credential management endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api.deps import get_container, get_current_principal, require_scope
from app.auth.local import AuthRateLimitedError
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


@router.post("/login")
async def login(payload: LoginRequest, request: Request, response: Response) -> dict[str, object]:
    container: AppContainer = get_container(request)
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
