"""Permission scopes and scope checking helpers (Section 20.3)."""

from __future__ import annotations

from app.schemas import PermissionScope, Principal

ALL_SCOPES: tuple[PermissionScope, ...] = (
    PermissionScope.READ,
    PermissionScope.EXECUTE,
    PermissionScope.CONTROL,
    PermissionScope.ADMIN,
)

DEFAULT_API_KEY_SCOPES: list[PermissionScope] = [
    PermissionScope.READ,
    PermissionScope.EXECUTE,
]

DEFAULT_MCP_SCOPES: list[PermissionScope] = [
    PermissionScope.READ,
    PermissionScope.EXECUTE,
    PermissionScope.CONTROL,
]


def parse_scopes(raw: list[str]) -> list[PermissionScope]:
    parsed: list[PermissionScope] = []
    for item in raw:
        scope = PermissionScope(item.strip().lower())
        if scope not in parsed:
            parsed.append(scope)
    return parsed


def require_scope(principal: Principal, required: PermissionScope) -> None:
    if not principal.has_scope(required):
        raise PermissionError(
            f"Caller '{principal.name}' lacks required scope '{required.value}'"
        )
