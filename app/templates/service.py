"""Curated coding structure & build blueprint service supporting builtin, local_dir, and allowlisted git templates."""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.audit.service import AuditService
from app.database.sqlite import SQLitePersistenceBackend
from app.safety.ssrf import UnsafeURLError, validate_http_url
from app.schemas import Principal, utc_now_iso
from app.workspaces.files import WorkspaceFileManager

BUILTIN_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "tpl_python_fastapi",
        "name": "Python FastAPI Service",
        "slug": "python-fastapi",
        "stack": "python / fastapi",
        "description": "Minimal FastAPI service with /health endpoint, pytest test, and Dockerfile.",
        "commands": {
            "install": "pip install -e '.[dev]'",
            "dev": "uvicorn app.main:app --reload",
            "test": "pytest",
        },
        "conventions_prompt": "Follow FastAPI + type-hinted Python 3.12 conventions. Keep routes in app/main.py or app/routers/ and tests in tests/.",
    },
    {
        "id": "tpl_react_vite_ts",
        "name": "React + Vite + TypeScript",
        "slug": "react-vite-ts",
        "stack": "typescript / react / vite",
        "description": "Clean React 18 + Vite 6 + strict TypeScript frontend layout.",
        "commands": {
            "install": "npm install",
            "dev": "npm run dev",
            "build": "npm run build",
        },
        "conventions_prompt": "Use strict TypeScript React functional components under src/. Keep builds passing via npm run build.",
    },
    {
        "id": "tpl_fullstack_fastapi_react",
        "name": "Full-Stack FastAPI + React",
        "slug": "fullstack-fastapi-react",
        "stack": "fastapi / react / docker-compose",
        "description": "Split backend/ + frontend/ monorepo wired with docker-compose.yml.",
        "commands": {
            "dev": "docker compose up",
            "build": "cd frontend && npm run build",
        },
        "conventions_prompt": "Keep API code in backend/ and UI code in frontend/. Update docker-compose.yml when adding services or ports.",
    },
    {
        "id": "tpl_node_ts_api",
        "name": "Node TypeScript API",
        "slug": "node-ts-api",
        "stack": "node / typescript",
        "description": "Zero-framework Node.js 22 HTTP API with TypeScript and node:test.",
        "commands": {
            "install": "npm install",
            "build": "npm run build",
            "test": "npm test",
        },
        "conventions_prompt": "Keep source files under src/ with ESM imports and tests under tests/ using node:test.",
    },
    {
        "id": "tpl_python_cli",
        "name": "Python CLI Tool",
        "slug": "python-cli",
        "stack": "python / argparse",
        "description": "Compact Python CLI package with src/cli.py and pytest scaffold.",
        "commands": {
            "install": "pip install -e '.[dev]'",
            "dev": "python src/cli.py",
            "test": "pytest",
        },
        "conventions_prompt": "Keep CLI entrypoint clean in src/cli.py with argparse and unit tests in tests/.",
    },
    {
        "id": "tpl_static_web",
        "name": "Static Web App",
        "slug": "static-web",
        "stack": "html / css / js",
        "description": "Zero-build static HTML/CSS/JS site with dark styling.",
        "commands": {
            "dev": "python3 -m http.server 8080",
        },
        "conventions_prompt": "Keep markup in index.html, styles in styles.css, and scripts in app.js with zero external CDNs.",
    },
]


def _substitute_vars(text: str, variables: dict[str, str]) -> str:
    out = text
    for key, val in variables.items():
        out = out.replace(f"{{{{{key}}}}}", val)
    return out


