"""Media generation service sharing the router's GPU-slot leases so media never collides with LLM calls."""

from __future__ import annotations

import base64
import json
import uuid
from typing import Any

from app.adapters.base import ProviderError
from app.gateway.router import DeterministicRouter, RoutingCandidate, RoutingError
from app.modes.controller import ModeController
from app.resources.service import ResourceService
from app.safety.redaction import get_redactor
from app.schemas import JobState, Principal, ResourceState, utc_now_iso
from app.workers.events import EventBus
from app.workspaces.files import WorkspaceFileManager


class MediaService:
    def __init__(
        self,
        resources: ResourceService,
        router: DeterministicRouter,
        files: WorkspaceFileManager,
        mode: ModeController,
        events: EventBus,
        *,
        default_queue_timeout: float = 30.0,
    ) -> None:
        self.resources = resources
        self.router = router
        self.files = files
        self.mode = mode
        self.events = events
        self.default_queue_timeout = default_queue_timeout

    async def _select_media_candidates(
        self,
        media_type: str,
        *,
        preferred_resource_id: str | None = None,
    ) -> list[RoutingCandidate]:
        cap = "video_generation" if media_type == "video" else "image_generation"
        all_resources = await self.resources.list_resources()
        candidates: list[RoutingCandidate] = []
        for res in all_resources:
            if not res.get("enabled") or res.get("paused"):
                continue
            if res.get("state") not in (ResourceState.HEALTHY.value, ResourceState.DEGRADED.value):
                continue
            obs = res.get("observed_capabilities") or {}
            decl = res.get("declared_capabilities") or {}
            if not (obs.get(cap) or decl.get(cap)):
                continue
            rank = 0 if (preferred_resource_id and res["id"] == preferred_resource_id) else 1
            candidates.append(
                RoutingCandidate(
                    resource=res,
                    target_model=str(res.get("supported_models", [""])[0] if res.get("supported_models") else ""),
                    reason=f"media_type={media_type}, cap={cap}, priority={res['priority']}",
                    preferred_rank=rank,
                )
            )
        candidates.sort(key=lambda c: (c.preferred_rank, -int(c.resource.get("priority", 50)), str(c.resource["id"])))
        return candidates

    async def generate(
        self,
        *,
        media_type: str,
        prompt: str,
        negative_prompt: str = "",
        model: str | None = None,
        params: dict[str, Any] | None = None,
        project_id: str | None = None,
        thread_id: str | None = None,
        preferred_resource_id: str | None = None,
        actor: Principal | str = "system",
    ) -> dict[str, Any]:
        norm_type = "video" if media_type.lower() == "video" else "image"
        candidates = await self._select_media_candidates(norm_type, preferred_resource_id=preferred_resource_id)
        if not candidates:
            raise RoutingError(
                f"No healthy resource supports {norm_type}_generation",
                status_code=404,
                error_code="media_provider_unavailable",
            )

        if project_id:
            await self.mode.record_project_activity(
                enter_project_mode=True,
                actor=actor,
                reason=f"{norm_type} generation in project {project_id}",
            )

        media_id = f"med_{uuid.uuid4().hex[:12]}"
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        await self.resources.db.save(
            "jobs",
            {
                "id": job_id,
                "idempotency_key": None,
                "request_type": f"media_{norm_type}",
                "workspace": project_id or "[Home]",
                "priority": 80,
                "workload_class": "project",
                "requested_model": model or "",
                "selected_resource_id": None,
                "routing_reason": None,
                "state": JobState.QUEUED.value,
                "retry_count": 0,
                "max_retries": 0,
                "timeout_seconds": 120.0,
                "payload_json": json.dumps({"media_type": norm_type, "prompt": get_redactor().redact_text(prompt)}),
                "result_ref": media_id,
                "error_text": None,
                "audit_metadata_json": "{}",
                "created_at": now,
                "started_at": None,
                "completed_at": None,
                "updated_at": now,
            },
        )
        record = {
            "id": media_id,
            "project_id": project_id,
            "thread_id": thread_id,
            "job_id": job_id,
            "media_type": norm_type,
            "prompt": get_redactor().redact_text(prompt),
            "negative_prompt": get_redactor().redact_text(negative_prompt),
            "model": model or "",
            "resource_id": None,
            "params_json": json.dumps(params or {}),
            "status": "QUEUED",
            "output_artifact_ids_json": "[]",
            "error_text": None,
            "created_at": now,
            "updated_at": now,
        }
        await self.resources.db.save("media_jobs", record)
        await self.events.publish("media.queued", {"media_id": media_id, "project_id": project_id, "media_type": norm_type})

        # Share GPU-slot lease with LLM inference so media never collides on the same GPU
        lease = await self.router.acquire_slot(candidates, queue_timeout_seconds=self.default_queue_timeout)
        rid = str(lease.resource["id"])
        adapter = await self.resources.build_adapter(lease.resource)
        req_payload = {
            "prompt": prompt,
            "negative_prompt": negative_prompt,
            "model": model or lease.target_model or None,
            **(params or {}),
        }
        try:
            await self.resources.db.execute(
                "UPDATE jobs SET state = ?, selected_resource_id = ?, routing_reason = ?, started_at = ?, updated_at = ? WHERE id = ?",
                (JobState.RUNNING.value, rid, lease.reason, utc_now_iso(), utc_now_iso(), job_id),
            )
            if norm_type == "video":
                raw_result = await adapter.generate_video(req_payload)
            else:
                raw_result = await adapter.generate_image(req_payload)

            artifact_ids: list[str] = []
            artifacts: list[dict[str, Any]] = []
            data_items = raw_result.get("data", []) if isinstance(raw_result, dict) else []
            if project_id and isinstance(data_items, list):
                ext = "mp4" if norm_type == "video" else "png"
                subdir = "media/videos" if norm_type == "video" else "media/images"
                for idx, item in enumerate(data_items):
                    if isinstance(item, dict) and item.get("b64_json"):
                        raw_bytes = base64.b64decode(str(item["b64_json"]))
                        rel_name = f"{subdir}/{media_id}_{idx}.{ext}"
                        art = await self.files.save_bytes(
                            project_id,
                            rel_name,
                            raw_bytes,
                            created_by="agent",
                            thread_id=thread_id,
                            metadata={"media_job_id": media_id, "prompt": get_redactor().redact_text(prompt)},
                        )
                        artifact_ids.append(art["id"])
                        artifacts.append(art)

            done_at = utc_now_iso()
            await self.resources.db.execute(
                "UPDATE media_jobs SET status = ?, resource_id = ?, output_artifact_ids_json = ?, updated_at = ? WHERE id = ?",
                ("SUCCEEDED", rid, json.dumps(artifact_ids), done_at, media_id),
            )
            await self.resources.db.execute(
                "UPDATE jobs SET state = ?, completed_at = ?, updated_at = ? WHERE id = ?",
                (JobState.SUCCEEDED.value, done_at, done_at, job_id),
            )
            await self.resources.mark_request_success(rid)
            out = {
                "id": media_id,
                "job_id": job_id,
                "project_id": project_id,
                "media_type": norm_type,
                "status": "SUCCEEDED",
                "resource_id": rid,
                "artifacts": artifacts,
                "output_artifact_ids": artifact_ids,
                "data": data_items,
            }
            await self.events.publish("media.completed", {"media_id": media_id, "project_id": project_id, "artifact_ids": artifact_ids})
            return out
        except (ProviderError, Exception) as exc:
            err = get_redactor().redact_text(str(exc))
            fail_at = utc_now_iso()
            await self.resources.db.execute(
                "UPDATE media_jobs SET status = ?, resource_id = ?, error_text = ?, updated_at = ? WHERE id = ?",
                ("FAILED", rid, err, fail_at, media_id),
            )
            await self.resources.db.execute(
                "UPDATE jobs SET state = ?, error_text = ?, completed_at = ?, updated_at = ? WHERE id = ?",
                (JobState.FAILED.value, err, fail_at, fail_at, job_id),
            )
            await self.resources.mark_request_error(rid, err)
            await self.events.publish("media.failed", {"media_id": media_id, "project_id": project_id, "error": err})
            raise
        finally:
            await adapter.close()
            await self.router.release_slot(lease)

    async def list_media_jobs(self, project_id: str | None = None, *, limit: int = 50) -> list[dict[str, Any]]:
        filters = {"project_id": project_id} if project_id else None
        rows = await self.resources.db.list("media_jobs", filters=filters, order_by="created_at DESC", limit=limit)
        return [
            {
                "id": r["id"],
                "project_id": r.get("project_id"),
                "thread_id": r.get("thread_id"),
                "job_id": r.get("job_id"),
                "media_type": r["media_type"],
                "prompt": r["prompt"],
                "model": r.get("model"),
                "resource_id": r.get("resource_id"),
                "status": r["status"],
                "output_artifact_ids": json.loads(r.get("output_artifact_ids_json") or "[]"),
                "error_text": r.get("error_text"),
                "created_at": r["created_at"],
            }
            for r in rows
        ]
