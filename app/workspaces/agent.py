"""Project Workspace manager and multi-turn agentic builder/ops runtime."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import uuid
from collections.abc import AsyncIterator
from typing import Any

from app.audit.service import AuditService
from app.database.sqlite import SQLitePersistenceBackend
from app.gateway.service import GatewayService
from app.media.service import MediaService
from app.modes.controller import ModeController
from app.ops.diagnostics import OpsDiagnosticsService
from app.ops.knowledge import KnowledgeService
from app.pipelines.personas import PersonaService
from app.pipelines.runner import PipelineRunner
from app.safety.redaction import get_redactor
from app.schemas import Principal, utc_now_iso
from app.templates.service import TemplateService
from app.workers.events import EventBus
from app.workspaces.files import WorkspaceFileManager, WorkspaceSecurityError

_TOOL_BLOCK_RE = re.compile(r"```tool_call\s*(\{.*?\})\s*```", re.DOTALL)


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug or f"project-{uuid.uuid4().hex[:6]}"


def _sse(event_type: str, payload: dict[str, Any]) -> str:
    return f"event: {event_type}\ndata: {json.dumps(payload, default=str)}\n\n"


def _extract_tool_call_from_text(content: str) -> dict[str, Any] | None:
    match = _TOOL_BLOCK_RE.search(content)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(1))
        if isinstance(parsed, dict) and parsed.get("name"):
            return {
                "name": str(parsed["name"]),
                "arguments": parsed.get("arguments", {}) if isinstance(parsed.get("arguments"), dict) else {},
            }
    except json.JSONDecodeError:
        return None
    return None


class WorkspaceAgentRuntime:
    """Manages projects, chat threads, streaming agent tool loops, and continuity updates."""

    def __init__(
        self,
        *,
        db: SQLitePersistenceBackend,
        files: WorkspaceFileManager,
        templates: TemplateService,
        gateway: GatewayService,
        media: MediaService,
        personas: PersonaService,
        pipelines: PipelineRunner,
        knowledge: KnowledgeService,
        ops: OpsDiagnosticsService,
        mode: ModeController,
        audit: AuditService,
        events: EventBus,
        enable_exec: bool = False,
        exec_allowlist: set[str] | None = None,
    ) -> None:
        self.db = db
        self.files = files
        self.templates = templates
        self.gateway = gateway
        self.media = media
        self.personas = personas
        self.pipelines = pipelines
        self.knowledge = knowledge
        self.ops = ops
        self.mode = mode
        self.audit = audit
        self.events = events
        self.enable_exec = enable_exec
        self.exec_allowlist = exec_allowlist or {"pytest", "python", "python3", "npm", "node", "ls", "cat"}

    # ── Projects CRUD ──

    async def create_project(
        self,
        data: dict[str, Any],
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        project_id = f"prj_{uuid.uuid4().hex[:10]}"
        name = str(data["name"]).strip()
        base_slug = _slugify(str(data.get("slug") or name))
        slug = base_slug
        if await self.db.fetch_one("SELECT id FROM projects WHERE slug = ?", (slug,)):
            slug = f"{base_slug}-{uuid.uuid4().hex[:4]}"
        pdir = self.files.ensure_project_dir(project_id)
        now = utc_now_iso()
        actor_name = actor.name if isinstance(actor, Principal) else actor

        record = {
            "id": project_id,
            "name": name,
            "slug": slug,
            "description": str(data.get("description", "")),
            "category": str(data.get("category", "coding")),
            "workspace_path": str(pdir),
            "template_id": None,
            "default_model": data.get("default_model") or None,
            "default_resource_id": data.get("default_resource_id") or None,
            "continuity_summary": f"Project '{name}' created. Ready to start building.",
            "last_active_at": now,
            "created_by": actor_name,
            "created_at": now,
            "updated_at": now,
        }
        await self.db.save("projects", record)

        # Optional immediate template scaffold
        template_ref = data.get("template_id") or data.get("template")
        if template_ref:
            await self.templates.apply_template(
                str(template_ref),
                project_id,
                self.files,
                actor=actor,
            )

        # Create initial default thread
        await self.create_thread(
            project_id,
            {"title": "Main Workspace", "persona": str(data.get("persona", "Builder")), "model": data.get("default_model")},
        )
        await self.audit.record(
            action="project.create",
            actor=actor,
            target_type="project",
            target_id=project_id,
            details={"name": name, "slug": slug, "template": template_ref},
        )
        await self.events.publish("project.created", {"project_id": project_id, "name": name})
        proj = await self.get_project(project_id)
        assert proj is not None
        return proj

    async def get_project(self, project_id: str) -> dict[str, Any] | None:
        row = await self.db.get("projects", project_id)
        if row is None:
            return None
        files_info = await self.files.list_files(project_id)
        threads = await self.list_threads(project_id)
        media_count_row = await self.db.fetch_one(
            "SELECT COUNT(*) AS cnt FROM media_jobs WHERE project_id = ?",
            (project_id,),
        )
        out = dict(row)
        out["file_count"] = files_info["total"]
        out["image_count"] = len(files_info["grouped"].get("image", []))
        out["video_count"] = len(files_info["grouped"].get("video", []))
        out["media_job_count"] = int(media_count_row["cnt"]) if media_count_row else 0
        out["thread_count"] = len(threads)
        return out

    async def list_projects(self) -> list[dict[str, Any]]:
        rows = await self.db.list("projects", order_by="last_active_at DESC")
        out: list[dict[str, Any]] = []
        for r in rows:
            p = await self.get_project(str(r["id"]))
            if p:
                out.append(p)
        return out

    async def update_project(
        self,
        project_id: str,
        updates: dict[str, Any],
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        row = await self.db.get("projects", project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        for key in ("name", "description", "category", "default_model", "default_resource_id", "continuity_summary"):
            if key in updates:
                row[key] = updates[key]
        row["updated_at"] = utc_now_iso()
        await self.db.save("projects", row)
        await self.audit.record(action="project.update", actor=actor, target_type="project", target_id=project_id)
        proj = await self.get_project(project_id)
        assert proj is not None
        return proj

    async def delete_project(self, project_id: str, *, actor: Principal | str = "system") -> bool:
        deleted = await self.db.delete("projects", project_id)
        if deleted:
            pdir = self.files.project_dir(project_id)
            if pdir.exists():
                shutil.rmtree(pdir, ignore_errors=True)
            await self.audit.record(action="project.delete", actor=actor, target_type="project", target_id=project_id)
        return deleted

    # ── Threads & Messages ──

    async def create_thread(self, project_id: str, data: dict[str, Any]) -> dict[str, Any]:
        if await self.db.get("projects", project_id) is None:
            raise KeyError(f"Project not found: {project_id}")
        tid = f"thr_{uuid.uuid4().hex[:10]}"
        now = utc_now_iso()
        record = {
            "id": tid,
            "project_id": project_id,
            "title": str(data.get("title") or "New Chat").strip(),
            "model": data.get("model") or None,
            "persona": str(data.get("persona") or "Builder"),
            "system_prompt": str(data.get("system_prompt") or ""),
            "created_at": now,
            "updated_at": now,
        }
        await self.db.save("chat_threads", record)
        return record

    async def list_threads(self, project_id: str) -> list[dict[str, Any]]:
        return await self.db.list(
            "chat_threads",
            filters={"project_id": project_id},
            order_by="updated_at DESC",
        )

    async def list_messages(self, thread_id: str) -> list[dict[str, Any]]:
        rows = await self.db.list(
            "chat_messages",
            filters={"thread_id": thread_id},
            order_by="created_at ASC",
        )
        return [
            {
                "id": r["id"],
                "thread_id": r["thread_id"],
                "project_id": r["project_id"],
                "role": r["role"],
                "content": r["content"],
                "tool_calls": json.loads(r.get("tool_calls_json") or "[]"),
                "tool_result": json.loads(r.get("tool_result_json") or "{}"),
                "attachments": json.loads(r.get("attachments_json") or "[]"),
                "model_used": r.get("model_used"),
                "resource_id": r.get("resource_id"),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    async def _save_message(
        self,
        *,
        thread_id: str,
        project_id: str,
        role: str,
        content: str,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_result: dict[str, Any] | None = None,
        attachments: list[str] | None = None,
        model_used: str | None = None,
        resource_id: str | None = None,
    ) -> dict[str, Any]:
        mid = f"msg_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        redacted_content = get_redactor().redact_text(content)
        record = {
            "id": mid,
            "thread_id": thread_id,
            "project_id": project_id,
            "role": role,
            "content": redacted_content,
            "tool_calls_json": json.dumps(get_redactor().redact_value(tool_calls or [])),
            "tool_result_json": json.dumps(get_redactor().redact_value(tool_result or {})),
            "attachments_json": json.dumps(attachments or []),
            "model_used": model_used,
            "resource_id": resource_id,
            "created_at": now,
        }
        await self.db.save("chat_messages", record)
        await self.db.execute("UPDATE chat_threads SET updated_at = ? WHERE id = ?", (now, thread_id))
        await self.db.execute("UPDATE projects SET last_active_at = ?, updated_at = ? WHERE id = ?", (now, now, project_id))
        return {
            "id": mid,
            "thread_id": thread_id,
            "project_id": project_id,
            "role": role,
            "content": redacted_content,
            "tool_calls": tool_calls or [],
            "tool_result": tool_result or {},
            "attachments": attachments or [],
            "model_used": model_used,
            "resource_id": resource_id,
            "created_at": now,
        }

    # ── Scoped Tool Execution ──

    async def execute_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        project_id: str,
        thread_id: str,
        actor: Principal | str,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
        """Execute a single workspace/ops/media tool. Returns (result, created_artifacts, proposal)."""
        created_artifacts: list[dict[str, Any]] = []
        proposal: dict[str, Any] | None = None

        if tool_name == "list_templates":
            res: dict[str, Any] = {"templates": await self.templates.list_templates()}
        elif tool_name == "apply_template":
            tpl_out = await self.templates.apply_template(
                str(args["template"]),
                project_id,
                self.files,
                actor=actor,
                thread_id=thread_id,
            )
            res = {"template": tpl_out["template"]["slug"], "created_files": tpl_out["created_files"], "commands": tpl_out["commands"]}
        elif tool_name == "list_files":
            files_out = await self.files.list_files(project_id)
            res = {"files": [f["relative_path"] for f in files_out["items"]], "total": files_out["total"]}
        elif tool_name == "read_file":
            res = await self.files.read_file(project_id, str(args["path"]))
        elif tool_name == "write_file":
            art = await self.files.write_file(
                project_id,
                str(args["path"]),
                str(args.get("content", "")),
                created_by="agent",
                thread_id=thread_id,
            )
            created_artifacts.append(art)
            res = {"written": art["relative_path"], "artifact_id": art["id"], "size_bytes": art["size_bytes"]}
        elif tool_name == "edit_file":
            art = await self.files.edit_file(
                project_id,
                str(args["path"]),
                str(args["old_text"]),
                str(args["new_text"]),
                created_by="agent",
                thread_id=thread_id,
            )
            created_artifacts.append(art)
            res = {"edited": art["relative_path"], "artifact_id": art["id"]}
        elif tool_name == "delete_file":
            deleted = await self.files.delete_file(project_id, str(args["path"]))
            res = {"deleted": deleted, "path": str(args["path"])}
        elif tool_name == "run_command":
            res = await self._run_sandboxed_command(project_id, str(args["command"]))
        elif tool_name == "generate_image":
            out = await self.media.generate(
                media_type="image",
                prompt=str(args["prompt"]),
                negative_prompt=str(args.get("negative_prompt", "")),
                model=args.get("model"),
                project_id=project_id,
                thread_id=thread_id,
                actor=actor,
            )
            created_artifacts.extend(out["artifacts"])
            res = {"media_id": out["id"], "status": out["status"], "artifact_ids": out["output_artifact_ids"]}
        elif tool_name == "generate_video":
            out = await self.media.generate(
                media_type="video",
                prompt=str(args["prompt"]),
                negative_prompt=str(args.get("negative_prompt", "")),
                model=args.get("model"),
                project_id=project_id,
                thread_id=thread_id,
                actor=actor,
            )
            created_artifacts.extend(out["artifacts"])
            res = {"media_id": out["id"], "status": out["status"], "artifact_ids": out["output_artifact_ids"]}
        elif tool_name == "run_pipeline":
            pipe = await self.pipelines.create_pipeline(
                {
                    "name": str(args.get("name", f"Pipeline {project_id}")),
                    "brief": str(args.get("brief", "")),
                    "workspace": project_id,
                    "model": args.get("model"),
                },
                actor=actor,
                auto_start=True,
            )
            res = {"pipeline_id": pipe["id"], "state": pipe["state"]}
        elif tool_name == "ops_list_containers":
            res = await self.ops.list_containers()
        elif tool_name == "ops_inspect_container":
            res = await self.ops.inspect_container(str(args["container_id"]))
        elif tool_name == "ops_container_logs":
            res = await self.ops.container_logs(str(args["container_id"]), tail=int(args.get("tail", 100)))
        elif tool_name == "ops_check_service_health":
            res = await self.ops.check_service_health(str(args["url"]))
        elif tool_name == "ops_propose_action":
            proposal = await self.ops.propose_action(
                action_type=str(args.get("action_type", "restart_container")),
                target=str(args["target"]),
                impact_summary=str(args["impact_summary"]),
                command_preview=str(args.get("command_preview", "")),
                rollback_note=str(args.get("rollback_note", "")),
                project_id=project_id,
                thread_id=thread_id,
            )
            res = {"proposal_id": proposal["id"], "status": proposal["status"]}
        elif tool_name == "knowledge_search":
            res = {"entries": await self.knowledge.search(str(args.get("query", "")))}
        elif tool_name == "knowledge_save":
            entry = await self.knowledge.save_entry(
                {
                    "category": str(args.get("category", "runbook")),
                    "title": str(args["title"]),
                    "content": str(args["content"]),
                    "tags": list(args.get("tags", [])),
                    "project_id": project_id,
                },
                actor=actor,
            )
            res = {"knowledge_id": entry["id"], "title": entry["title"]}
        else:
            res = {"error": f"Unknown tool: {tool_name}"}

        return get_redactor().redact_value(res), created_artifacts, proposal

    async def _run_sandboxed_command(self, project_id: str, command: str) -> dict[str, Any]:
        if not self.enable_exec:
            return {
                "executed": False,
                "error": "Workspace command execution is disabled (set ORCHESTRATOR_ENABLE_WORKSPACE_EXEC=true to enable).",
            }
        parts = shlex.split(command)
        if not parts:
            return {"executed": False, "error": "Empty command"}
        binary = parts[0].lower()
        if binary not in self.exec_allowlist:
            return {
                "executed": False,
                "error": f"Command '{binary}' is not in ORCHESTRATOR_WORKSPACE_EXEC_ALLOWLIST.",
            }
        cwd = self.files.ensure_project_dir(project_id)
        safe_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(cwd),
            "PYTHONUNBUFFERED": "1",
        }
        proc = await asyncio.create_subprocess_exec(
            *parts,
            cwd=str(cwd),
            env=safe_env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30.0)
        except TimeoutError:
            proc.kill()
            return {"executed": True, "exit_code": -1, "error": "Command timed out after 30s"}
        return {
            "executed": True,
            "exit_code": proc.returncode,
            "stdout": get_redactor().redact_text(stdout.decode(errors="replace")[:4000]),
            "stderr": get_redactor().redact_text(stderr.decode(errors="replace")[:2000]),
        }

    # ── Streaming Chat Turn ──

    async def stream_chat_turn(
        self,
        *,
        project_id: str,
        thread_id: str,
        user_message: str,
        mode: str = "agent",  # chat | agent | image | video
        model: str | None = None,
        persona_name: str | None = None,
        actor: Principal | str = "user",
    ) -> AsyncIterator[str]:
        proj = await self.db.get("projects", project_id)
        thread = await self.db.get("chat_threads", thread_id)
        if proj is None or thread is None:
            yield _sse("error", {"message": "Project or thread not found"})
            return

        # Automatically enter PROJECT_MODE & preempt Home AI background queue
        mode_state = await self.mode.record_project_activity(
            enter_project_mode=True,
            actor=actor,
            reason=f"workspace active: {proj['name']}",
        )
        yield _sse("mode", mode_state)

        user_msg = await self._save_message(
            thread_id=thread_id,
            project_id=project_id,
            role="user",
            content=user_message,
        )
        yield _sse("user_message", user_msg)

        # Direct image/video mode shortcut
        if mode in ("image", "video"):
            yield _sse("status", {"message": f"Generating {mode} (acquiring GPU slot)..."})
            try:
                out = await self.media.generate(
                    media_type=mode,
                    prompt=user_message,
                    model=model,
                    project_id=project_id,
                    thread_id=thread_id,
                    actor=actor,
                )
                for art in out["artifacts"]:
                    yield _sse("artifact", art)
                assistant = await self._save_message(
                    thread_id=thread_id,
                    project_id=project_id,
                    role="assistant",
                    content=f"Generated {mode} asset ({len(out['output_artifact_ids'])} file(s) saved to workspace).",
                    attachments=out["output_artifact_ids"],
                    resource_id=out["resource_id"],
                )
                await self._update_continuity(project_id, f"Generated {mode}: {user_message[:120]}")
                yield _sse("assistant_message", assistant)
                yield _sse("done", {"message_id": assistant["id"]})
            except Exception as exc:
                yield _sse("error", {"message": get_redactor().redact_text(str(exc))})
            return

        # Resolve model
        chosen_model = model or thread.get("model") or proj.get("default_model")
        if not chosen_model:
            avail = await self.gateway.models.list_available_models()
            chosen_model = avail[0]["id"] if avail else ""
        if not chosen_model:
            yield _sse("error", {"message": "No healthy AI models available. Add & validate a resource first."})
            return

        # Build context prompt
        resolved_persona_name = persona_name or str(thread.get("persona") or "Builder")
        persona = await self.personas.get_persona(resolved_persona_name)
        system_prompt = await self._build_system_prompt(proj, thread, persona, user_message, mode=mode)
        history = await self.list_messages(thread_id)
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for h in history[-16:]:
            if h["role"] in ("user", "assistant"):
                messages.append({"role": h["role"], "content": h["content"]})

        max_loops = 6 if mode == "agent" else 1
        final_text = ""
        used_resource = ""
        last_attachments: list[str] = []
        actions_taken: list[str] = []

        try:
            for _step in range(max_loops):
                response, meta = await self.gateway.chat_completion(
                    {"model": chosen_model, "messages": messages, "stream": False},
                    actor=actor,
                    workspace=project_id,
                    workload_class="project",
                    priority=90,
                )
                used_resource = meta["resource_id"]
                msg_obj = response.get("choices", [{}])[0].get("message", {})
                content = str(msg_obj.get("content") or "")
                native_calls = msg_obj.get("tool_calls") or []

                parsed_call: dict[str, Any] | None = None
                if native_calls and isinstance(native_calls, list):
                    fn = native_calls[0].get("function", {})
                    try:
                        args_obj = json.loads(fn.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        args_obj = {}
                    parsed_call = {"name": str(fn.get("name", "")), "arguments": args_obj}
                elif mode == "agent":
                    parsed_call = _extract_tool_call_from_text(content)

                if parsed_call and mode == "agent":
                    tname = parsed_call["name"]
                    targs = parsed_call["arguments"]
                    yield _sse("tool_start", {"name": tname, "arguments": targs})
                    try:
                        tres, arts, proposal = await self.execute_tool(
                            tname,
                            targs,
                            project_id=project_id,
                            thread_id=thread_id,
                            actor=actor,
                        )
                    except (WorkspaceSecurityError, Exception) as exc:
                        tres, arts, proposal = {"error": get_redactor().redact_text(str(exc))}, [], None

                    for art in arts:
                        last_attachments.append(art["id"])
                        yield _sse("artifact", art)
                    if proposal:
                        yield _sse("proposal", proposal)
                    actions_taken.append(tname)
                    await self._save_message(
                        thread_id=thread_id,
                        project_id=project_id,
                        role="tool",
                        content=json.dumps(tres, default=str)[:4000],
                        tool_calls=[parsed_call],
                        tool_result=tres,
                        attachments=[a["id"] for a in arts],
                        model_used=chosen_model,
                        resource_id=used_resource,
                    )
                    yield _sse("tool_result", {"name": tname, "result": tres})
                    messages.append({"role": "assistant", "content": content or f"Called {tname}"})
                    messages.append({"role": "user", "content": f"Tool '{tname}' result: {json.dumps(tres, default=str)[:3000]}"})
                    continue

                final_text = content
                break

            if not final_text:
                final_text = f"Completed actions: {', '.join(actions_taken) or 'done'}."

            yield _sse("token", {"text": final_text})
            assistant = await self._save_message(
                thread_id=thread_id,
                project_id=project_id,
                role="assistant",
                content=final_text,
                attachments=last_attachments,
                model_used=chosen_model,
                resource_id=used_resource,
            )
            summary_note = f"Last turn ({resolved_persona_name}): {user_message[:90]}"
            if actions_taken:
                summary_note += f" | Tools: {', '.join(actions_taken)}"
            await self._update_continuity(project_id, summary_note)
            yield _sse("assistant_message", assistant)
            yield _sse("done", {"message_id": assistant["id"], "resource_id": used_resource})
        except Exception as exc:
            yield _sse("error", {"message": get_redactor().redact_text(str(exc))})

    async def _build_system_prompt(
        self,
        proj: dict[str, Any],
        thread: dict[str, Any],
        persona: dict[str, Any] | None,
        user_message: str,
        *,
        mode: str,
    ) -> str:
        parts = [
            persona["system_prompt"] if persona else "You are a helpful local AI assistant.",
            f"Active Project: {proj['name']} ({proj['slug']})\nDescription: {proj.get('description', '')}",
        ]
        if proj.get("template_id"):
            tpl = await self.templates.get_template(str(proj["template_id"]))
            if tpl:
                parts.append(
                    f"Build Template: {tpl['slug']}\nConventions: {tpl['conventions_prompt']}\n"
                    f"Commands: {json.dumps(tpl['commands'])}"
                )
        files_info = await self.files.list_files(str(proj["id"]))
        if files_info["items"]:
            names = ", ".join(f["relative_path"] for f in files_info["items"][:40])
            parts.append(f"Workspace Files ({files_info['total']}): {names}")
        # Inject relevant Brain Memory entries
        notes = await self.knowledge.search(user_message[:60], limit=4)
        if not notes:
            notes = await self.knowledge.list_entries(limit=3)
        if notes:
            digest = "\n".join(f"- [{n['category']}] {n['title']}: {n['content'][:220]}" for n in notes)
            parts.append(f"Homelab Brain Memory:\n{digest}")
        if mode == "agent":
            parts.append(
                "To call a tool, respond with a fenced block:\n"
                "```tool_call\n{\"name\": \"write_file\", \"arguments\": {\"path\": \"...\", \"content\": \"...\"}}\n```"
            )
        return "\n\n".join(parts)

    async def _update_continuity(self, project_id: str, note: str) -> None:
        now = utc_now_iso()
        await self.db.execute(
            "UPDATE projects SET continuity_summary = ?, last_active_at = ?, updated_at = ? WHERE id = ?",
            (get_redactor().redact_text(note)[:500], now, now, project_id),
        )
