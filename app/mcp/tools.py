"""Dedicated MCP server tool definitions (all 14 versioned tools from Section 23)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.container import AppContainer
from app.schemas import OrchestratorMode, PermissionScope, Principal

ToolHandler = Callable[[AppContainer, Principal, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass
class MCPToolDef:
    name: str
    version: str
    description: str
    access: str  # "read" | "write"
    required_scope: PermissionScope
    idempotent: bool
    requires_confirmation: bool
    input_schema: dict[str, Any]
    return_description: str
    handler: ToolHandler

    def to_mcp_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "version": self.version,
                "access": self.access,
                "readOnlyHint": self.access == "read",
                "requiredScope": self.required_scope.value,
                "idempotentHint": self.idempotent,
                "requiresConfirmation": self.requires_confirmation,
                "returnSummary": self.return_description,
            },
        }


async def _get_status(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    resources = await c.resources.list_resources()
    return {
        "status": "ok",
        "version": "0.1.0",
        "mode": await c.mode.get_mode(),
        "resources_total": len(resources),
        "resources_healthy": sum(1 for r in resources if r["state"] == "HEALTHY" and r["enabled"] and not r["paused"]),
        "queue": await c.jobs.queue_summary(),
        "available_models": [m["id"] for m in await c.models.list_available_models()],
    }


async def _list_resources(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return {"resources": await c.resources.list_resources()}


async def _validate_resource(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return await c.resources.validate_resource(str(args["resource_id"]), actor=p)


async def _pause_resource(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return await c.resources.pause_resource(
        str(args["resource_id"]),
        reason=str(args.get("reason", "paused via MCP")),
        actor=p,
    )


async def _resume_resource(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return await c.resources.resume_resource(str(args["resource_id"]), actor=p)


async def _get_mode(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return await c.mode.get_mode()


async def _set_mode(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return await c.mode.set_mode(
        OrchestratorMode(str(args["mode"])),
        manual_override=args.get("manual_override"),
        reason=str(args.get("reason", "set via MCP")),
        actor=p,
    )


async def _submit_pipeline(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return await c.pipelines.create_pipeline(
        {
            "name": args["name"],
            "brief": args.get("brief", ""),
            "workspace": args.get("workspace", "[Home]"),
            "model": args.get("model"),
            "steps": args.get("steps"),
            "priority": args.get("priority", 80),
            "allow_cloud": False,
        },
        actor=p,
        auto_start=bool(args.get("auto_start", True)),
    )


async def _get_pipeline(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    item = await c.pipelines.get_pipeline(str(args["pipeline_id"]))
    if item is None:
        raise KeyError(f"Pipeline not found: {args['pipeline_id']}")
    return item


async def _list_handoffs(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "handoffs": await c.pipelines.list_handoffs(
            args.get("pipeline_id"),
            limit=int(args.get("limit", 50)),
        )
    }


async def _post_handoff(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return await c.pipelines.post_handoff(
        pipeline_id=str(args["pipeline_id"]),
        author=str(args.get("author", p.name)),
        handoff_report=str(args["handoff_report"]),
        what_changed=str(args.get("what_changed", "")),
        files_changed=list(args.get("files_changed", [])),
        pass_fail=str(args.get("pass_fail", "INFO")),
        open_issues=list(args.get("open_issues", [])),
        recommended_next_action=str(args.get("recommended_next_action", "")),
        actor=p,
    )


async def _pause_pipeline(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return await c.pipelines.pause_pipeline(str(args["pipeline_id"]), actor=p)


async def _resume_pipeline(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return await c.pipelines.resume_pipeline(str(args["pipeline_id"]), actor=p)


async def _retry_pipeline_step(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return await c.pipelines.retry_step(
        str(args["pipeline_id"]),
        step_index=args.get("step_index"),
        actor=p,
    )


async def _list_projects(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return {"projects": await c.workspace_agent.list_projects()}


async def _save_knowledge(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return await c.knowledge.save_entry(
        {
            "category": args.get("category", "runbook"),
            "title": args["title"],
            "content": args["content"],
            "tags": args.get("tags", []),
            "project_id": args.get("project_id"),
            "source": "mcp",
        },
        actor=p,
    )


async def _search_knowledge(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return {"entries": await c.knowledge.search(str(args["query"]), limit=int(args.get("limit", 8)))}


async def _list_containers(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    return await c.ops.list_containers()


async def _get_failover_briefing(c: AppContainer, p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    resources = await c.resources.list_resources()
    containers = await c.ops.list_containers()
    return {
        "last_agy_sync": await c.knowledge.get_last_sync(),
        "mode": await c.mode.get_mode(),
        "unhealthy_resources": [r["id"] for r in resources if r["state"] in ("UNAVAILABLE", "DEGRADED")],
        "unhealthy_containers": [ct for ct in containers.get("containers", []) if ct.get("state") != "running"],
        "pending_proposals": await c.ops.list_proposals(status="PENDING"),
        "recent_incidents": await c.knowledge.list_entries(category="incident", limit=5),
        "active_projects": [
            {"id": pr["id"], "name": pr["name"], "continuity_summary": pr["continuity_summary"]}
            for pr in (await c.workspace_agent.list_projects())[:6]
        ],
    }


TOOLS: dict[str, MCPToolDef] = {
    t.name: t
    for t in [
        MCPToolDef(
            name="orchestrator.get_status",
            version="1.0",
            description="Return orchestrator health, mode, resource counts, queue summary, and available models.",
            access="read",
            required_scope=PermissionScope.READ,
            idempotent=True,
            requires_confirmation=False,
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            return_description="System status summary object",
            handler=_get_status,
        ),
        MCPToolDef(
            name="orchestrator.list_resources",
            version="1.0",
            description="List all registered compute resources and their current health/pause states.",
            access="read",
            required_scope=PermissionScope.READ,
            idempotent=True,
            requires_confirmation=False,
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            return_description="List of resource records",
            handler=_list_resources,
        ),
        MCPToolDef(
            name="orchestrator.validate_resource",
            version="1.0",
            description="Run live validation and model/capability discovery against a registered resource.",
            access="write",
            required_scope=PermissionScope.CONTROL,
            idempotent=True,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {"resource_id": {"type": "string"}},
                "required": ["resource_id"],
            },
            return_description="Validation checks, discovered models, and observed capabilities",
            handler=_validate_resource,
        ),
        MCPToolDef(
            name="orchestrator.pause_resource",
            version="1.0",
            description="Pause a resource so it stops receiving new routed requests.",
            access="write",
            required_scope=PermissionScope.CONTROL,
            idempotent=True,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {"resource_id": {"type": "string"}, "reason": {"type": "string"}},
                "required": ["resource_id"],
            },
            return_description="Updated paused resource record",
            handler=_pause_resource,
        ),
        MCPToolDef(
            name="orchestrator.resume_resource",
            version="1.0",
            description="Resume a paused or draining resource so it can accept work again.",
            access="write",
            required_scope=PermissionScope.CONTROL,
            idempotent=True,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {"resource_id": {"type": "string"}},
                "required": ["resource_id"],
            },
            return_description="Updated resource record",
            handler=_resume_resource,
        ),
        MCPToolDef(
            name="orchestrator.get_mode",
            version="1.0",
            description="Get current orchestrator mode (DAILY_SCHEDULE or PROJECT_MODE) and override state.",
            access="read",
            required_scope=PermissionScope.READ,
            idempotent=True,
            requires_confirmation=False,
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            return_description="Mode status record",
            handler=_get_mode,
        ),
        MCPToolDef(
            name="orchestrator.set_mode",
            version="1.0",
            description="Switch orchestrator mode between DAILY_SCHEDULE and PROJECT_MODE.",
            access="write",
            required_scope=PermissionScope.CONTROL,
            idempotent=True,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["DAILY_SCHEDULE", "PROJECT_MODE"]},
                    "manual_override": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["mode"],
            },
            return_description="Updated mode status record",
            handler=_set_mode,
        ),
        MCPToolDef(
            name="orchestrator.submit_pipeline",
            version="1.0",
            description="Submit a sequential multi-agent pipeline (defaults to Architect -> Coder -> Reviewer -> Tester).",
            access="write",
            required_scope=PermissionScope.EXECUTE,
            idempotent=False,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "brief": {"type": "string"},
                    "workspace": {"type": "string"},
                    "model": {"type": "string"},
                    "auto_start": {"type": "boolean"},
                    "steps": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["name"],
            },
            return_description="Created pipeline record with steps",
            handler=_submit_pipeline,
        ),
        MCPToolDef(
            name="orchestrator.get_pipeline",
            version="1.0",
            description="Fetch a pipeline's current state, ordered steps, and handoffs.",
            access="read",
            required_scope=PermissionScope.READ,
            idempotent=True,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {"pipeline_id": {"type": "string"}},
                "required": ["pipeline_id"],
            },
            return_description="Full pipeline record",
            handler=_get_pipeline,
        ),
        MCPToolDef(
            name="orchestrator.list_handoffs",
            version="1.0",
            description="List persisted handoff reports, optionally filtered by pipeline_id.",
            access="read",
            required_scope=PermissionScope.READ,
            idempotent=True,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {"pipeline_id": {"type": "string"}, "limit": {"type": "integer"}},
            },
            return_description="List of redacted handoff records",
            handler=_list_handoffs,
        ),
        MCPToolDef(
            name="orchestrator.post_handoff",
            version="1.0",
            description="Append a structured handoff report to a pipeline (secrets are automatically redacted).",
            access="write",
            required_scope=PermissionScope.EXECUTE,
            idempotent=False,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {
                    "pipeline_id": {"type": "string"},
                    "author": {"type": "string"},
                    "what_changed": {"type": "string"},
                    "files_changed": {"type": "array", "items": {"type": "string"}},
                    "handoff_report": {"type": "string"},
                    "pass_fail": {"type": "string", "enum": ["PASS", "FAIL", "INFO"]},
                    "open_issues": {"type": "array", "items": {"type": "string"}},
                    "recommended_next_action": {"type": "string"},
                },
                "required": ["pipeline_id", "handoff_report"],
            },
            return_description="Persisted handoff record",
            handler=_post_handoff,
        ),
        MCPToolDef(
            name="orchestrator.pause_pipeline",
            version="1.0",
            description="Pause a running or queued pipeline.",
            access="write",
            required_scope=PermissionScope.CONTROL,
            idempotent=True,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {"pipeline_id": {"type": "string"}},
                "required": ["pipeline_id"],
            },
            return_description="Updated paused pipeline record",
            handler=_pause_pipeline,
        ),
        MCPToolDef(
            name="orchestrator.resume_pipeline",
            version="1.0",
            description="Resume a paused pipeline from its last durable step.",
            access="write",
            required_scope=PermissionScope.CONTROL,
            idempotent=True,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {"pipeline_id": {"type": "string"}},
                "required": ["pipeline_id"],
            },
            return_description="Updated queued/running pipeline record",
            handler=_resume_pipeline,
        ),
        MCPToolDef(
            name="orchestrator.retry_pipeline_step",
            version="1.0",
            description="Retry a failed or specified pipeline step.",
            access="write",
            required_scope=PermissionScope.CONTROL,
            idempotent=False,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {"pipeline_id": {"type": "string"}, "step_index": {"type": "integer"}},
                "required": ["pipeline_id"],
            },
            return_description="Updated pipeline record queued for retry",
            handler=_retry_pipeline_step,
        ),
        MCPToolDef(
            name="orchestrator.list_projects",
            version="1.0",
            description="List all Workspace Studio projects and their continuity summaries.",
            access="read",
            required_scope=PermissionScope.READ,
            idempotent=True,
            requires_confirmation=False,
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            return_description="List of project records",
            handler=_list_projects,
        ),
        MCPToolDef(
            name="orchestrator.save_knowledge",
            version="1.0",
            description="Mirror server topology, service inventory, runbook, decision, or incident notes into Brain Memory (also updates last agy sync timestamp).",
            access="write",
            required_scope=PermissionScope.EXECUTE,
            idempotent=False,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": ["topology", "service_inventory", "runbook", "incident", "decision", "handoff"]},
                    "title": {"type": "string"},
                    "content": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "project_id": {"type": "string"},
                },
                "required": ["title", "content"],
            },
            return_description="Saved knowledge entry record",
            handler=_save_knowledge,
        ),
        MCPToolDef(
            name="orchestrator.search_knowledge",
            version="1.0",
            description="Search persistent Brain Memory entries.",
            access="read",
            required_scope=PermissionScope.READ,
            idempotent=True,
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                "required": ["query"],
            },
            return_description="Matching knowledge entries",
            handler=_search_knowledge,
        ),
        MCPToolDef(
            name="orchestrator.list_containers",
            version="1.0",
            description="Read-only container listing via configured Docker Socket Proxy.",
            access="read",
            required_scope=PermissionScope.READ,
            idempotent=True,
            requires_confirmation=False,
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            return_description="Container status list or proxy configuration notice",
            handler=_list_containers,
        ),
        MCPToolDef(
            name="orchestrator.get_failover_briefing",
            version="1.0",
            description="Return failover continuity briefing: last agy sync, unhealthy nodes/containers, pending proposals, incidents, and active projects.",
            access="read",
            required_scope=PermissionScope.READ,
            idempotent=True,
            requires_confirmation=False,
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            return_description="Failover briefing object",
            handler=_get_failover_briefing,
        ),
    ]
}
