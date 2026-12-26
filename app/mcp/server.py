"""Dedicated MCP JSON-RPC 2.0 server mounted at POST /mcp (dedicated MCP credentials only)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app import __version__
from app.api.deps import get_container
from app.container import AppContainer
from app.mcp.tools import TOOLS
from app.safety.redaction import get_redactor
from app.schemas import Principal

router = APIRouter(tags=["mcp"])

MCP_PROTOCOL_VERSION = "2024-11-05"


async def _authenticate_mcp(request: Request, container: AppContainer) -> Principal:
    auth_header = request.headers.get("Authorization", "")
    token = ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    elif request.headers.get("X-MCP-Credential"):
        token = request.headers["X-MCP-Credential"].strip()

    if not token:
        raise HTTPException(
            status_code=401,
            detail={"error": {"code": "mcp_auth_required", "message": "Dedicated MCP credential required"}},
        )
    principal = await container.identity.validate_mcp_credential(token)
    if principal is None:
        raise HTTPException(
            status_code=401,
            detail={"error": {"code": "invalid_mcp_credential", "message": "Invalid or revoked MCP credential"}},
        )
    return principal


def _rpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


@router.post("/mcp")
async def mcp_endpoint(request: Request) -> dict[str, Any]:
    container = get_container(request)
    principal = await _authenticate_mcp(request, container)

    try:
        body = await request.json()
    except Exception:
        return _rpc_error(None, -32700, "Parse error: invalid JSON")

    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0":
        return _rpc_error(body.get("id") if isinstance(body, dict) else None, -32600, "Invalid JSON-RPC 2.0 request")

    req_id = body.get("id")
    method = str(body.get("method", ""))
    params = body.get("params") or {}

    if method == "initialize":
        return _rpc_result(
            req_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "serverInfo": {"name": "dedicated-agent-orchestrator-mcp", "version": __version__},
                "capabilities": {"tools": {"listChanged": False}},
            },
        )

    if method == "tools/list":
        return _rpc_result(req_id, {"tools": [t.to_mcp_schema() for t in TOOLS.values()]})

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        arguments = params.get("arguments") or {}
        tool = TOOLS.get(tool_name)
        if tool is None:
            return _rpc_error(req_id, -32601, f"Unknown MCP tool: {tool_name}")

        if not principal.has_scope(tool.required_scope):
            await container.audit.record(
                action=f"mcp.{tool_name}",
                actor=principal,
                target_type="mcp_tool",
                target_id=tool_name,
                status="denied",
                details={"required_scope": tool.required_scope.value},
            )
            return _rpc_error(
                req_id,
                -32003,
                f"Forbidden: MCP credential lacks scope '{tool.required_scope.value}'",
            )

        try:
            result = await tool.handler(container, principal, arguments)
            if tool.access == "write":
                await container.audit.record(
                    action=f"mcp.{tool_name}",
                    actor=principal,
                    target_type="mcp_tool",
                    target_id=tool_name,
                    status="success",
                    details={"arguments": get_redactor().redact_value(arguments)},
                )
            return _rpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(result, default=str)}],
                    "structuredContent": result,
                    "isError": False,
                },
            )
        except Exception as exc:
            await container.audit.record(
                action=f"mcp.{tool_name}",
                actor=principal,
                target_type="mcp_tool",
                target_id=tool_name,
                status="failure",
                details={"error": get_redactor().redact_text(str(exc))},
            )
            return _rpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": get_redactor().redact_text(str(exc))}],
                    "isError": True,
                },
            )

    return _rpc_error(req_id, -32601, f"Method not found: {method}")
