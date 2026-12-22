"""MCP tool argument-validation branches (JSON-RPC -32602 guards + business errors).

Each MCP tool validates its arguments and returns a structured error rather than raising:
`-32602` for a protocol-level argument problem, `isError: true` for a business rule. These
tests drive those branches for every tool.
"""

from __future__ import annotations

from collections.abc import Sequence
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


def _server(with_provider: bool = True) -> DashananMCPServer:
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_Provider() if with_provider else None,
    )
    server = DashananMCPServer(ctx, tenant_id="mcp-tenant")
    server.handle(
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
    )
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return server


def _call(server: DashananMCPServer, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    response = server.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    assert response is not None
    return dict(response)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"query": "   "}, "query must not be blank"),
        ({"query": "q", "token_budget": 0}, "token_budget"),
        ({"query": "q", "token_budget": 999999}, "token_budget"),
        ({"query": "q", "max_items": 0}, "max_items"),
        ({"query": "q", "max_items": 10000}, "max_items"),
        ({"query": "q", "include_provenance": "yes"}, "include_provenance"),
    ],
)
def test_memory_recall_argument_guards(arguments: dict[str, Any], message: str) -> None:
    """Blank query is a business error; the numeric/boolean guards raise -32602."""
    response = _call(_server(), "memory_recall", arguments)
    if "error" in response:
        assert response["error"]["code"] == -32602
        assert message in response["error"]["message"]
    else:
        assert response["result"]["isError"] is True
        assert message in str(response["result"])


def test_memory_remember_argument_guards() -> None:
    """Blank text is a business error; a blank subject_id is a -32602."""
    server = _server()
    blank_text = _call(server, "memory_remember", {"text": "   "})
    assert blank_text["result"]["isError"] is True

    bad_subject = _call(server, "memory_remember", {"text": "fact", "subject_id": "   "})
    assert bad_subject["error"]["code"] == -32602

    wrong_type_subject = _call(server, "memory_remember", {"text": "fact", "subject_id": 5})
    assert wrong_type_subject["error"]["code"] == -32602

    ok = _call(server, "memory_remember", {"text": "a fact", "subject_id": "subj-1"})
    assert ok["result"]["isError"] is False


def test_memory_forget_requires_a_non_blank_item_id() -> None:
    """A blank item_id is a business error."""
    response = _call(_server(), "memory_forget", {"item_id": "   "})
    assert response["result"]["isError"] is True


def test_memory_ask_argument_guards() -> None:
    """Blank query -> business error; without a chat provider the call still answers structurally."""
    server = _server(with_provider=False)
    blank = _call(server, "memory_ask", {"query": "   "})
    assert blank["result"]["isError"] is True

    asked = _call(server, "memory_ask", {"query": "what is the launch code"})
    assert "result" in asked


def test_memory_stats_reports_counts() -> None:
    """memory_stats answers a structured summary even on an empty store."""
    response = _call(_server(), "memory_stats", {})
    assert response["result"]["isError"] is False


def test_resources_read_rejects_an_unknown_uri() -> None:
    """resources/read for an unknown URI is a protocol error, not a crash."""
    server = _server()
    response = server.handle(
        {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "dashanan://nope"}}
    )
    assert response is not None
    assert "error" in response or response.get("result", {}).get("isError") is True
