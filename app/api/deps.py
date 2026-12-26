"""Shared FastAPI authentication and scope enforcement dependencies."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request

from app.container import AppContainer
from app.schemas import PermissionScope, Principal


def get_container(request: Request) -> AppContainer:
    return request.app.state.container  # type: ignore[no-any-return]


def _extract_bearer(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    x_api_key = request.headers.get("X-API-Key")
    if x_api_key:
        return x_api_key.strip()
    return None


async def get_current_principal(request: Request) -> Principal:
    container = get_container(request)
    token = _extract_bearer(request)
    if token:
        principal = await container.identity.validate_api_key(token)
        if principal is not None:
            return principal
        mcp_principal = await container.identity.validate_mcp_credential(token)
        if mcp_principal is not None:
            return mcp_principal
        raise HTTPException(status_code=401, detail={"error": {"code": "unauthorized", "message": "Invalid credential"}})

    cookie_token = request.cookies.get(container.settings.cookie_name)
    if cookie_token:
        principal = await container.identity.validate_session(cookie_token)
        if principal is not None:
            return principal

    raise HTTPException(
        status_code=401,
        detail={"error": {"code": "unauthorized", "message": "Authentication required"}},
    )


def require_scope(required: PermissionScope):
    async def _dependency(principal: Principal = Depends(get_current_principal)) -> Principal:
        if not principal.has_scope(required):
            raise HTTPException(
                status_code=403,
                detail={
                    "error": {
                        "code": "forbidden",
                        "message": f"Required scope '{required.value}' is missing",
                    }
                },
            )
        return principal

    return _dependency
