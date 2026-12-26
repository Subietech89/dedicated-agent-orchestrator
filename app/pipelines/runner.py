"""Sequential multi-agent pipeline runner with durable handoffs & continuity summaries (Section 15)."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any

from app.audit.service import AuditService
from app.callbacks.base import CallbackProvider
from app.database.sqlite import SQLitePersistenceBackend
from app.gateway.service import GatewayService
from app.logging import pipeline_id_var
from app.modes.controller import ModeController
from app.pipelines.personas import PersonaService
from app.safety.redaction import get_redactor
from app.schemas import PipelineState, Principal, utc_now_iso, validate_pipeline_transition
from app.workers.events import EventBus

logger = logging.getLogger(__name__)


def _parse_handoff_output(raw_text: str, step_name: str) -> dict[str, Any]:
    """Parse structured JSON handoff if returned by model; otherwise wrap gracefully."""
    text = raw_text.strip()
    candidate = text
    if "```json" in candidate:
        try:
            candidate = candidate.split("```json", 1)[1].split("```", 1)[0].strip()
        except IndexError:
            pass
    elif candidate.startswith("```") and candidate.endswith("```"):
        candidate = candidate.strip("`").strip()

    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict) and "handoff_report" in parsed:
            return {
                "what_changed": str(parsed.get("what_changed", "")),
                "files_changed": list(parsed.get("files_changed", [])),
                "handoff_report": str(parsed.get("handoff_report", text)),
                "pass_fail": str(parsed.get("pass_fail", "PASS")).upper(),
                "open_issues": list(parsed.get("open_issues", [])),
                "recommended_next_action": str(parsed.get("recommended_next_action", "")),
                "metadata": parsed.get("metadata", {}) if isinstance(parsed.get("metadata"), dict) else {},
            }
    except Exception:
        pass

    return {
        "what_changed": f"Completed {step_name} output",
        "files_changed": [],
        "handoff_report": text,
        "pass_fail": "PASS",
        "open_issues": [],
        "recommended_next_action": "Review output and proceed.",
        "metadata": {"structured_parse": False},
    }


class PipelineRunner:
    """Executes sequential baton-pass pipelines through the Orchestrator Gateway."""

    def __init__(
        self,
        db: SQLitePersistenceBackend,
        gateway: GatewayService,
        personas: PersonaService,
        mode: ModeController,
        audit: AuditService,
        events: EventBus,
        *,
        callbacks: CallbackProvider | None = None,
    ) -> None:
        self.db = db
        self.gateway = gateway
        self.personas = personas
        self.mode = mode
        self.audit = audit
        self.events = events
        self.callbacks = callbacks
        self._active_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}

    async def recover_on_startup(self) -> int:
        """Pause orphaned RUNNING pipelines on restart so state is never corrupted or lost."""
        running = await self.db.fetch_all(
            "SELECT * FROM pipelines WHERE state = ?",
            (PipelineState.RUNNING.value,),
        )
        now = utc_now_iso()
        for row in running:
            await self.db.execute(
                "UPDATE pipelines SET state = ?, error_text = ?, updated_at = ? WHERE id = ?",
                (
                    PipelineState.PAUSED.value,
                    "Interrupted by restart; resume to continue from last durable step.",
                    now,
                    row["id"],
                ),
            )
            await self.db.execute(
                "UPDATE pipeline_steps SET state = ?, updated_at = ? WHERE pipeline_id = ? AND state = ?",
                (PipelineState.PAUSED.value, now, row["id"], PipelineState.RUNNING.value),
            )
            await self.audit.record(
                action="pipeline.recovered_after_restart",
                actor="system",
                target_type="pipeline",
                target_id=str(row["id"]),
            )
        return len(running)

    async def create_pipeline(
        self,
        data: dict[str, Any],
        *,
        actor: Principal | str = "system",
        auto_start: bool = True,
    ) -> dict[str, Any]:
        pipeline_id = f"pip_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        workspace = str(data.get("workspace", "[Home]")).strip() or "[Home]"
        steps_input = data.get("steps") or [
            {"name": "Architect", "persona": "Architect"},
            {"name": "Coder", "persona": "Coder"},
            {"name": "Reviewer", "persona": "Reviewer"},
            {"name": "Tester", "persona": "Tester"},
        ]
        default_model = data.get("model")
        actor_name = actor.name if isinstance(actor, Principal) else actor

        raw_callback = data.get("callback_url")
        callback_url: str | None = None
        if raw_callback is not None and str(raw_callback).strip():
            candidate = str(raw_callback).strip()
            if self.callbacks is not None:
                callback_url = self.callbacks.validate_destination(candidate)
            else:
                callback_url = candidate

        record = {
            "id": pipeline_id,
            "name": str(data["name"]).strip(),
            "brief": get_redactor().redact_text(str(data.get("brief", ""))),
            "workspace": workspace,
            "state": PipelineState.QUEUED.value if auto_start else PipelineState.DRAFT.value,
            "priority": int(data.get("priority", 80)),
            "current_step_index": 0,
            "total_steps": len(steps_input),
            "allow_cloud": 1 if data.get("allow_cloud", False) else 0,
            "callback_url": callback_url,
            "summary": None,
            "error_text": None,
            "metadata_json": json.dumps(get_redactor().redact_value(data.get("metadata", {}))),
            "created_by": actor_name,
            "created_at": now,
            "started_at": None,
            "completed_at": None,
            "updated_at": now,
        }
        await self.db.save("pipelines", record)

        for idx, step in enumerate(steps_input):
            persona_ref = step.get("persona") or step.get("persona_id") or step.get("name")
            persona = await self.personas.get_persona(str(persona_ref)) if persona_ref else None
            await self.db.save(
                "pipeline_steps",
                {
                    "id": f"stp_{uuid.uuid4().hex[:12]}",
                    "pipeline_id": pipeline_id,
                    "step_index": idx,
                    "name": str(step.get("name") or (persona["name"] if persona else f"Step {idx + 1}")),
                    "persona_id": persona["id"] if persona else None,
                    "model_preference": step.get("model") or step.get("model_preference") or (persona["default_model"] if persona else None) or default_model,
                    "prompt_template": str(step.get("prompt_template", "")),
                    "requires_human_approval": 1 if step.get("requires_human_approval", False) else 0,
                    "allow_skip_on_fail": 1 if step.get("allow_skip_on_fail", False) else 0,
                    "timeout_seconds": float(step.get("timeout_seconds", persona["timeout_seconds"] if persona else 120.0)),
                    "max_retries": max(0, int(step.get("max_retries", 1))),
                    "retry_count": 0,
                    "state": PipelineState.QUEUED.value,
                    "selected_resource_id": None,
                    "output_text": None,
                    "error_text": None,
                    "started_at": None,
                    "completed_at": None,
                    "updated_at": now,
                },
            )

        await self.audit.record(
            action="pipeline.create",
            actor=actor,
            target_type="pipeline",
            target_id=pipeline_id,
            details={"name": record["name"], "workspace": workspace, "steps": len(steps_input)},
        )
        full = await self.get_pipeline(pipeline_id)
        assert full is not None
        await self.events.publish("pipeline.created", {"pipeline_id": pipeline_id, "name": record["name"], "workspace": workspace})

        if auto_start:
            # Entering a project pipeline activates PROJECT_MODE (Section 16.2).
            await self.mode.record_project_activity(
                enter_project_mode=True,
                actor=actor,
                reason=f"pipeline started: {record['name']}",
            )
            self._schedule_run(pipeline_id)
        return full

    def _schedule_run(self, pipeline_id: str) -> None:
        existing = self._active_tasks.get(pipeline_id)
        if existing is not None and not existing.done():
            return
        task = asyncio.create_task(self.run_pipeline(pipeline_id), name=f"pipeline-{pipeline_id}")
        self._active_tasks[pipeline_id] = task

    async def wait_for_pipeline(self, pipeline_id: str, timeout: float = 30.0) -> dict[str, Any]:
        task = self._active_tasks.get(pipeline_id)
        if task is not None and not task.done():
            await asyncio.wait_for(task, timeout=timeout)
        result = await self.get_pipeline(pipeline_id)
        if result is None:
            raise KeyError(f"Pipeline not found: {pipeline_id}")
        return result

    async def run_pipeline(self, pipeline_id: str) -> dict[str, Any]:
        """Execute remaining steps sequentially, persisting state & handoffs at every baton pass."""
        token = pipeline_id_var.set(pipeline_id)
        try:
            pipe = await self.db.get("pipelines", pipeline_id)
            if pipe is None:
                raise KeyError(f"Pipeline not found: {pipeline_id}")
            if str(pipe["state"]) in (PipelineState.CANCELED.value, PipelineState.SUCCEEDED.value):
                res = await self.get_pipeline(pipeline_id)
                assert res is not None
                return res

            await self.db.execute(
                "UPDATE pipelines SET state = ?, started_at = COALESCE(started_at, ?), error_text = NULL, updated_at = ? WHERE id = ?",
                (PipelineState.RUNNING.value, utc_now_iso(), utc_now_iso(), pipeline_id),
            )
            await self.events.publish("pipeline.running", {"pipeline_id": pipeline_id})

            steps = await self.db.fetch_all(
                "SELECT * FROM pipeline_steps WHERE pipeline_id = ? ORDER BY step_index ASC",
                (pipeline_id,),
            )
            for step in steps:
                # Re-check external pause/cancel before each step
                fresh_pipe = await self.db.get("pipelines", pipeline_id)
                if fresh_pipe is None or str(fresh_pipe["state"]) in (
                    PipelineState.PAUSED.value,
                    PipelineState.CANCELED.value,
                ):
                    break

                if str(step["state"]) == PipelineState.SUCCEEDED.value:
                    continue

                if str(step["state"]) == PipelineState.WAITING.value:
                    await self.db.execute(
                        "UPDATE pipelines SET state = ?, updated_at = ? WHERE id = ?",
                        (PipelineState.WAITING.value, utc_now_iso(), pipeline_id),
                    )
                    break

                step_idx = int(step["step_index"])
                await self.db.execute(
                    "UPDATE pipelines SET current_step_index = ?, updated_at = ? WHERE id = ?",
                    (step_idx, utc_now_iso(), pipeline_id),
                )
                await self.db.execute(
                    "UPDATE pipeline_steps SET state = ?, started_at = ?, error_text = NULL, updated_at = ? WHERE id = ?",
                    (PipelineState.RUNNING.value, utc_now_iso(), utc_now_iso(), step["id"]),
                )

                persona = (
                    await self.personas.get_persona(str(step["persona_id"]))
                    if step.get("persona_id")
                    else None
                )
                prior_handoffs = await self.list_handoffs(pipeline_id)
                messages = self._build_step_messages(pipe, step, persona, prior_handoffs)
                model_name = step.get("model_preference") or (persona["default_model"] if persona else None)
                if not model_name:
                    avail = await self.gateway.models.list_available_models()
                    model_name = avail[0]["id"] if avail else ""

                try:
                    response, meta = await self.gateway.chat_completion(
                        {"model": model_name, "messages": messages, "stream": False},
                        actor=f"pipeline:{pipeline_id}",
                        workspace=str(pipe["workspace"]),
                        workload_class="project",
                        priority=int(pipe["priority"]),
                        request_timeout_seconds=float(step["timeout_seconds"]),
                        workspace_allow_cloud=bool(pipe.get("allow_cloud", 0)),
                        request_allow_cloud=bool(pipe.get("allow_cloud", 0)),
                    )
                    content = (
                        response.get("choices", [{}])[0]
                        .get("message", {})
                        .get("content", "")
                    )
                    parsed = _parse_handoff_output(str(content), str(step["name"]))
                    passed = parsed["pass_fail"] != "FAIL"

                    await self.post_handoff(
                        pipeline_id=pipeline_id,
                        step_id=str(step["id"]),
                        step_index=step_idx,
                        author=str(persona["name"] if persona else step["name"]),
                        what_changed=parsed["what_changed"],
                        files_changed=parsed["files_changed"],
                        handoff_report=parsed["handoff_report"],
                        pass_fail=parsed["pass_fail"],
                        open_issues=parsed["open_issues"],
                        recommended_next_action=parsed["recommended_next_action"],
                        metadata={
                            **parsed["metadata"],
                            "resource_id": meta["resource_id"],
                            "model": meta["target_model"],
                        },
                    )

                    if not passed and not bool(step.get("allow_skip_on_fail", 0)):
                        err = f"Step '{step['name']}' reported FAIL"
                        await self.db.execute(
                            "UPDATE pipeline_steps SET state = ?, selected_resource_id = ?, output_text = ?, error_text = ?, completed_at = ?, updated_at = ? WHERE id = ?",
                            (
                                PipelineState.FAILED.value,
                                meta["resource_id"],
                                get_redactor().redact_text(str(content)),
                                err,
                                utc_now_iso(),
                                utc_now_iso(),
                                step["id"],
                            ),
                        )
                        await self._mark_pipeline_failed(pipeline_id, err)
                        break

                    next_step_state = (
                        PipelineState.WAITING
                        if bool(step.get("requires_human_approval", 0))
                        else PipelineState.SUCCEEDED
                    )
                    await self.db.execute(
                        "UPDATE pipeline_steps SET state = ?, selected_resource_id = ?, output_text = ?, completed_at = ?, updated_at = ? WHERE id = ?",
                        (
                            next_step_state.value,
                            meta["resource_id"],
                            get_redactor().redact_text(str(content)),
                            utc_now_iso() if next_step_state == PipelineState.SUCCEEDED else None,
                            utc_now_iso(),
                            step["id"],
                        ),
                    )
                    await self.events.publish(
                        "pipeline.step_completed",
                        {
                            "pipeline_id": pipeline_id,
                            "step_index": step_idx,
                            "step_name": step["name"],
                            "state": next_step_state.value,
                            "resource_id": meta["resource_id"],
                        },
                    )
                    if next_step_state == PipelineState.WAITING:
                        await self.db.execute(
                            "UPDATE pipelines SET state = ?, updated_at = ? WHERE id = ?",
                            (PipelineState.WAITING.value, utc_now_iso(), pipeline_id),
                        )
                        break

                except Exception as exc:
                    err = get_redactor().redact_text(str(exc))
                    await self.db.execute(
                        "UPDATE pipeline_steps SET state = ?, error_text = ?, completed_at = ?, updated_at = ? WHERE id = ?",
                        (PipelineState.FAILED.value, err, utc_now_iso(), utc_now_iso(), step["id"]),
                    )
                    if not bool(step.get("allow_skip_on_fail", 0)):
                        await self._mark_pipeline_failed(pipeline_id, f"Step '{step['name']}' failed: {err}")
                        break

            # If all steps succeeded, finalize pipeline & build "Where We Left Off" summary
            updated_steps = await self.db.fetch_all(
                "SELECT state FROM pipeline_steps WHERE pipeline_id = ? ORDER BY step_index ASC",
                (pipeline_id,),
            )
            if updated_steps and all(s["state"] == PipelineState.SUCCEEDED.value for s in updated_steps):
                summary = await self.build_summary(pipeline_id)
                now = utc_now_iso()
                await self.db.execute(
                    "UPDATE pipelines SET state = ?, summary = ?, completed_at = ?, updated_at = ? WHERE id = ?",
                    (PipelineState.SUCCEEDED.value, summary["text"], now, now, pipeline_id),
                )
                await self.events.publish("pipeline.succeeded", {"pipeline_id": pipeline_id, "summary": summary["text"]})
                succeeded_pipe = await self.get_pipeline(pipeline_id)
                if succeeded_pipe is not None:
                    await self._dispatch_callback(succeeded_pipe, PipelineState.SUCCEEDED)

            final = await self.get_pipeline(pipeline_id)
            assert final is not None
            return final
        finally:
            pipeline_id_var.reset(token)

    async def _mark_pipeline_failed(self, pipeline_id: str, error_text: str) -> None:
        now = utc_now_iso()
        summary = await self.build_summary(pipeline_id)
        await self.db.execute(
            "UPDATE pipelines SET state = ?, error_text = ?, summary = ?, completed_at = ?, updated_at = ? WHERE id = ?",
            (PipelineState.FAILED.value, error_text, summary["text"], now, now, pipeline_id),
        )
        await self.events.publish("pipeline.failed", {"pipeline_id": pipeline_id, "error": error_text})
        failed_pipe = await self.get_pipeline(pipeline_id)
        if failed_pipe is not None:
            await self._dispatch_callback(failed_pipe, PipelineState.FAILED)

    async def _dispatch_callback(self, pipe: dict[str, Any], target_state: PipelineState) -> None:
        callback_url = pipe.get("callback_url")
        if not callback_url or self.callbacks is None:
            return
        event_type = f"pipeline.{target_state.value.lower()}"
        payload = {
            "event": event_type,
            "pipeline_id": pipe["id"],
            "name": pipe.get("name"),
            "workspace": pipe.get("workspace"),
            "state": pipe["state"],
            "summary": pipe.get("summary"),
            "error_text": pipe.get("error_text"),
            "completed_at": pipe.get("completed_at"),
            "total_steps": pipe.get("total_steps"),
        }
        try:
            await self.callbacks.send_result(
                str(callback_url),
                payload,
                idempotency_key=f"pipeline:{pipe['id']}:{target_state.value.lower()}",
                target_type="pipeline",
                target_id=str(pipe["id"]),
                event_type=event_type,
            )
        except Exception as exc:
            logger.warning("Failed to dispatch callback for pipeline %s: %s", pipe["id"], exc)

    def _build_step_messages(
        self,
        pipe: dict[str, Any],
        step: dict[str, Any],
        persona: dict[str, Any] | None,
        prior_handoffs: list[dict[str, Any]],
    ) -> list[dict[str, str]]:
        sys_prompt = persona["system_prompt"] if persona else f"You are executing pipeline step '{step['name']}'."
        handoff_digest = "\n\n".join(
            f"[{h['author']} | {h['pass_fail']}] {h['handoff_report']}\n"
            f"Files: {', '.join(h['files_changed']) or 'none'}\n"
            f"Next: {h['recommended_next_action']}"
            for h in prior_handoffs
        ) or "None yet — you are the first step."

        user_prompt = (
            f"Workspace: {pipe['workspace']}\n"
            f"Pipeline: {pipe['name']}\n"
            f"Project Brief:\n{pipe['brief']}\n\n"
            f"Prior Handoffs:\n{handoff_digest}\n\n"
            f"Step Instructions:\n{step.get('prompt_template') or 'Complete your role and emit a JSON handoff_report.'}"
        )
        return [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ]

    async def post_handoff(
        self,
        *,
        pipeline_id: str,
        handoff_report: str,
        author: str = "agent",
        step_id: str | None = None,
        step_index: int | None = None,
        what_changed: str = "",
        files_changed: list[str] | None = None,
        pass_fail: str = "INFO",
        open_issues: list[str] | None = None,
        recommended_next_action: str = "",
        metadata: dict[str, Any] | None = None,
        actor: Principal | str | None = None,
    ) -> dict[str, Any]:
        pipe = await self.db.get("pipelines", pipeline_id)
        if pipe is None:
            raise KeyError(f"Pipeline not found: {pipeline_id}")
        redactor = get_redactor()
        handoff_id = f"hnd_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        record = {
            "id": handoff_id,
            "pipeline_id": pipeline_id,
            "step_id": step_id,
            "step_index": step_index,
            "author": author,
            "workspace": str(pipe["workspace"]),
            "what_changed": redactor.redact_text(what_changed),
            "files_changed_json": json.dumps(redactor.redact_value(files_changed or [])),
            "handoff_report": redactor.redact_text(handoff_report),
            "pass_fail": pass_fail.upper(),
            "open_issues_json": json.dumps(redactor.redact_value(open_issues or [])),
            "recommended_next_action": redactor.redact_text(recommended_next_action),
            "metadata_json": json.dumps(redactor.redact_value(metadata or {})),
            "created_at": now,
        }
        await self.db.save("handoffs", record)
        result = self._deserialize_handoff(record)
        await self.audit.record(
            action="handoff.post",
            actor=actor or author,
            target_type="handoff",
            target_id=handoff_id,
            details={"pipeline_id": pipeline_id, "pass_fail": result["pass_fail"]},
        )
        await self.events.publish("handoff.posted", result)
        return result

    async def list_handoffs(self, pipeline_id: str | None = None, *, limit: int = 100) -> list[dict[str, Any]]:
        filters = {"pipeline_id": pipeline_id} if pipeline_id else None
        rows = await self.db.list(
            "handoffs",
            filters=filters,
            order_by="created_at ASC" if pipeline_id else "created_at DESC",
            limit=limit,
        )
        return [self._deserialize_handoff(r) for r in rows]

    async def pause_pipeline(self, pipeline_id: str, *, actor: Principal | str = "system") -> dict[str, Any]:
        row = await self.db.get("pipelines", pipeline_id)
        if row is None:
            raise KeyError(f"Pipeline not found: {pipeline_id}")
        validate_pipeline_transition(PipelineState(str(row["state"])), PipelineState.PAUSED)
        await self.db.execute(
            "UPDATE pipelines SET state = ?, updated_at = ? WHERE id = ?",
            (PipelineState.PAUSED.value, utc_now_iso(), pipeline_id),
        )
        await self.audit.record(action="pipeline.pause", actor=actor, target_type="pipeline", target_id=pipeline_id)
        await self.events.publish("pipeline.paused", {"pipeline_id": pipeline_id})
        full = await self.get_pipeline(pipeline_id)
        assert full is not None
        return full

    async def resume_pipeline(self, pipeline_id: str, *, actor: Principal | str = "system") -> dict[str, Any]:
        row = await self.db.get("pipelines", pipeline_id)
        if row is None:
            raise KeyError(f"Pipeline not found: {pipeline_id}")
        validate_pipeline_transition(PipelineState(str(row["state"])), PipelineState.QUEUED)
        await self.db.execute(
            "UPDATE pipelines SET state = ?, error_text = NULL, updated_at = ? WHERE id = ?",
            (PipelineState.QUEUED.value, utc_now_iso(), pipeline_id),
        )
        await self.audit.record(action="pipeline.resume", actor=actor, target_type="pipeline", target_id=pipeline_id)
        await self.mode.record_project_activity(enter_project_mode=True, actor=actor, reason=f"pipeline resumed: {pipeline_id}")
        self._schedule_run(pipeline_id)
        full = await self.get_pipeline(pipeline_id)
        assert full is not None
        return full

    async def cancel_pipeline(self, pipeline_id: str, *, actor: Principal | str = "system") -> dict[str, Any]:
        row = await self.db.get("pipelines", pipeline_id)
        if row is None:
            raise KeyError(f"Pipeline not found: {pipeline_id}")
        validate_pipeline_transition(PipelineState(str(row["state"])), PipelineState.CANCELED)
        now = utc_now_iso()
        await self.db.execute(
            "UPDATE pipelines SET state = ?, completed_at = ?, updated_at = ? WHERE id = ?",
            (PipelineState.CANCELED.value, now, now, pipeline_id),
        )
        task = self._active_tasks.get(pipeline_id)
        if task and not task.done():
            task.cancel()
        await self.audit.record(action="pipeline.cancel", actor=actor, target_type="pipeline", target_id=pipeline_id)
        await self.events.publish("pipeline.canceled", {"pipeline_id": pipeline_id})
        full = await self.get_pipeline(pipeline_id)
        assert full is not None
        await self._dispatch_callback(full, PipelineState.CANCELED)
        return full

    async def approve_waiting_step(self, pipeline_id: str, *, actor: Principal | str = "system") -> dict[str, Any]:
        waiting = await self.db.fetch_one(
            "SELECT * FROM pipeline_steps WHERE pipeline_id = ? AND state = ? ORDER BY step_index ASC LIMIT 1",
            (pipeline_id, PipelineState.WAITING.value),
        )
        if waiting is None:
            raise ValueError(f"Pipeline '{pipeline_id}' has no step waiting for human approval")
        now = utc_now_iso()
        await self.db.execute(
            "UPDATE pipeline_steps SET state = ?, completed_at = ?, updated_at = ? WHERE id = ?",
            (PipelineState.SUCCEEDED.value, now, now, waiting["id"]),
        )
        await self.db.execute(
            "UPDATE pipelines SET state = ?, updated_at = ? WHERE id = ?",
            (PipelineState.QUEUED.value, now, pipeline_id),
        )
        await self.audit.record(
            action="pipeline.step_approved",
            actor=actor,
            target_type="pipeline_step",
            target_id=str(waiting["id"]),
            details={"pipeline_id": pipeline_id, "step_name": waiting["name"]},
        )
        self._schedule_run(pipeline_id)
        full = await self.get_pipeline(pipeline_id)
        assert full is not None
        return full

    async def retry_step(
        self,
        pipeline_id: str,
        step_index: int | None = None,
        *,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        if step_index is not None:
            step = await self.db.fetch_one(
                "SELECT * FROM pipeline_steps WHERE pipeline_id = ? AND step_index = ?",
                (pipeline_id, step_index),
            )
        else:
            step = await self.db.fetch_one(
                "SELECT * FROM pipeline_steps WHERE pipeline_id = ? AND state = ? ORDER BY step_index ASC LIMIT 1",
                (pipeline_id, PipelineState.FAILED.value),
            )
        if step is None:
            raise KeyError(f"No matching step found to retry in pipeline '{pipeline_id}'")
        now = utc_now_iso()
        await self.db.execute(
            "UPDATE pipeline_steps SET state = ?, retry_count = retry_count + 1, error_text = NULL, completed_at = NULL, updated_at = ? WHERE id = ?",
            (PipelineState.QUEUED.value, now, step["id"]),
        )
        await self.db.execute(
            "UPDATE pipelines SET state = ?, error_text = NULL, completed_at = NULL, updated_at = ? WHERE id = ?",
            (PipelineState.QUEUED.value, now, pipeline_id),
        )
        await self.audit.record(
            action="pipeline.retry_step",
            actor=actor,
            target_type="pipeline_step",
            target_id=str(step["id"]),
            details={"pipeline_id": pipeline_id, "step_index": step["step_index"]},
        )
        self._schedule_run(pipeline_id)
        full = await self.get_pipeline(pipeline_id)
        assert full is not None
        return full

    async def build_summary(self, pipeline_id: str) -> dict[str, Any]:
        pipe = await self.get_pipeline(pipeline_id)
        if pipe is None:
            raise KeyError(f"Pipeline not found: {pipeline_id}")
        handoffs = pipe["handoffs"]
        latest = handoffs[-1] if handoffs else None
        open_issues = [i for h in handoffs for i in h.get("open_issues", [])]
        done_steps = [s["name"] for s in pipe["steps"] if s["state"] == PipelineState.SUCCEEDED.value]
        text = (
            f"Pipeline '{pipe['name']}' [{pipe['workspace']}] — state={pipe['state']}. "
            f"Completed steps: {', '.join(done_steps) or 'none'} ({len(done_steps)}/{len(pipe['steps'])}). "
        )
        if latest:
            text += f"Latest handoff ({latest['author']} / {latest['pass_fail']}): {latest['handoff_report'][:220]} "
            if latest.get("recommended_next_action"):
                text += f"Next: {latest['recommended_next_action']}"
        return {
            "pipeline_id": pipeline_id,
            "name": pipe["name"],
            "workspace": pipe["workspace"],
            "state": pipe["state"],
            "completed_steps": done_steps,
            "total_steps": len(pipe["steps"]),
            "latest_handoff": latest,
            "open_issues": open_issues,
            "text": text.strip(),
            "updated_at": pipe["updated_at"],
        }

    async def continuity_snapshot(self, *, workspace: str | None = None, limit: int = 10) -> dict[str, Any]:
        pipes = await self.list_pipelines(workspace=workspace, limit=limit)
        summaries = [await self.build_summary(p["id"]) for p in pipes]
        recent_handoffs = await self.list_handoffs(limit=20)
        if workspace:
            recent_handoffs = [h for h in recent_handoffs if h["workspace"] == workspace]
        return {
            "workspace": workspace or "all",
            "mode": await self.mode.get_mode(),
            "summaries": summaries,
            "recent_handoffs": recent_handoffs[:10],
            "generated_at": utc_now_iso(),
        }

    async def get_pipeline(self, pipeline_id: str) -> dict[str, Any] | None:
        row = await self.db.get("pipelines", pipeline_id)
        if row is None:
            return None
        steps = await self.db.fetch_all(
            "SELECT * FROM pipeline_steps WHERE pipeline_id = ? ORDER BY step_index ASC",
            (pipeline_id,),
        )
        handoffs = await self.list_handoffs(pipeline_id)
        return self._deserialize_pipeline(row, steps, handoffs)

    async def list_pipelines(self, *, workspace: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        filters = {"workspace": workspace} if workspace else None
        rows = await self.db.list("pipelines", filters=filters, order_by="created_at DESC", limit=limit)
        out: list[dict[str, Any]] = []
        for r in rows:
            steps = await self.db.fetch_all(
                "SELECT * FROM pipeline_steps WHERE pipeline_id = ? ORDER BY step_index ASC",
                (r["id"],),
            )
            out.append(self._deserialize_pipeline(r, steps, []))
        return out

    @staticmethod
    def _deserialize_handoff(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "pipeline_id": row["pipeline_id"],
            "step_id": row.get("step_id"),
            "step_index": row.get("step_index"),
            "author": row["author"],
            "workspace": row.get("workspace", "[Home]"),
            "what_changed": row.get("what_changed", ""),
            "files_changed": json.loads(row.get("files_changed_json") or "[]"),
            "handoff_report": row["handoff_report"],
            "pass_fail": row.get("pass_fail", "INFO"),
            "open_issues": json.loads(row.get("open_issues_json") or "[]"),
            "recommended_next_action": row.get("recommended_next_action", ""),
            "metadata": json.loads(row.get("metadata_json") or "{}"),
            "created_at": row["created_at"],
        }

    @staticmethod
    def _deserialize_pipeline(
        row: dict[str, Any],
        steps: list[dict[str, Any]],
        handoffs: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "brief": row["brief"],
            "workspace": row.get("workspace", "[Home]"),
            "state": row["state"],
            "priority": int(row.get("priority", 80)),
            "current_step_index": int(row.get("current_step_index", 0)),
            "total_steps": int(row.get("total_steps", len(steps))),
            "allow_cloud": bool(row.get("allow_cloud", 0)),
            "callback_url": row.get("callback_url"),
            "summary": row.get("summary"),
            "error_text": row.get("error_text"),
            "metadata": json.loads(row.get("metadata_json") or "{}"),
            "created_by": row.get("created_by", "system"),
            "created_at": row["created_at"],
            "started_at": row.get("started_at"),
            "completed_at": row.get("completed_at"),
            "updated_at": row["updated_at"],
            "steps": [
                {
                    "id": s["id"],
                    "step_index": int(s["step_index"]),
                    "name": s["name"],
                    "persona_id": s.get("persona_id"),
                    "model_preference": s.get("model_preference"),
                    "requires_human_approval": bool(s.get("requires_human_approval", 0)),
                    "allow_skip_on_fail": bool(s.get("allow_skip_on_fail", 0)),
                    "timeout_seconds": float(s.get("timeout_seconds", 120.0)),
                    "max_retries": int(s.get("max_retries", 1)),
                    "retry_count": int(s.get("retry_count", 0)),
                    "state": s["state"],
                    "selected_resource_id": s.get("selected_resource_id"),
                    "output_text": s.get("output_text"),
                    "error_text": s.get("error_text"),
                    "started_at": s.get("started_at"),
                    "completed_at": s.get("completed_at"),
                    "updated_at": s["updated_at"],
                }
                for s in steps
            ],
            "handoffs": handoffs,
        }
