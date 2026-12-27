"""Recovery tests verifying interrupted pipelines and handoffs survive restart cleanly."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.main import create_app


@pytest.mark.asyncio
async def test_interrupted_pipeline_recovers_and_resumes_after_restart(
    tmp_path: Path,
    transport_factory: Any,
) -> None:
    settings = Settings(
        env="test",
        secret_key="pipeline-recovery-secret-key-1234567890",
        admin_username="admin",
        admin_password="pw",
        database_path=str(tmp_path / "pipe_recover.db"),
        backup_dir=str(tmp_path / "backups"),
        workspaces_dir=str(tmp_path / "workspaces"),
        frontend_dist_dir=str(tmp_path / "no-dist"),
        enable_background_tasks=False,
    )

    app1 = create_app(settings, transport_factory=transport_factory)
    async with app1.router.lifespan_context(app1):
        c1 = app1.state.container
        await c1.resources.create_resource(
            {
                "id": "node-1",
                "display_name": "Node 1 LocalAI",
                "provider_type": "localai",
                "base_url": "http://node1.mock:8080",
            }
        )
        await c1.resources.validate_resource("node-1")
        await c1.resources.activate_resource("node-1")

        # Create a 2-step draft pipeline, mark step 0 done with a handoff, and step 1 interrupted RUNNING
        pipe = await c1.pipelines.create_pipeline(
            {
                "name": "Crash Recovery Pipe",
                "brief": "Resume cleanly after restart",
                "model": "local-coder-7b",
                "steps": [
                    {"name": "Architect", "persona": "Architect"},
                    {"name": "Tester", "persona": "Tester"},
                ],
            },
            auto_start=False,
        )
        pid = pipe["id"]
        step0_id = pipe["steps"][0]["id"]
        step1_id = pipe["steps"][1]["id"]
        await c1.pipelines.post_handoff(
            pipeline_id=pid,
            step_id=step0_id,
            step_index=0,
            author="Architect",
            handoff_report="Design complete before crash.",
            pass_fail="PASS",
        )
        await c1.db.execute("UPDATE pipeline_steps SET state = 'SUCCEEDED' WHERE id = ?", (step0_id,))
        await c1.db.execute("UPDATE pipeline_steps SET state = 'RUNNING' WHERE id = ?", (step1_id,))
        await c1.db.execute("UPDATE pipelines SET state = 'RUNNING', current_step_index = 1 WHERE id = ?", (pid,))

    # Restart with a fresh app instance pointing at the same SQLite DB
    app2 = create_app(settings, transport_factory=transport_factory)
    async with app2.router.lifespan_context(app2):
        c2 = app2.state.container
        recovered = await c2.pipelines.get_pipeline(pid)
        assert recovered is not None
        assert recovered["state"] == "PAUSED"
        assert recovered["steps"][0]["state"] == "SUCCEEDED"
        assert recovered["steps"][1]["state"] == "PAUSED"
        assert len(recovered["handoffs"]) == 1
        assert "Design complete before crash." in recovered["handoffs"][0]["handoff_report"]

        # Resume and wait for completion
        await c2.pipelines.resume_pipeline(pid, actor="admin")
        finished = await c2.pipelines.wait_for_pipeline(pid, timeout=10.0)
        assert finished["state"] == "SUCCEEDED"
        assert all(s["state"] == "SUCCEEDED" for s in finished["steps"])
        assert len(finished["handoffs"]) == 2
