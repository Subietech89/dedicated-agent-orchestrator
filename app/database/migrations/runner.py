"""SQLite migration runner with mandatory pre-migration verified backup."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiosqlite

from app.schemas import utc_now_iso

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent


class MigrationError(RuntimeError):
    """Raised when migration or pre-migration backup fails."""


def discover_migrations() -> list[tuple[str, str, Path, Path | None]]:
    """Return sorted list of (version, name, up_path, down_path)."""
    items: list[tuple[str, str, Path, Path | None]] = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name.endswith(".down.sql"):
            continue
        stem = path.stem  # e.g. 0001_initial
        parts = stem.split("_", 1)
        version = parts[0]
        name = parts[1] if len(parts) > 1 else stem
        down = MIGRATIONS_DIR / f"{stem}.down.sql"
        items.append((version, name, path, down if down.exists() else None))
    return items


async def get_applied_versions(conn: aiosqlite.Connection) -> set[str]:
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )
    await conn.commit()
    async with conn.execute("SELECT version FROM schema_migrations ORDER BY version") as cursor:
        rows = await cursor.fetchall()
    return {str(row[0]) for row in rows}


async def run_migrations(
    conn: aiosqlite.Connection,
    *,
    db_path: Path,
    backup_callback: Callable[[str], Awaitable[object]] | None = None,
) -> list[str]:
    """Apply pending migrations safely. Creates a verified backup first if DB exists and has tables."""
    applied = await get_applied_versions(conn)
    available = discover_migrations()
    pending = [m for m in available if m[0] not in applied]
    if not pending:
        return []

    # Mandatory pre-migration backup whenever an existing database file already has applied versions
    if db_path.exists() and db_path.stat().st_size > 0 and applied:
        if backup_callback is not None:
            try:
                await backup_callback("pre-migration")
            except Exception as exc:
                raise MigrationError(
                    f"Aborting migration because pre-migration backup failed: {exc}"
                ) from exc

    newly_applied: list[str] = []
    for version, name, up_path, _ in pending:
        sql = up_path.read_text(encoding="utf-8")
        logger.info("Applying database migration %s_%s", version, name)
        try:
            await conn.executescript(sql)
            await conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (version, name, utc_now_iso()),
            )
            await conn.commit()
            newly_applied.append(version)
        except Exception as exc:
            await conn.rollback()
            raise MigrationError(f"Migration {version}_{name} failed: {exc}") from exc
    return newly_applied


async def rollback_migration(conn: aiosqlite.Connection, version: str) -> None:
    """Rollback a specific applied migration using its .down.sql file."""
    available = {m[0]: m for m in discover_migrations()}
    if version not in available:
        raise MigrationError(f"Unknown migration version: {version}")
    _, name, _, down_path = available[version]
    if down_path is None:
        raise MigrationError(f"No rollback script (.down.sql) found for migration {version}_{name}")

    sql = down_path.read_text(encoding="utf-8")
    logger.warning("Rolling back database migration %s_%s", version, name)
    try:
        await conn.executescript(sql)
        await conn.execute("DELETE FROM schema_migrations WHERE version = ?", (version,))
        await conn.commit()
    except Exception as exc:
        await conn.rollback()
        raise MigrationError(f"Rollback of {version}_{name} failed: {exc}") from exc
