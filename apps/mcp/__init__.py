"""OAuth 2.1 + PKCE and scoped 6-tool FastMCP adapter package."""

from apps.mcp.oauth import (
    VALID_MCP_SCOPES,
    authenticate_bearer_token,
    compute_pkce_s256,
    create_authorization_code,
    exchange_code_for_token,
    revoke_oauth_token,
)
from apps.mcp.server import build_fastmcp_adapter, dispatch_mcp_rpc
from apps.mcp.tools import MCP_TOOL_SPECS, call_mcp_tool, list_tools_for_scopes

__all__ = [
    "MCP_TOOL_SPECS",
    "VALID_MCP_SCOPES",
    "authenticate_bearer_token",
    "build_fastmcp_adapter",
    "call_mcp_tool",
    "compute_pkce_s256",
    "create_authorization_code",
    "dispatch_mcp_rpc",
    "exchange_code_for_token",
    "list_tools_for_scopes",
    "revoke_oauth_token",
]
