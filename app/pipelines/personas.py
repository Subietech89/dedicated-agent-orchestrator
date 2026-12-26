"""Built-in sequential pipeline personas with strict read-only tool allowlists (Section 15 & 25)."""

from __future__ import annotations

import json
import uuid
from typing import Any

from app.database.sqlite import SQLitePersistenceBackend
from app.schemas import utc_now_iso

DEFAULT_PERSONAS: list[dict[str, Any]] = [
    {
        "id": "persona_architect",
        "name": "Architect",
        "role": "System Architect",
        "system_prompt": (
            "You are the Architect persona. Review the project brief and prior handoffs. "
            "Produce a clear, minimal design plan and return JSON with keys: "
            "what_changed, files_changed, handoff_report, pass_fail, open_issues, recommended_next_action."
        ),
        "allowed_tools": ["read_handoffs", "read_brief"],
        "read_only": True,
        "timeout_seconds": 120.0,
    },
    {
        "id": "persona_coder",
        "name": "Coder",
        "role": "Implementation Engineer",
        "system_prompt": (
            "You are the Coder persona. Follow the Architect plan and prior handoffs carefully. "
            "Describe the concrete code changes and return JSON with keys: "
            "what_changed, files_changed, handoff_report, pass_fail, open_issues, recommended_next_action."
        ),
        "allowed_tools": ["read_handoffs", "read_brief", "propose_patch"],
        "read_only": True,
        "timeout_seconds": 180.0,
    },
    {
        "id": "persona_reviewer",
        "name": "Reviewer",
        "role": "Code Reviewer",
        "system_prompt": (
            "You are the Reviewer persona. Inspect the prior Coder handoff for correctness, "
            "security, and architectural neutrality. Return JSON with keys: "
            "what_changed, files_changed, handoff_report, pass_fail, open_issues, recommended_next_action."
        ),
        "allowed_tools": ["read_handoffs", "read_brief"],
        "read_only": True,
        "timeout_seconds": 120.0,
    },
    {
        "id": "persona_tester",
        "name": "Tester",
        "role": "QA & Verification Engineer",
        "system_prompt": (
            "You are the Tester persona. Verify acceptance criteria from the brief and prior handoffs. "
            "Report pass/fail clearly and return JSON with keys: "
            "what_changed, files_changed, handoff_report, pass_fail, open_issues, recommended_next_action."
        ),
        "allowed_tools": ["read_handoffs", "read_brief"],
        "read_only": True,
        "timeout_seconds": 120.0,
    },
]


class PersonaService:
    def __init__(self, db: SQLitePersistenceBackend) -> None:
        self.db = db

    async def seed_defaults(self) -> None:
        existing = await self.db.list("personas")
        existing_ids = {str(r["id"]) for r in existing}
        now = utc_now_iso()
        for p in DEFAULT_PERSONAS:
            if p["id"] in existing_ids:
                continue
            await self.db.save(
                "personas",
                {
                    "id": p["id"],
                    "name": p["name"],
                    "role": p["role"],
                    "system_prompt": p["system_prompt"],
                    "default_model": None,
                    "allowed_tools_json": json.dumps(p["allowed_tools"]),
                    "read_only": 1 if p["read_only"] else 0,
                    "timeout_seconds": p["timeout_seconds"],
                    "created_at": now,
                    "updated_at": now,
                },
            )

    async def list_personas(self) -> list[dict[str, Any]]:
        rows = await self.db.list("personas", order_by="created_at ASC")
        return [self.deserialize(r) for r in rows]

    async def get_persona(self, persona_id_or_name: str) -> dict[str, Any] | None:
        row = await self.db.get("personas", persona_id_or_name)
        if row is None:
            row = await self.db.fetch_one(
                "SELECT * FROM personas WHERE LOWER(name) = LOWER(?)",
                (persona_id_or_name,),
            )
        return self.deserialize(row) if row else None

    async def create_or_update(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        persona_id = str(data.get("id") or f"persona_{uuid.uuid4().hex[:8]}")
        existing = await self.db.get("personas", persona_id)
        record = {
            "id": persona_id,
            "name": str(data["name"]).strip(),
            "role": str(data.get("role", data["name"])).strip(),
            "system_prompt": str(data["system_prompt"]),
            "default_model": data.get("default_model"),
            "allowed_tools_json": json.dumps(data.get("allowed_tools", ["read_handoffs", "read_brief"])),
            "read_only": 1 if data.get("read_only", True) else 0,
            "timeout_seconds": float(data.get("timeout_seconds", 120.0)),
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
        await self.db.save("personas", record)
        return self.deserialize(record)

    @staticmethod
    def deserialize(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "role": row["role"],
            "system_prompt": row["system_prompt"],
            "default_model": row.get("default_model"),
            "allowed_tools": json.loads(row.get("allowed_tools_json") or "[]"),
            "read_only": bool(row.get("read_only", 1)),
            "timeout_seconds": float(row.get("timeout_seconds", 120.0)),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
