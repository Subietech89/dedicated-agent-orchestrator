"""Tests for persisted webhook callbacks, SSRF rejection, JobWorker, and PROJECT_MODE deferral."""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from app.config import Settings
from app.main import create_app
from app.schemas import OrchestratorMode


def _make_webhook_receiver() -> tuple[FastAPI, list[dict[str, Any]], dict[str, Any]]:
    received: list[dict[str, Any]] = []
    ctrl: dict[str, Any] = {"status_code": 200}
    hook_app = FastAPI()

    @hook_app.post("/hook")
    async def hook(
        request: Request,
        x_orchestrator_signature: str | None = Header(default=None),
        x_orchestrator_event: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ) -> JSONResponse:
        raw = await request.body()
        received.append(
            {
                "raw": raw,
                "json": await request.json(),
                "sig": x_orchestrator_signature,
                "event": x_orchestrator_event,
                "idempotency_key": idempotency_key,
            }
        )
        return JSONResponse({"ok": ctrl["status_code"] == 200}, status_code=int(ctrl["status_code"]))

    return hook_app, received, ctrl


@pytest.mark.asyncio
async def test_callbacks_ssrf_job_worker_project_mode_and_retry(
    tmp_path: Path,
    transport_factory: Any,
) -> None:
    hook_app, received, hook_ctrl = _make_webhook_receiver()
    cb_secret = "webhook-hmac-secret-test"

    settings = Settings(
        env="test",
        secret_key="test-secret-key-for-callbacks-1234567890",
        admin_username="admin",
        admin_password="test-admin-password",
        database_path=str(tmp_path / "cb.db"),
        backup_dir=str(tmp_path / "backups"),
        workspaces_dir=str(tmp_path / "workspaces"),
        allow_cloud_providers=False,
        callback_allowlist="hooks.test",
        allow_private_callbacks=False,
        callback_secret=cb_secret,
        enable_background_tasks=False,
        mode_grace_period_seconds=0,
        frontend_dist_dir=str(tmp_path / "no-dist"),
    )

    app = create_app(
        settings,
        transport_factory=transport_factory,
        callback_transport=httpx.ASGITransport(app=hook_app),
    )
    async with app.router.lifespan_context(app):
        container = app.state.container
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            login = await client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"})
            assert login.status_code == 200

            # Register, validate, and activate mock node-1
            await client.post(
                "/api/resources",
                json={
                    "id": "node-1",
                    "display_name": "Node 1",
                    "provider_type": "localai",
                    "base_url": "http://node1.mock:8080",
                    "network_location": "local_docker",
                    "is_gpu": True,
                    "gpu_slot_limit": 1,
                    "priority": 50,
                },
            )
            await client.post("/api/resources/node-1/validate")
            await client.post("/api/resources/node-1/activate")

            # 1. Unsafe callback URLs rejected immediately on jobs and pipelines
            bad_job = await client.post(
                "/api/jobs",
                json={"request_type": "llm_chat", "callback_url": "https://evil.example/hook"},
            )
            assert bad_job.status_code == 400
            bad_pipe = await client.post(
                "/api/pipelines",
                json={"name": "Bad CB", "callback_url": "http://169.254.169.254/latest/meta-data"},
            )
            assert bad_pipe.status_code == 400

            # 2. Background llm_chat job skipped while in PROJECT_MODE
            await client.post("/api/mode", json={"mode": OrchestratorMode.PROJECT_MODE.value, "manual_override": True})
            bg_job_resp = await client.post(
                "/api/jobs",
                json={
                    "request_type": "llm_chat",
                    "workload_class": "background",
                    "requested_model": "local-coder-7b",
                    "callback_url": "https://hooks.test/hook",
                    "idempotency_key": "jarvis-job-1",
                    "payload": {"prompt": "Summarize homelab status"},
                },
            )
            assert bg_job_resp.status_code == 201
            job_id = bg_job_resp.json()["id"]
            assert bg_job_resp.json()["state"] == "PAUSED"
            assert await container.job_worker.process_next() is None

            # 3. Switching back to DAILY_SCHEDULE resumes preempted job & worker executes + delivers signed webhook
            await client.post("/api/mode", json={"mode": OrchestratorMode.DAILY_SCHEDULE.value, "manual_override": False})
            processed = await container.job_worker.process_next()
            assert processed is not None
            assert processed["id"] == job_id
            assert processed["state"] == "SUCCEEDED"
            assert processed["result"]["content"]
            assert len(received) == 1
            msg = received[0]
            expected_sig = "sha256=" + hmac.new(cb_secret.encode("utf-8"), msg["raw"], hashlib.sha256).hexdigest()
            assert msg["sig"] == expected_sig
            assert msg["event"] == "job.succeeded"
            assert msg["idempotency_key"] == f"job:{job_id}:succeeded"

            # Verify persisted delivery record
            deliveries = (await client.get("/api/callbacks")).json()["items"]
            assert len(deliveries) == 1
            assert deliveries[0]["status"] == "delivered"
            assert deliveries[0]["target_id"] == job_id

            # 4. Pipeline completion webhook failure -> persisted failed -> retry succeeds
            hook_ctrl["status_code"] = 500
            pipe_resp = await client.post(
                "/api/pipelines",
                json={
                    "name": "Webhook Pipe",
                    "brief": "Test webhook",
                    "callback_url": "https://hooks.test/hook",
                    "auto_start": True,
                    "steps": [{"name": "Architect", "persona": "Architect"}],
                },
            )
            assert pipe_resp.status_code == 201
            pipe_id = pipe_resp.json()["id"]
            finished = await container.pipelines.wait_for_pipeline(pipe_id, timeout=10.0)
            assert finished["state"] == "SUCCEEDED"

            cb_list = (await client.get(f"/api/callbacks?target_type=pipeline&target_id={pipe_id}")).json()["items"]
            assert len(cb_list) == 1
            assert cb_list[0]["status"] == "failed"
            assert cb_list[0]["status_code"] == 500

            hook_ctrl["status_code"] = 200
            retry_resp = await client.post(f"/api/callbacks/{cb_list[0]['delivery_id']}/retry")
            assert retry_resp.status_code == 200
            assert retry_resp.json()["status"] == "delivered"
