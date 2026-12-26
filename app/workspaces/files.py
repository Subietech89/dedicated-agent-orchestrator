"""Sandboxed project workspace file manager & artifact indexer."""

from __future__ import annotations

import hashlib
import mimetypes
import uuid
from pathlib import Path
from typing import Any

from app.database.sqlite import SQLitePersistenceBackend
from app.schemas import utc_now_iso

_CODE_EXTS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".json", ".toml", ".yaml", ".yml",
    ".sql", ".sh", ".css", ".html", ".xml", ".go", ".rs", ".java", ".c", ".cpp", ".h",
    ".ini", ".cfg", ".conf", ".env",
}
_DOC_EXTS = {".md", ".txt", ".rst", ".csv", ".pdf"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"}
_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi"}


def classify_artifact_type(rel_path: str) -> str:
    lower = rel_path.lower()
    if "handoff" in lower:
        return "handoff"
    ext = Path(lower).suffix
    name = Path(lower).name
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _DOC_EXTS:
        return "doc"
    if ext in _CODE_EXTS or name in ("Dockerfile", "Makefile", "LICENSE"):
        return "code"
    return "other"


def _guess_mime(rel_path: str) -> str:
    mime, _ = mimetypes.guess_type(rel_path)
    return mime or "application/octet-stream"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class WorkspaceSecurityError(PermissionError):
    """Raised when a path attempts directory traversal or symlink escape."""


class WorkspaceFileManager:
    """Strictly jails every file operation inside <workspaces_dir>/<project_id>/."""

    def __init__(self, db: SQLitePersistenceBackend, workspaces_dir: str | Path) -> None:
        self.db = db
        self.root_dir = Path(workspaces_dir).resolve()

    def project_dir(self, project_id: str) -> Path:
        if not project_id or "/" in project_id or "\\" in project_id or ".." in project_id:
            raise WorkspaceSecurityError(f"Invalid project_id: {project_id!r}")
        return (self.root_dir / project_id).resolve()

    def ensure_project_dir(self, project_id: str) -> Path:
        pdir = self.project_dir(project_id)
        pdir.mkdir(parents=True, exist_ok=True)
        return pdir

    def resolve_safe(self, project_id: str, rel_path: str) -> tuple[Path, str]:
        if not rel_path or "\x00" in rel_path:
            raise WorkspaceSecurityError("Path must be a non-empty relative path without null bytes")
        if rel_path.startswith(("/", "\\")):
            raise WorkspaceSecurityError(f"Absolute paths are forbidden: {rel_path!r}")
        parts = Path(rel_path).parts
        if ".." in parts:
            raise WorkspaceSecurityError(f"Path traversal forbidden: {rel_path!r}")

        base = self.ensure_project_dir(project_id)
        candidate = base / rel_path
        # Check existing symlink targets strictly
        if candidate.is_symlink():
            real_target = candidate.resolve(strict=False)
            if base != real_target and base not in real_target.parents:
                raise WorkspaceSecurityError(f"Symlink escapes workspace boundary: {rel_path!r}")

        resolved = candidate.resolve(strict=False)
        if base != resolved and base not in resolved.parents:
            raise WorkspaceSecurityError(f"Resolved path escapes workspace boundary: {rel_path!r}")
        normalized = resolved.relative_to(base).as_posix()
        return resolved, normalized

    async def write_file(
        self,
        project_id: str,
        rel_path: str,
        content: str,
        *,
        created_by: str = "agent",
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        data = content.encode("utf-8")
        return await self.save_bytes(
            project_id,
            rel_path,
            data,
            created_by=created_by,
            thread_id=thread_id,
        )

    async def save_bytes(
        self,
        project_id: str,
        rel_path: str,
        data: bytes,
        *,
        created_by: str = "user",
        thread_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        import json

        target, normalized = self.resolve_safe(project_id, rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

        existing = await self.db.fetch_one(
            "SELECT id, created_at FROM project_artifacts WHERE project_id = ? AND relative_path = ?",
            (project_id, normalized),
        )
        now = utc_now_iso()
        artifact_id = str(existing["id"]) if existing else f"art_{uuid.uuid4().hex[:12]}"
        record = {
            "id": artifact_id,
            "project_id": project_id,
            "thread_id": thread_id,
            "relative_path": normalized,
            "artifact_type": classify_artifact_type(normalized),
            "mime_type": _guess_mime(normalized),
            "size_bytes": len(data),
            "sha256": _sha256_bytes(data),
            "created_by": created_by,
            "metadata_json": json.dumps(metadata or {}),
            "created_at": str(existing["created_at"]) if existing else now,
            "updated_at": now,
        }
        await self.db.save("project_artifacts", record)
        return self._deserialize(record)

    async def read_file(self, project_id: str, rel_path: str, *, max_bytes: int = 512_000) -> dict[str, Any]:
        target, normalized = self.resolve_safe(project_id, rel_path)
        if not target.exists() or not target.is_file():
            raise FileNotFoundError(f"File not found: {normalized}")
        raw = target.read_bytes()
        truncated = len(raw) > max_bytes
        slice_bytes = raw[:max_bytes]
        try:
            text = slice_bytes.decode("utf-8")
            is_binary = False
        except UnicodeDecodeError:
            text = ""
            is_binary = True
        return {
            "relative_path": normalized,
            "artifact_type": classify_artifact_type(normalized),
            "mime_type": _guess_mime(normalized),
            "size_bytes": len(raw),
            "is_binary": is_binary,
            "truncated": truncated,
            "content": text,
        }

    async def edit_file(
        self,
        project_id: str,
        rel_path: str,
        old_text: str,
        new_text: str,
        *,
        created_by: str = "agent",
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        target, normalized = self.resolve_safe(project_id, rel_path)
        if not target.exists() or not target.is_file():
            raise FileNotFoundError(f"File not found: {normalized}")
        current = target.read_text(encoding="utf-8")
        if old_text not in current:
            raise ValueError(f"Target text not found in '{normalized}'")
        updated = current.replace(old_text, new_text, 1)
        return await self.write_file(
            project_id,
            normalized,
            updated,
            created_by=created_by,
            thread_id=thread_id,
        )

    async def delete_file(self, project_id: str, rel_path: str) -> bool:
        target, normalized = self.resolve_safe(project_id, rel_path)
        existed = False
        if target.exists() and target.is_file():
            target.unlink()
            existed = True
        await self.db.execute(
            "DELETE FROM project_artifacts WHERE project_id = ? AND relative_path = ?",
            (project_id, normalized),
        )
        return existed

    async def get_artifact(self, project_id: str, artifact_id: str) -> dict[str, Any] | None:
        row = await self.db.fetch_one(
            "SELECT * FROM project_artifacts WHERE project_id = ? AND id = ?",
            (project_id, artifact_id),
        )
        return self._deserialize(row) if row else None

    async def get_artifact_path(self, project_id: str, artifact_id: str) -> tuple[Path, dict[str, Any]]:
        art = await self.get_artifact(project_id, artifact_id)
        if art is None:
            raise FileNotFoundError(f"Artifact not found: {artifact_id}")
        target, _ = self.resolve_safe(project_id, str(art["relative_path"]))
        if not target.exists():
            raise FileNotFoundError(f"Artifact file missing on disk: {art['relative_path']}")
        return target, art

    async def sync_index(self, project_id: str, *, default_creator: str = "user") -> list[dict[str, Any]]:
        base = self.ensure_project_dir(project_id)
        seen: set[str] = set()
        for path in base.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(base).as_posix()
            if rel.startswith(".git/") or "/__pycache__/" in f"/{rel}":
                continue
            seen.add(rel)
            existing = await self.db.fetch_one(
                "SELECT id, size_bytes, sha256 FROM project_artifacts WHERE project_id = ? AND relative_path = ?",
                (project_id, rel),
            )
            data = path.read_bytes()
            digest = _sha256_bytes(data)
            if existing and existing["sha256"] == digest:
                continue
            now = utc_now_iso()
            artifact_id = str(existing["id"]) if existing else f"art_{uuid.uuid4().hex[:12]}"
            await self.db.save(
                "project_artifacts",
                {
                    "id": artifact_id,
                    "project_id": project_id,
                    "thread_id": None,
                    "relative_path": rel,
                    "artifact_type": classify_artifact_type(rel),
                    "mime_type": _guess_mime(rel),
                    "size_bytes": len(data),
                    "sha256": digest,
                    "created_by": default_creator,
                    "metadata_json": "{}",
                    "created_at": now,
                    "updated_at": now,
                },
            )
        return await self.list_artifacts(project_id)

    async def list_artifacts(self, project_id: str) -> list[dict[str, Any]]:
        rows = await self.db.list(
            "project_artifacts",
            filters={"project_id": project_id},
            order_by="relative_path ASC",
        )
        return [self._deserialize(r) for r in rows]

    async def list_files(self, project_id: str) -> dict[str, Any]:
        self.ensure_project_dir(project_id)
        items = await self.list_artifacts(project_id)
        grouped: dict[str, list[dict[str, Any]]] = {
            "code": [],
            "doc": [],
            "handoff": [],
            "image": [],
            "video": [],
            "other": [],
        }
        for item in items:
            bucket = str(item["artifact_type"])
            grouped.setdefault(bucket, []).append(item)
        return {"project_id": project_id, "items": items, "grouped": grouped, "total": len(items)}

    @staticmethod
    def _deserialize(row: dict[str, Any]) -> dict[str, Any]:
        import json

        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "thread_id": row.get("thread_id"),
            "relative_path": row["relative_path"],
            "artifact_type": row["artifact_type"],
            "mime_type": row["mime_type"],
            "size_bytes": int(row.get("size_bytes", 0)),
            "sha256": row.get("sha256", ""),
            "created_by": row.get("created_by", "user"),
            "metadata": json.loads(row.get("metadata_json") or "{}"),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
