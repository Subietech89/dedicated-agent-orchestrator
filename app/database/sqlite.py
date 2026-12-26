"""SQLite implementation of PersistenceBackend using WAL mode and online backups."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from app.database.base import BackupMetadata, PersistenceBackend
from app.database.migrations.runner import get_applied_versions, rollback_migration, run_migrations
from app.schemas import utc_now_iso

_EXPORT_TABLES = (
    "workspaces",
    "projects",
    "build_templates",
    "knowledge_entries",
    "resources",
    "models",
    "model_aliases",
    "personas",
    "pipelines",
    "pipeline_steps",
    "schedules",
    "system_mode",
    "settings",
)

# Allowed tables guard to prevent SQL identifier injection in generic repository methods.
_ALLOWED_TABLES = frozenset(
    {
        "schema_migrations",
        "users",
        "sessions",
        "api_keys",
        "mcp_credentials",
        "provider_credentials",
        "workspaces",
        "projects",
        "chat_threads",
        "chat_messages",
        "project_artifacts",
        "build_templates",
        "media_jobs",
        "knowledge_entries",
        "action_proposals",
        "resources",
        "models",
        "model_aliases",
        "health_results",
        "jobs",
        "personas",
        "pipelines",
        "pipeline_steps",
        "handoffs",
        "system_mode",
        "schedules",
        "audit_events",
        "sse_events",
        "settings",
        "config_history",
        "callback_deliveries",
        "oidc_auth_states",
    }
)


def _check_ident(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise ValueError(f"Invalid SQL identifier: {name!r}")
    return name


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class SQLitePersistenceBackend(PersistenceBackend):
    """Async SQLite persistence backend with WAL mode, busy timeout, and safe backups."""

    def __init__(self, db_path: str | Path, *, default_backup_dir: str | Path = "./backups") -> None:
        self.db_path = Path(db_path)
        self.default_backup_dir = Path(default_backup_dir)
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database backend is not initialized")
        return self._conn

    async def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(str(self.db_path))
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA busy_timeout=5000;")
        await conn.execute("PRAGMA foreign_keys=ON;")
        await conn.execute("PRAGMA synchronous=NORMAL;")
        await conn.commit()
        self._conn = conn

    async def migrate(self, *, backup_dir: str | None = None) -> list[str]:
        target_backup_dir = Path(backup_dir) if backup_dir else self.default_backup_dir

        async def _pre_backup(label: str) -> BackupMetadata:
            return await self.backup(str(target_backup_dir), label=label)

        async with self._write_lock:
            return await run_migrations(
                self.conn,
                db_path=self.db_path,
                backup_callback=_pre_backup,
            )

    async def rollback(self, version: str) -> None:
        async with self._write_lock:
            await rollback_migration(self.conn, version)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        async with self._write_lock:
            await self.conn.execute("BEGIN")
            try:
                yield self.conn
                await self.conn.commit()
            except Exception:
                await self.conn.rollback()
                raise

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        async with self._write_lock:
            await self.conn.execute(sql, params)
            await self.conn.commit()

    async def execute_insert_rowid(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        async with self._write_lock:
            cursor = await self.conn.execute(sql, params)
            await self.conn.commit()
            return int(cursor.lastrowid or 0)

    async def fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        async with self.conn.execute(sql, params) as cursor:
            row = await cursor.fetchone()
        return dict(row) if row is not None else None

    async def fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        async with self.conn.execute(sql, params) as cursor:
            rows = await cursor.fetchall()
        return [dict(r) for r in rows]

    async def save(self, table: str, record: dict[str, Any], *, pk: str = "id") -> dict[str, Any]:
        if table not in _ALLOWED_TABLES:
            raise ValueError(f"Unknown table: {table!r}")
        _check_ident(pk)
        cols = [_check_ident(c) for c in record]
        placeholders = ", ".join("?" for _ in cols)
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c != pk)
        sql = (
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT({pk}) DO UPDATE SET {updates}"
            if updates
            else f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"
        )
        values = tuple(record[c] for c in cols)
        async with self._write_lock:
            await self.conn.execute(sql, values)
            await self.conn.commit()
        return dict(record)

    async def get(self, table: str, record_id: str, *, pk: str = "id") -> dict[str, Any] | None:
        if table not in _ALLOWED_TABLES:
            raise ValueError(f"Unknown table: {table!r}")
        _check_ident(pk)
        return await self.fetch_one(f"SELECT * FROM {table} WHERE {pk} = ?", (record_id,))

    async def list(
        self,
        table: str,
        *,
        filters: dict[str, Any] | None = None,
        order_by: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        if table not in _ALLOWED_TABLES:
            raise ValueError(f"Unknown table: {table!r}")
        clauses: list[str] = []
        params: list[Any] = []
        if filters:
            for k, v in filters.items():
                col = _check_ident(k)
                if v is None:
                    clauses.append(f"{col} IS NULL")
                else:
                    clauses.append(f"{col} = ?")
                    params.append(v)
        sql = f"SELECT * FROM {table}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        if order_by:
            # Allow simple "col ASC|DESC"
            parts = order_by.split()
            col = _check_ident(parts[0])
            direction = parts[1].upper() if len(parts) > 1 else "ASC"
            if direction not in ("ASC", "DESC"):
                raise ValueError(f"Invalid sort direction: {direction!r}")
            sql += f" ORDER BY {col} {direction}"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([int(limit), int(offset)])
        return await self.fetch_all(sql, tuple(params))

    async def delete(self, table: str, record_id: str, *, pk: str = "id") -> bool:
        if table not in _ALLOWED_TABLES:
            raise ValueError(f"Unknown table: {table!r}")
        _check_ident(pk)
        async with self._write_lock:
            cursor = await self.conn.execute(f"DELETE FROM {table} WHERE {pk} = ?", (record_id,))
            await self.conn.commit()
            return bool(cursor.rowcount and cursor.rowcount > 0)

    async def export_configuration(self) -> dict[str, Any]:
        """Export runtime config without secrets, credentials, passwords, or key hashes."""
        export: dict[str, Any] = {
            "exported_at": utc_now_iso(),
            "schema_versions": sorted(await get_applied_versions(self.conn)),
            "tables": {},
        }
        for table in _EXPORT_TABLES:
            rows = await self.list(table)
            export["tables"][table] = rows
        return export

    async def current_schema_version(self) -> str:
        versions = sorted(await get_applied_versions(self.conn))
        return versions[-1] if versions else "0000"

    async def backup(self, destination_dir: str, *, label: str = "manual") -> BackupMetadata:
        dest_dir = Path(destination_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        safe_label = "".join(ch if ch.isalnum() or ch in ("-", "_") else "-" for ch in label)
        backup_file = dest_dir / f"orchestrator-{safe_label}-{stamp}.db"
        checksum_file = backup_file.with_suffix(".db.sha256")
        meta_file = backup_file.with_suffix(".db.meta.json")
        schema_ver = await self.current_schema_version()

        def _do_backup() -> None:
            src = sqlite3.connect(str(self.db_path), timeout=10.0)
            dst = sqlite3.connect(str(backup_file))
            try:
                src.backup(dst)
                dst.commit()
            finally:
                dst.close()
                src.close()

        # Run online SQLite backup in a worker thread without holding DB tx open.
        await asyncio.to_thread(_do_backup)
        checksum = await asyncio.to_thread(_sha256_file, backup_file)
        checksum_file.write_text(f"{checksum}  {backup_file.name}\n", encoding="utf-8")
        size_bytes = backup_file.stat().st_size
        created_at = utc_now_iso()
        meta = {
            "backup_file": backup_file.name,
            "checksum_sha256": checksum,
            "schema_version": schema_ver,
            "label": label,
            "created_at": created_at,
            "size_bytes": size_bytes,
            "restore_instructions": (
                "Stop the orchestrator, verify sha256sum -c on the .sha256 file, "
                "replace orchestrator.db (remove stale -wal/-shm files), and restart."
            ),
        }
        meta_file.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return BackupMetadata(
            backup_path=str(backup_file),
            checksum_sha256=checksum,
            schema_version=schema_ver,
            created_at=created_at,
            size_bytes=size_bytes,
            metadata_path=str(meta_file),
        )

    async def restore(self, backup_path: str, *, verify_checksum: bool = True) -> None:
        src_path = Path(backup_path)
        if not src_path.exists():
            raise FileNotFoundError(f"Backup file not found: {src_path}")
        if verify_checksum:
            checksum_file = src_path.with_suffix(".db.sha256")
            if checksum_file.exists():
                expected = checksum_file.read_text(encoding="utf-8").split()[0].strip()
                actual = await asyncio.to_thread(_sha256_file, src_path)
                if actual != expected:
                    raise ValueError(
                        f"Backup checksum mismatch! expected={expected} actual={actual}"
                    )

        async with self._write_lock:
            await self.close()
            for suffix in ("-wal", "-shm"):
                sidecar = Path(f"{self.db_path}{suffix}")
                if sidecar.exists():
                    sidecar.unlink()

            def _do_restore() -> None:
                src = sqlite3.connect(str(src_path))
                dst = sqlite3.connect(str(self.db_path))
                try:
                    src.backup(dst)
                    dst.commit()
                finally:
                    dst.close()
                    src.close()

            await asyncio.to_thread(_do_restore)
            await self.initialize()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
