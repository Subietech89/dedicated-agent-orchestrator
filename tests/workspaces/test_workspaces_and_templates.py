"""Tests for WorkspaceFileManager sandboxing, TemplateService scaffolds, agent tool loop, and true preemption/auto-resume."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.safety.ssrf import UnsafeURLError
from app.workspaces.files import WorkspaceSecurityError


@pytest.mark.asyncio
async def test_workspace_path_traversal_and_symlink_escape_rejected(
    app_client: tuple[Any, httpx.AsyncClient],
    tmp_path: Path,
) -> None:
    app, client = app_client
    await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})

    proj = (await client.post("/api/projects", json={"name": "Sandbox Test"})).json()
    pid = proj["id"]
    fm = app.state.container.workspace_files

    # Traversal and absolute path rejected via both service and API
    with pytest.raises(WorkspaceSecurityError):
        await fm.write_file(pid, "../escape.txt", "bad")
    with pytest.raises(WorkspaceSecurityError):
        await fm.read_file(pid, "/etc/passwd")
    assert (await client.get(f"/api/projects/{pid}/files/content?path=../../etc/passwd")).status_code == 403

    # Symlink escaping workspace root rejected
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")
    pdir = fm.ensure_project_dir(pid)
    link = pdir / "evil-link.txt"
    os.symlink(outside, link)
    with pytest.raises(WorkspaceSecurityError):
        await fm.read_file(pid, "evil-link.txt")


@pytest.mark.asyncio
async def test_builtin_templates_and_git_allowlist(
    app_client: tuple[Any, httpx.AsyncClient],
) -> None:
    app, client = app_client
    await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})

    tpls = (await client.get("/api/templates")).json()["items"]
    slugs = {t["slug"] for t in tpls}
    assert {"python-fastapi", "react-vite-ts", "fullstack-fastapi-react", "node-ts-api", "python-cli", "static-web"} <= slugs

    proj = (await client.post("/api/projects", json={"name": "Cool API", "template": "python-fastapi"})).json()
    pid = proj["id"]
    files = (await client.get(f"/api/projects/{pid}/files")).json()
    paths = [f["relative_path"] for f in files["items"]]
    assert "app/main.py" in paths
    assert "pyproject.toml" in paths

    main_py = (await client.get(f"/api/projects/{pid}/files/content?path=app/main.py")).json()["content"]
    assert "Cool API" in main_py
    assert "cool-api" in main_py

    # Apply second template explicitly
    app2 = await client.post(f"/api/projects/{pid}/apply-template", json={"template": "static-web"})
    assert app2.status_code == 200
    assert "index.html" in app2.json()["created_files"]

    # Remote git template blocked when allowlist empty
    bad_git = await client.post(
        "/api/templates",
        json={"name": "Evil Git", "source_type": "git", "source_ref": "https://github.com/example/repo.git"},
    )
    assert bad_git.status_code == 400
    with pytest.raises(UnsafeURLError):
        await app.state.container.templates.register_template(
            {"name": "Evil", "source_type": "git", "source_ref": "https://github.com/example/repo.git"}
        )


@pytest.mark.asyncio
async def test_workspace_agent_loop_continuity_and_true_preemption(
    app_client: tuple[Any, httpx.AsyncClient],
) -> None:
    app, client = app_client
    await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})

    # Register & activate Node 1
    await client.post(
        "/api/resources",
        json={"id": "node-1", "display_name": "Node 1", "provider_type": "localai", "base_url": "http://node1.mock:8080"},
    )
    await client.post("/api/resources/node-1/validate")
    await client.post("/api/resources/node-1/activate")

    # Queue a background job while in DAILY_SCHEDULE
    bg = await client.post("/api/jobs", json={"request_type": "home-ai-task", "workload_class": "background"})
    assert bg.status_code == 201
    assert bg.json()["state"] == "QUEUED"
    bg_id = bg.json()["id"]

    # Create project & thread
    proj = (await client.post("/api/projects", json={"name": "Builder App", "default_model": "local-coder-7b"})).json()
    pid = proj["id"]
    tid = (await client.get(f"/api/projects/{pid}/threads")).json()["items"][0]["id"]

    # Stub gateway response on step 0 to emit a fenced tool_call write_file, then final answer
    orig_chat = app.state.container.gateway.chat_completion
    calls = 0

    async def _tool_chat(payload: dict[str, Any], **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return (
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": '```tool_call\n{"name": "write_file", "arguments": {"path": "hello.py", "content": "print(42)\\n"}}\n```',
                            }
                        }
                    ]
                },
                {"resource_id": "node-1", "target_model": "local-coder-7b", "job_id": "j1"},
            )
        return (
            {"choices": [{"message": {"role": "assistant", "content": "Created hello.py for you!"}}]},
            {"resource_id": "node-1", "target_model": "local-coder-7b", "job_id": "j2"},
        )

    app.state.container.gateway.chat_completion = _tool_chat
    try:
        resp = await client.post(
            f"/api/projects/{pid}/threads/{tid}/chat",
            json={"message": "Create hello.py", "mode": "agent"},
        )
        assert resp.status_code == 200
        assert "hello.py" in resp.text
        assert "Created hello.py for you!" in resp.text
    finally:
        app.state.container.gateway.chat_completion = orig_chat

    # Background job was automatically preempted!
    bg_after = (await client.get(f"/api/jobs/{bg_id}")).json()
    assert bg_after["state"] == "PAUSED"
    assert bg_after["error_text"] == "preempted_by_project_mode"

    # File persisted & indexed; continuity summary updated
    file_data = (await client.get(f"/api/projects/{pid}/files/content?path=hello.py")).json()
    assert "print(42)" in file_data["content"]
    proj_after = (await client.get(f"/api/projects/{pid}")).json()
    assert "write_file" in proj_after["continuity_summary"]

    # When returning to DAILY_SCHEDULE, preempted background job auto-resumes to QUEUED!
    returned = await app.state.container.mode.check_auto_return()
    assert returned is not None and returned["current_mode"] == "DAILY_SCHEDULE"
    bg_resumed = (await client.get(f"/api/jobs/{bg_id}")).json()
    assert bg_resumed["state"] == "QUEUED"
    assert bg_resumed["error_text"] is None
