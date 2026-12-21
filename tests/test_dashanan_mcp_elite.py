"""Elite-prompt MCP tests: init gate, forget, resources, audit, persisted idempotency."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dashanan.api.composition import build_app_context
from dashanan.application.audit_log import AuditLogger
from dashanan.mcp.server import DashananMCPServer

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


class _LocalProvider:
    """Local embedding double."""

    model_id = "fake-embed-v1"
    is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Return a fixed 4-d vector."""
        return (0.25, 0.5, 0.75, 1.0)


def _raw_server(tmp_path: Path, **kwargs: Any) -> DashananMCPServer:
    """Build a server that has NOT been initialized yet."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=kwargs.pop("provider", _LocalProvider()),
    )
    audit = kwargs.pop("audit_logger", AuditLogger(path=str(tmp_path / "audit.jsonl")))
    return DashananMCPServer(ctx, tenant_id="tenant-mcp", audit_logger=audit, **kwargs)


def _init(server: DashananMCPServer) -> None:
    """Complete the MCP initialize handshake."""
    server.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})


def _call(server: DashananMCPServer, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Send one tools/call request."""
    response = server.handle(
        {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    assert response is not None
    return response


def _payload(response: dict[str, Any]) -> dict[str, Any]:
    """Decode the JSON payload of a successful tool result."""
    assert response["result"]["isError"] is False, response
    return json.loads(response["result"]["content"][0]["text"])


def test_request_before_initialize_is_rejected_with_not_initialized(tmp_path: Path) -> None:
    """tools/list before initialize returns -32002, not a tool list."""
    server = _raw_server(tmp_path)
    response = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert response is not None and response["error"]["code"] == -32002


def test_initialize_request_alone_does_not_unlock_tools(tmp_path: Path) -> None:
    """The notification must arrive before tool calls are accepted."""
    server = _raw_server(tmp_path)
    server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    blocked = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert blocked is not None and blocked["error"]["code"] == -32002
    _init(server)
    allowed = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert allowed is not None and "result" in allowed


def test_resources_list_and_read_serve_dashanan_zones(tmp_path: Path) -> None:
    """resources/list advertises dashanan://zones and resources/read returns counts."""
    server = _raw_server(tmp_path)
    _init(server)
    listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "resources/list"})
    assert listed is not None
    resources = listed["result"]["resources"]
    assert resources[0]["uri"] == "dashanan://zones"
    assert resources[0]["mimeType"] == "application/json"
    read = server.handle(
        {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "dashanan://zones"}}
    )
    assert read is not None
    payload = json.loads(read["result"]["contents"][0]["text"])
    assert "zone_counts" in payload
    unknown = server.handle(
        {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "dashanan://nope"}}
    )
    assert unknown is not None and unknown["error"]["code"] == -32602


def test_memory_forget_removes_remembered_item_and_is_idempotent(tmp_path: Path) -> None:
    """memory_forget deletes the item from episodic and retrieval index."""
    server = _raw_server(tmp_path)
    _init(server)
    remembered = _payload(_call(server, "memory_remember", {"text": "The secret is 42", "session_id": "s1"}))
    item_id = remembered["item_id"]
    first = _payload(_call(server, "memory_forget", {"item_id": item_id}))
    assert first["forgotten"] is True
    assert first["removed_from_episodic"] is True
    second = _payload(_call(server, "memory_forget", {"item_id": item_id}))
    assert second["forgotten"] is False
    recall = _payload(_call(server, "memory_recall", {"query": "secret", "session_id": "s1"}))
    assert all("The secret is 42" not in item["payload"] for item in recall["items"])


def test_memory_forget_annotations_are_destructive(tmp_path: Path) -> None:
    """The forget descriptor declares destructiveHint true."""
    from dashanan.mcp.server import TOOL_DESCRIPTORS

    descriptor = next(tool for tool in TOOL_DESCRIPTORS if tool["name"] == "memory_forget")
    assert descriptor["annotations"]["destructiveHint"] is True
    assert descriptor["annotations"]["readOnlyHint"] is False


def test_audit_log_hashes_actor_and_never_contains_raw_text(tmp_path: Path) -> None:
    """Audit entries carry hashed actor, route and outcome; raw text is absent."""
    audit_path = tmp_path / "audit.jsonl"
    server = _raw_server(tmp_path, audit_logger=AuditLogger(path=str(audit_path), salt="s"))
    _init(server)
    _call(server, "memory_remember", {"text": "private launch code cobalt"})
    lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert lines
    entry = lines[-1]
    assert entry["route"] == "mcp.tools.call.memory_remember"
    assert entry["outcome"] == "ok"
    assert entry["actor"] != "tenant-mcp"
    assert len(entry["actor"]) == 16
    raw = audit_path.read_text(encoding="utf-8")
    assert "cobalt" not in raw and "tenant-mcp" not in raw


def test_idempotency_outcome_survives_restart_via_file(tmp_path: Path) -> None:
    """A replay on a new server instance with the same file returns the original item."""
    idem_path = tmp_path / "idem.json"
    first_server = _raw_server(tmp_path, idempotency_path=str(idem_path))
    _init(first_server)
    first = _payload(
        _call(first_server, "memory_remember", {"text": "buy milk", "idempotency_key": "k-persist"})
    )
    second_server = _raw_server(tmp_path, idempotency_path=str(idem_path))
    _init(second_server)
    replay = _payload(
        _call(second_server, "memory_remember", {"text": "buy milk", "idempotency_key": "k-persist"})
    )
    assert replay["item_id"] == first["item_id"]
    assert replay["idempotent_replay"] is True
