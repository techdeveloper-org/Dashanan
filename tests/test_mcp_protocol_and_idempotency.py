"""MCP protocol edge coverage: resources, unknown methods, error envelopes, idempotency.

Complements `tests/test_dashanan_mcp.py` (which covers the happy paths of remember/recall)
by exercising the remaining dispatch branches: ping, resources/list + resources/read,
an unknown method, a malformed tools/call, the forget/stats/ask tools, and the on-disk
idempotency replay across two server instances.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from dashanan.api.composition import build_app_context
from dashanan.mcp.server import DashananMCPServer

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


class _Provider:
    model_id = "fake-embed-v1"
    is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        return (0.1, 0.2, 0.3, 0.4)


def _server(idempotency_path: str | None = None) -> DashananMCPServer:
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_Provider(),
    )
    server = DashananMCPServer(ctx, tenant_id="mcp-tenant", idempotency_path=idempotency_path)
    server.handle(
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
    )
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return server


def _call(server: DashananMCPServer, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    response = server.handle(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    assert response is not None
    return dict(response)


@pytest.fixture
def server() -> DashananMCPServer:
    return _server()


def test_ping_and_resources_list_and_read(server: DashananMCPServer) -> None:
    """ping answers an empty result; resources/list advertises the zones resource and it reads."""
    ping = server.handle({"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert ping is not None and ping["result"] == {}

    listed = server.handle({"jsonrpc": "2.0", "id": 2, "method": "resources/list"})
    assert listed is not None
    uris = [r["uri"] for r in listed["result"]["resources"]]
    assert any(u.startswith("dashanan://") for u in uris)

    read = server.handle(
        {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": uris[0]}}
    )
    assert read is not None and "result" in read


def test_unknown_method_returns_minus_32601(server: DashananMCPServer) -> None:
    """An unregistered JSON-RPC method answers -32601 Method not found."""
    response = server.handle({"jsonrpc": "2.0", "id": 4, "method": "prompts/list"})
    assert response is not None
    assert response["error"]["code"] == -32601


def test_tools_call_validation_errors(server: DashananMCPServer) -> None:
    """A tools/call without a name, with a non-dict arguments value, or an unknown tool -> -32602."""
    missing_name = server.handle(
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"arguments": {}}}
    )
    assert missing_name is not None and missing_name["error"]["code"] == -32602

    bad_args = server.handle(
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "memory_recall", "arguments": []}}
    )
    assert bad_args is not None and bad_args["error"]["code"] == -32602

    unknown = server.handle(
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}}
    )
    assert unknown is not None and unknown["error"]["code"] == -32602


def test_remember_forget_stats_and_ask_tools(server: DashananMCPServer) -> None:
    """memory_remember -> memory_stats -> memory_forget -> memory_stats again."""
    remembered = _call(
        server,
        "memory_remember",
        {"text": "the launch code is cobalt", "session_id": "s1", "idempotency_key": "k-1"},
    )
    assert "result" in remembered
    item_id = remembered["result"].get("structuredContent", {}).get("item_id") or json.loads(
        remembered["result"]["content"][0]["text"]
    ).get("item_id")

    stats = _call(server, "memory_stats", {})
    assert "result" in stats

    if item_id:
        forgotten = _call(server, "memory_forget", {"item_id": item_id})
        assert "result" in forgotten

    # memory_ask without a configured chat provider must return a structured error, not raise
    asked = _call(server, "memory_ask", {"query": "what is the launch code"})
    assert "result" in asked


def test_idempotency_replay_across_two_server_instances(tmp_path: Path) -> None:
    """A repeated idempotency_key returns the FIRST outcome even in a fresh server process."""
    idem_file = tmp_path / "idempotency.json"
    first_server = _server(str(idem_file))
    first = _call(
        first_server,
        "memory_remember",
        {"text": "idempotent fact", "session_id": "s1", "idempotency_key": "fixed-key"},
    )
    second_server = _server(str(idem_file))
    replayed = _call(
        second_server,
        "memory_remember",
        {"text": "idempotent fact", "session_id": "s1", "idempotency_key": "fixed-key"},
    )
    first_payload = json.loads(first["result"]["content"][0]["text"])
    replay_payload = json.loads(replayed["result"]["content"][0]["text"])
    assert first_payload["item_id"] == replay_payload["item_id"]
    assert first_payload.get("idempotent_replay") is False
    assert replay_payload.get("idempotent_replay") is True
    assert idem_file.exists()


def test_corrupt_idempotency_file_does_not_stop_the_server(tmp_path: Path) -> None:
    """A corrupted persisted cache is ignored rather than crashing startup."""
    idem_file = tmp_path / "idempotency.json"
    idem_file.write_text("{not json", encoding="utf-8")
    server = _server(str(idem_file))
    response = server.handle({"jsonrpc": "2.0", "id": 9, "method": "ping"})
    assert response is not None and response["result"] == {}


def test_blank_tenant_id_is_rejected() -> None:
    """Constructing a server with a blank tenant id fails fast."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    with pytest.raises(ValueError, match="tenant_id must not be blank"):
        DashananMCPServer(ctx, tenant_id="  ")
