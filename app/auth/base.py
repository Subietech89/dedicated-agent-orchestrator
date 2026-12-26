"""Abstract IdentityProvider interface (Section 8.3)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from app.schemas import PermissionScope, Principal


@dataclass
class IssuedCredential:
    id: str
    name: str
    credential_type: str  # "api_key" | "mcp"
    key_prefix: str
    plaintext_secret: str  # Returned ONCE at creation/rotation only
    scopes: list[PermissionScope]
    created_at: str


class IdentityProvider(ABC):
    """Abstract identity service allowing local auth to coexist with Pocket ID later."""

    @abstractmethod
    async def authenticate_user(self, username: str, password: str, *, client_key: str = "global") -> tuple[Principal, str] | None:
        """Verify username/password and return (principal, session_token) or None."""

    @abstractmethod
    async def validate_session(self, token: str) -> Principal | None:
        """Validate a session token and return Principal or None."""

    @abstractmethod
    async def validate_api_key(self, api_key: str) -> Principal | None:
        """Validate a machine API key and return Principal or None."""

    @abstractmethod
    async def validate_mcp_credential(self, credential: str) -> Principal | None:
        """Validate an MCP credential and return Principal or None."""

    @abstractmethod
    async def list_users(self) -> list[dict[str, Any]]:
        """List non-secret user records."""

    @abstractmethod
    async def revoke_credential(self, credential_id: str, *, credential_type: str = "api_key") -> bool:
        """Revoke a session, API key, or MCP credential."""

    @abstractmethod
    async def rotate_credential(self, credential_id: str, *, credential_type: str = "api_key") -> IssuedCredential:
        """Rotate a credential and return a new IssuedCredential with one-time plaintext."""
