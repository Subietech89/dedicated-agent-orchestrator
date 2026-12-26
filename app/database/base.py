"""Abstract persistence backend interface (Section 8.2)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any


@dataclass
class BackupMetadata:
    backup_path: str
    checksum_sha256: str
    schema_version: str
    created_at: str
    size_bytes: int
    metadata_path: str | None = None


class PersistenceBackend(ABC):
    """Provider-neutral persistence interface so SQLite can later be replaced by PostgreSQL."""

    @abstractmethod
    async def initialize(self) -> None:
        """Open connection(s) and configure engine settings (e.g. WAL, busy timeout)."""

    @abstractmethod
    async def migrate(self, *, backup_dir: str | None = None) -> list[str]:
        """Apply pending schema migrations after creating a verified backup."""

    @asynccontextmanager
    @abstractmethod
    async def transaction(self) -> AsyncIterator[Any]:
        """Yield a short-lived transactional scope."""
        yield  # pragma: no cover

    @abstractmethod
    async def save(self, table: str, record: dict[str, Any], *, pk: str = "id") -> dict[str, Any]:
        """Insert or update a record in a table."""

    @abstractmethod
    async def get(self, table: str, record_id: str, *, pk: str = "id") -> dict[str, Any] | None:
        """Fetch a single record by primary key."""

    @abstractmethod
    async def list(
        self,
        table: str,
        *,
        filters: dict[str, Any] | None = None,
        order_by: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Query records with simple equality filters and ordering."""

    @abstractmethod
    async def delete(self, table: str, record_id: str, *, pk: str = "id") -> bool:
        """Delete a record by primary key."""

    @abstractmethod
    async def export_configuration(self) -> dict[str, Any]:
        """Export runtime configuration without secrets or credential hashes."""

    @abstractmethod
    async def backup(self, destination_dir: str, *, label: str = "manual") -> BackupMetadata:
        """Create a consistent backup with SHA-256 checksum and metadata."""

    @abstractmethod
    async def restore(self, backup_path: str, *, verify_checksum: bool = True) -> None:
        """Restore database state from a verified backup."""

    @abstractmethod
    async def close(self) -> None:
        """Close connections cleanly."""