class TemplateService:
    def __init__(
        self,
        db: SQLitePersistenceBackend,
        scaffolds_dir: str | Path,
        audit: AuditService,
        *,
        git_allowlist: list[str] | None = None,
    ) -> None:
        self.db = db
        self.scaffolds_dir = Path(scaffolds_dir).resolve()
        self.audit = audit
        self.git_allowlist = [h.strip().lower() for h in (git_allowlist or []) if h.strip()]

    async def seed_builtins(self) -> None:
        now = utc_now_iso()
        for tpl in BUILTIN_TEMPLATES:
            src_dir = self.scaffolds_dir / tpl["slug"]
            manifest: list[str] = []
            if src_dir.exists():
                manifest = sorted(
                    p.relative_to(src_dir).as_posix() for p in src_dir.rglob("*") if p.is_file()
                )
            existing = await self.db.get("build_templates", tpl["id"])
            record = {
                "id": tpl["id"],
                "name": tpl["name"],
                "slug": tpl["slug"],
                "stack": tpl["stack"],
                "description": tpl["description"],
                "source_type": "builtin",
                "source_ref": tpl["slug"],
                "structure_manifest_json": json.dumps(manifest),
                "commands_json": json.dumps(tpl["commands"]),
                "conventions_prompt": tpl["conventions_prompt"],
                "created_at": str(existing["created_at"]) if existing else now,
                "updated_at": now,
            }
            await self.db.save("build_templates", record)

    async def list_templates(self) -> list[dict[str, Any]]:
        rows = await self.db.list("build_templates", order_by="name ASC")
        return [self._deserialize(r) for r in rows]

    async def get_template(self, id_or_slug: str) -> dict[str, Any] | None:
        row = await self.db.get("build_templates", id_or_slug)
        if row is None:
            row = await self.db.fetch_one(
                "SELECT * FROM build_templates WHERE slug = ?",
                (id_or_slug,),
            )
        return self._deserialize(row) if row else None

    async def register_template(
        self,
        data: dict[str, Any],
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        source_type = str(data.get("source_type", "local_dir")).lower()
        if source_type not in ("builtin", "local_dir", "git"):
            raise ValueError(f"Unsupported template source_type: {source_type!r}")
        source_ref = str(data["source_ref"]).strip()
        if source_type == "git":
            self._validate_git_url(source_ref)

        slug = str(data.get("slug") or data["name"]).strip().lower().replace(" ", "-")
        now = utc_now_iso()
        tpl_id = str(data.get("id") or f"tpl_{uuid.uuid4().hex[:10]}")
        record = {
            "id": tpl_id,
            "name": str(data["name"]).strip(),
            "slug": slug,
            "stack": str(data.get("stack", "custom")),
            "description": str(data.get("description", "")),
            "source_type": source_type,
            "source_ref": source_ref,
            "structure_manifest_json": json.dumps(data.get("structure_manifest", [])),
            "commands_json": json.dumps(data.get("commands", {})),
            "conventions_prompt": str(data.get("conventions_prompt", "")),
            "created_at": now,
            "updated_at": now,
        }
        await self.db.save("build_templates", record)
        await self.audit.record(
            action="template.register",
            actor=actor,
            target_type="build_template",
            target_id=tpl_id,
            details={"slug": slug, "source_type": source_type},
        )
        return self._deserialize(record)

    def _validate_git_url(self, url: str) -> str:
        cleaned = validate_http_url(url, allow_private=False)
        host = (urlparse(cleaned).hostname or "").lower()
        if not self.git_allowlist:
            raise UnsafeURLError(
                "Remote git templates are disabled (ORCHESTRATOR_TEMPLATE_GIT_ALLOWLIST is empty)"
            )
        if host not in self.git_allowlist:
            raise UnsafeURLError(
                f"Template git host {host!r} is not in ORCHESTRATOR_TEMPLATE_GIT_ALLOWLIST"
            )
        return cleaned

    async def apply_template(
        self,
        template_id_or_slug: str,
        project_id: str,
        file_manager: WorkspaceFileManager,
        *,
        variables: dict[str, str] | None = None,
        actor: Principal | str = "system",
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        tpl = await self.get_template(template_id_or_slug)
        if tpl is None:
            raise KeyError(f"Template not found: {template_id_or_slug}")
        proj = await self.db.get("projects", project_id)
        if proj is None:
            raise KeyError(f"Project not found: {project_id}")

        vars_map = {
            "project_name": str(proj["name"]),
            "project_slug": str(proj["slug"]),
            **(variables or {}),
        }

        created_files: list[str] = []
        tmp_dir: str | None = None
        try:
            if tpl["source_type"] == "builtin":
                src_root = self.scaffolds_dir / tpl["source_ref"]
            elif tpl["source_type"] == "local_dir":
                src_root = Path(tpl["source_ref"]).resolve()
            elif tpl["source_type"] == "git":
                git_url = self._validate_git_url(tpl["source_ref"])
                tmp_dir = tempfile.mkdtemp(prefix="orch-tpl-")
                proc = await asyncio.create_subprocess_exec(
                    "git", "clone", "--depth", "1", "--single-branch", git_url, tmp_dir,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, stderr = await asyncio.wait_for(proc.communicate(), timeout=60.0)
                if proc.returncode != 0:
                    raise RuntimeError(f"git clone failed: {stderr.decode(errors='replace')[:300]}")
                git_dir = Path(tmp_dir) / ".git"
                if git_dir.exists():
                    shutil.rmtree(git_dir)
                src_root = Path(tmp_dir)
            else:
                raise ValueError(f"Unsupported source_type: {tpl['source_type']}")

            if not src_root.exists():
                raise FileNotFoundError(f"Template source directory not found: {src_root}")

            for path in sorted(src_root.rglob("*")):
                if not path.is_file() or path.is_symlink():
                    continue
                rel = path.relative_to(src_root).as_posix()
                if rel.startswith(".git/"):
                    continue
                raw = path.read_bytes()
                try:
                    text = raw.decode("utf-8")
                    rendered = _substitute_vars(text, vars_map)
                    await file_manager.write_file(
                        project_id,
                        rel,
                        rendered,
                        created_by="template",
                        thread_id=thread_id,
                    )
                except UnicodeDecodeError:
                    await file_manager.save_bytes(
                        project_id,
                        rel,
                        raw,
                        created_by="template",
                        thread_id=thread_id,
                    )
                created_files.append(rel)
        finally:
            if tmp_dir and Path(tmp_dir).exists():
                shutil.rmtree(tmp_dir, ignore_errors=True)

        await self.db.execute(
            "UPDATE projects SET template_id = ?, updated_at = ? WHERE id = ?",
            (tpl["id"], utc_now_iso(), project_id),
        )
        await self.audit.record(
            action="template.apply",
            actor=actor,
            target_type="project",
            target_id=project_id,
            details={"template": tpl["slug"], "files_count": len(created_files)},
        )
        return {
            "template": tpl,
            "created_files": created_files,
            "commands": tpl["commands"],
            "conventions_prompt": tpl["conventions_prompt"],
        }

    @staticmethod
    def _deserialize(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "slug": row["slug"],
            "stack": row["stack"],
            "description": row.get("description", ""),
            "source_type": row.get("source_type", "builtin"),
            "source_ref": row.get("source_ref", ""),
            "structure_manifest": json.loads(row.get("structure_manifest_json") or "[]"),
            "commands": json.loads(row.get("commands_json") or "{}"),
            "conventions_prompt": row.get("conventions_prompt", ""),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
