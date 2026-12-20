"""Dashanan MCP server package (Model Context Protocol surface).

`python -m dashanan.mcp` serves Dashanan's memory engine over the MCP
JSON-RPC 2.0 protocol on stdio, so any MCP client (Claude Code, Cursor,
agent frameworks) can call `memory_remember`, `memory_recall` and
`memory_stats` against a local Shape A engine with no network dependency.
"""

from dashanan.mcp.server import (
    PROTOCOL_VERSION,
    SERVER_NAME,
    SERVER_VERSION,
    TOOL_DESCRIPTORS,
    DashananMCPServer,
    run_stdio,
)

__all__ = [
    "PROTOCOL_VERSION",
    "SERVER_NAME",
    "SERVER_VERSION",
    "TOOL_DESCRIPTORS",
    "DashananMCPServer",
    "run_stdio",
]
