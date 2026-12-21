"""Tests for the Dashanan MCP server (dashanan.mcp): protocol + tools."""

from __future__ import annotations

import io
import json
from collections.abc import Sequence
from typing import Any

from dashanan.api.composition import build_app_context
from dashanan.mcp.server import TOOL_DESCRIPTORS, DashananMCPServer, run_stdio

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


class _FakeProvider:
    """Deterministic embedding provider double."""

    model_id = "fake-embed-v1"
    is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Return a fixed 4-d vector."""
        return (0.25, 0.5, 0.75, 1.0)


def _server(provider: object = None, tenant_id: str = "mcp-tenant") -> DashananMCPServer:
    """Build an MCP server over a Shape A context."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=provider,
    )
    server = DashananMCPServer(ctx, tenant_id=tenant_id)
    server.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return server


def _call(server: DashananMCPServer, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Send a tools/call request and return the parsed JSON-RPC response."""
    response = server.handle(
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    assert response is not None
    return response


def _tool_payload(response: dict[str, Any]) -> dict[str, Any]:
    """Decode the JSON payload inside a successful tools/call result."""
    result = response["result"]
    assert result["isError"] is False
    return json.loads(result["content"][0]["text"])


def test_initialize_handshake_advertises_tools_capability() -> None:
    """initialize answers protocolVersion, capabilities and serverInfo."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )
    server = DashananMCPServer(ctx, tenant_id="mcp-tenant")
    response = server.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
    )
    assert response is not None
    result = response["result"]
    assert result["protocolVersion"] == "2025-03-26"
    assert "tools" in result["capabilities"]
    assert "resources" in result["capabilities"]
    assert result["serverInfo"]["name"] == "dashanan-memory"


def test_initialized_notification_gets_no_response() -> None:
    """A notification (no id) never produces a JSON-RPC response."""
    server = _server()
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_unknown_method_returns_method_not_found_error() -> None:
    """An unknown method is a protocol-level JSON-RPC error (-32601)."""
    server = _server()
    response = server.handle({"jsonrpc": "2.0", "id": 2, "method": "does/not/exist"})
    assert response is not None and response["error"]["code"] == -32601


def test_tools_list_carries_descriptions_and_annotations() -> None:
    """Every tool has a description, described properties, and annotation hints."""
    server = _server()
    response = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert response is not None
    tools = response["result"]["tools"]
    assert [tool["name"] for tool in tools] == [
        "memory_remember",
        "memory_recall",
        "memory_forget",
        "memory_ask",
        "memory_stats",
    ]
    by_name = {tool["name"]: tool for tool in tools}
    for tool in tools:
        assert tool["description"]
        assert "annotations" in tool
    for prop in by_name["memory_remember"]["inputSchema"]["properties"].values():
        assert prop.get("description")
    assert by_name["memory_recall"]["annotations"]["readOnlyHint"] is True
    assert by_name["memory_remember"]["annotations"]["destructiveHint"] is False


def test_remember_stores_item_and_indexes_it_when_provider_bound() -> None:
    """memory_remember writes an episode, records provenance and indexes it."""
    server = _server(provider=_FakeProvider())
    payload = _tool_payload(
        _call(server, "memory_remember", {"text": "The launch code is cobalt"})
    )
    assert payload["zone"] == "episodic"
    assert payload["indexed"] is True
    assert payload["idempotent_replay"] is False
    assert payload["item_id"] and isinstance(payload["item_id"], str)


def test_remember_idempotency_key_replays_original_outcome() -> None:
    """A retry with the same idempotency_key returns the original item, not a new write."""
    server = _server()
    first = _tool_payload(
        _call(server, "memory_remember", {"text": "buy milk", "idempotency_key": "k-1"})
    )
    second = _tool_payload(
        _call(server, "memory_remember", {"text": "buy milk", "idempotency_key": "k-1"})
    )
    assert second["item_id"] == first["item_id"]
    assert second["idempotent_replay"] is True


def test_remember_blank_text_is_a_business_error_not_a_protocol_error() -> None:
    """A blank text is reported as isError: true inside a valid result."""
    server = _server()
    response = _call(server, "memory_remember", {"text": "   "})
    assert "error" not in response
    assert response["result"]["isError"] is True


def test_missing_required_argument_is_a_protocol_error() -> None:
    """A missing required argument is a JSON-RPC -32602 Invalid params."""
    server = _server()
    response = _call(server, "memory_remember", {})
    assert "error" in response and response["error"]["code"] == -32602


def test_recall_returns_the_remembered_text() -> None:
    """memory_recall assembles context that includes a remembered item."""
    server = _server(provider=_FakeProvider())
    _call(server, "memory_remember", {"text": "The launch code is cobalt", "session_id": "s1"})
    payload = _tool_payload(_call(server, "memory_recall", {"query": "launch code", "session_id": "s1"}))
    assert payload["degraded"] is False
    assert any("cobalt" in item["payload"] for item in payload["items"])


def test_stats_reports_shape_and_zone_counts() -> None:
    """memory_stats reports shape_a and per-zone counts after a write."""
    server = _server()
    _call(server, "memory_remember", {"text": "remember this"})
    payload = _tool_payload(_call(server, "memory_stats", {}))
    assert payload["shape"] == "shape_a"
    assert payload["zone_counts"]["episodic"] >= 1
    assert payload["zone_counts"]["provenance"] >= 1


def test_run_stdio_answers_requests_and_skips_notifications() -> None:
    """The stdio loop writes one line per request and none for notifications."""
    server = _server()
    stdin = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n"
    )
    stdout = io.StringIO()
    run_stdio(server, stdin=stdin, stdout=stdout)
    lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert len(lines) == 2
    assert lines[0]["id"] == 1 and "result" in lines[0]
    assert lines[1]["id"] == 2 and len(lines[1]["result"]["tools"]) == len(TOOL_DESCRIPTORS)
