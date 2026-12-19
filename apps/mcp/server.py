"""JSON-RPC 2.0 MCP HTTP dispatcher + optional FastMCP SDK adapter."""

from __future__ import annotations

import json
from typing import Any, Callable

from apps.db.store import DatabaseStore
from apps.mcp.oauth import authenticate_bearer_token
from apps.mcp.tools import call_mcp_tool, list_tools_for_scopes


def _rpc_error(rpc_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}


def dispatch_mcp_rpc(
    store: DatabaseStore,
    authorization_header: str | None,
    rpc_payload: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """Authenticate OAuth Bearer token and execute MCP JSON-RPC 2.0 request."""
    rpc_id = rpc_payload.get("id")
    auth_hdr = (authorization_header or "").strip()
    if not auth_hdr.lower().startswith("bearer "):
        return (401, _rpc_error(rpc_id, -32001, "missing_bearer_token"))

    raw_token = auth_hdr[7:].strip()
    auth_res = authenticate_bearer_token(store, raw_token)
    if auth_res is None:
        return (401, _rpc_error(rpc_id, -32001, "invalid_or_expired_bearer_token"))

    user, granted_scopes = auth_res
    method = str(rpc_payload.get("method") or "")
    params = rpc_payload.get("params") or {}

    if method == "initialize":
        return (
            200,
            {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "serverInfo": {"name": "moa-mini-mcp", "version": "0.2.0"},
                    "capabilities": {"tools": {}},
                },
            },
        )

    if method == "tools/list":
        return (
            200,
            {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {"tools": list_tools_for_scopes(granted_scopes)},
            },
        )

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return (400, _rpc_error(rpc_id, -32602, "arguments must be an object"))
        try:
            tool_result = call_mcp_tool(store, user, granted_scopes, tool_name, arguments)
        except PermissionError as exc:
            return (403, _rpc_error(rpc_id, -32003, str(exc)))
        except ValueError as exc:
            return (400, _rpc_error(rpc_id, -32602, str(exc)))

        return (
            200,
            {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(tool_result, ensure_ascii=False)}],
                    "structuredContent": tool_result,
                    "isError": False,
                },
            },
        )

    return (404, _rpc_error(rpc_id, -32601, f"method_not_found:{method}"))


def build_fastmcp_adapter(
    store: DatabaseStore,
    resolve_token_fn: Callable[[], str | None],
) -> Any:
    """Create a FastMCP instance exposing the 6 scoped tools when mcp SDK is installed."""
    from mcp.server.fastmcp import FastMCP  # type: ignore

    mcp = FastMCP("moa-mini-mcp")

    def _run_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        auth_res = authenticate_bearer_token(store, resolve_token_fn())
        if auth_res is None:
            raise PermissionError("deny:invalid_or_expired_bearer_token")
        user, scopes = auth_res
        return call_mcp_tool(store, user, scopes, name, arguments)

    @mcp.tool()
    def archive_search(query: str = "", source_type: str = "", limit: int = 10) -> dict[str, Any]:
        return _run_tool("archive_search", {"query": query, "source_type": source_type or None, "limit": limit})

    @mcp.tool()
    def kpi_query(kind: str = "dental", entity_id: str = "") -> dict[str, Any]:
        return _run_tool("kpi_query", {"kind": kind, "entity_id": entity_id or None})

    @mcp.tool()
    def report_snapshot_get(snapshot_id: str = "", report_type: str = "") -> dict[str, Any]:
        return _run_tool("report_snapshot_get", {"snapshot_id": snapshot_id or None, "report_type": report_type or None})

    @mcp.tool()
    def feedback_submit(note: str, tag: str = "narrative", domain: str = "mso", report_id: str = "") -> dict[str, Any]:
        return _run_tool("feedback_submit", {"note": note, "tag": tag, "domain": domain, "report_id": report_id or None})

    @mcp.tool()
    def evolve_status_list() -> dict[str, Any]:
        return _run_tool("evolve_status_list", {})

    @mcp.tool()
    def ir_lineage_verify(snapshot_id: str = "") -> dict[str, Any]:
        return _run_tool("ir_lineage_verify", {"snapshot_id": snapshot_id or None})

    return mcp
