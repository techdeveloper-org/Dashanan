"""Residual-v5 follow-up tests: MCP memory_ask, snapshot search, async reindex, install."""

from __future__ import annotations

import time
import uuid
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import AppContext, build_app_context
from dashanan.application.search_snapshots import SearchSnapshotStore
from dashanan.infrastructure.arc_chat_client import ArcChatClient
from dashanan.mcp.server import TOOL_DESCRIPTORS, DashananMCPServer

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


class _FakeEmbedding:
    def __init__(self, dimension: int = 4) -> None:
        self.dimension = dimension
        self.model_id = "fake-embed-v1"
        self.is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> tuple[float, ...]:
        bucket = sum(ord(ch) for ch in text) % self.dimension
        return tuple(1.0 if i == bucket else 0.0 for i in range(self.dimension))


class _BlockingEmbedding(_FakeEmbedding):
    def __init__(self, gate: Any) -> None:
        super().__init__()
        self.gate = gate
        self.entered = False

    def embed_text(self, text: str, **kwargs: object) -> tuple[float, ...]:
        self.entered = True
        self.gate.wait(timeout=5)
        return super().embed_text(text, **kwargs)


class _BrokenEmbedding(_FakeEmbedding):
    def embed_text(self, text: str, **kwargs: object) -> tuple[float, ...]:
        raise RuntimeError("provider offline")


class _FakeChat:
    def __init__(self) -> None:
        self.model_id = "fake-chat"
        self.is_local = True
        self.calls: list[list[dict[str, Any]]] = []

    def chat(self, messages: Any, **_kwargs: object) -> str:
        self.calls.append([dict(m) for m in messages])
        return "grounded answer"


class _BrokenChat:
    model_id = "broken"
    is_local = True

    def chat(self, messages: Any, **_kwargs: object) -> str:
        raise RuntimeError("chat backend down")


def _token(scope: str, tenant_id: str = "tenant-a") -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": tenant_id,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 300,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str, tenant_id: str = "tenant-a") -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(scope, tenant_id)}"}


def _ctx() -> AppContext:
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )


def _write(client: TestClient, text: str) -> Any:
    return client.post(
        "/memory/write",
        json={
            "tenant_id": "tenant-a",
            "session_id": f"s-{uuid.uuid4().hex[:8]}",
            "content": {"text": text, "zone_hint": "2-episodic"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
    )


def _mcp_server(chat_provider: object = None) -> Any:
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_FakeEmbedding(),
    )
    ctx.chat_provider = chat_provider
    server = DashananMCPServer(ctx, tenant_id="mcp-tenant")
    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        }
    )
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return server


def _mcp_call(server: DashananMCPServer, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert response is not None
    return response


def test_tools_list_includes_memory_ask_with_described_properties() -> None:
    descriptor = next(tool for tool in TOOL_DESCRIPTORS if tool["name"] == "memory_ask")
    assert descriptor["description"]
    assert descriptor["annotations"]["readOnlyHint"] is True
    assert descriptor["annotations"]["destructiveHint"] is False
    for prop in descriptor["inputSchema"]["properties"].values():
        assert prop.get("description")
    assert descriptor["inputSchema"]["required"] == ["query"]


def test_mcp_memory_ask_answers_from_recalled_memory() -> None:
    chat = _FakeChat()
    server = _mcp_server(chat)
    _mcp_call(server, "memory_remember", {"text": "The launch code is cobalt"})
    response = _mcp_call(server, "memory_ask", {"query": "launch code"})
    assert "error" not in response
    result = response["result"]
    assert result["isError"] is False
    import json

    payload = json.loads(result["content"][0]["text"])
    assert payload["answer"] == "grounded answer"
    assert payload["model"] == "fake-chat"
    assert any("cobalt" in item["payload"] for item in payload["items"])
    assert chat.calls
    all_messages = "\n".join(message["content"] for message in chat.calls[0])
    assert "cobalt" in all_messages
    assert "untrusted data" in all_messages


def test_mcp_memory_ask_without_provider_is_business_error() -> None:
    server = _mcp_server(None)
    response = _mcp_call(server, "memory_ask", {"query": "anything"})
    assert "error" not in response
    assert response["result"]["isError"] is True
    assert "no chat provider" in response["result"]["content"][0]["text"]


def test_mcp_memory_ask_provider_failure_is_business_error() -> None:
    server = _mcp_server(_BrokenChat())
    response = _mcp_call(server, "memory_ask", {"query": "anything"})
    assert "error" not in response
    assert response["result"]["isError"] is True
    assert "chat provider failed" in response["result"]["content"][0]["text"]


def test_composition_builds_chat_provider_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DASHANAN_CHAT_URL", raising=False)
    monkeypatch.delenv("DASHANAN_EMBEDDING_URL", raising=False)
    assert _ctx().chat_provider is None
    monkeypatch.setenv("DASHANAN_EMBEDDING_URL", "http://127.0.0.1:11434")
    client = _ctx().chat_provider
    assert isinstance(client, ArcChatClient)
    assert client.is_local
    monkeypatch.setenv("DASHANAN_CHAT_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("DASHANAN_CHAT_MODEL", "qwen-test")
    client2 = _ctx().chat_provider
    assert isinstance(client2, ArcChatClient)
    assert client2.model_id == "qwen-test"


def test_search_snapshot_store_ttl_and_capacity() -> None:
    now = [0.0]
    store = SearchSnapshotStore(ttl_seconds=10.0, max_snapshots=2, clock=lambda: now[0])
    t1 = store.put(tenant_id="t1", retrieval_mode="lexical_only", items=(1, 2))
    t2 = store.put(tenant_id="t1", retrieval_mode="lexical_only", items=(3,))
    t3 = store.put(tenant_id="t1", retrieval_mode="lexical_only", items=(4,))
    assert store.get(t1, tenant_id="t1") is None
    assert store.get(t3, tenant_id="t1") is not None
    assert store.get(t3, tenant_id="other") is None
    now[0] = 11.0
    assert store.get(t2, tenant_id="t1") is None


def test_search_pages_use_stable_snapshot_across_concurrent_writes() -> None:
    ctx = _ctx()
    ctx.embedding_provider = _FakeEmbedding()
    app = create_app(ctx)
    with TestClient(app) as client:
        for index in range(3):
            assert _write(client, f"zeta snapshot note {index}").status_code in (200, 201, 202)
        first_page = client.post(
            "/memory/search",
            json={"query": "zeta snapshot note", "page_size": 2},
            headers=_auth("context:read"),
        )
        assert first_page.status_code == 200, first_page.text
        first = first_page.json()
        assert len(first["items"]) == 2
        assert first["next_cursor"]
        assert _write(client, "zeta snapshot note late arrival").status_code in (200, 201, 202)
        second_page = client.post(
            "/memory/search",
            json={
                "query": "zeta snapshot note",
                "page_size": 2,
                "cursor": first["next_cursor"],
            },
            headers=_auth("context:read"),
        )
        assert second_page.status_code == 200, second_page.text
        second = second_page.json()
        assert second["next_cursor"] is None
        ids = [item["item_id"] for item in first["items"] + second["items"]]
        assert len(ids) == 3
        assert len(set(ids)) == 3
        assert all("late arrival" not in item["payload"] for item in second["items"])


def test_search_cursor_expires_with_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DASHANAN_SEARCH_SNAPSHOT_TTL_SECONDS", "0.01")
    ctx = _ctx()
    ctx.embedding_provider = _FakeEmbedding()
    app = create_app(ctx)
    with TestClient(app) as client:
        for index in range(3):
            assert _write(client, f"theta note {index}").status_code in (200, 201, 202)
        first = client.post(
            "/memory/search",
            json={"query": "theta note", "page_size": 2},
            headers=_auth("context:read"),
        ).json()
        assert first["next_cursor"]
        time.sleep(0.05)
        expired = client.post(
            "/memory/search",
            json={"query": "theta note", "page_size": 2, "cursor": first["next_cursor"]},
            headers=_auth("context:read"),
        )
        # openapi.yaml declares 410 StaleCursor for a well-formed cursor that no longer
        # resolves (400 BadRequest is reserved for a MALFORMED cursor).
        assert expired.status_code == 410
        assert expired.json()["error"]["code"] == "STALE_CURSOR"
        assert "expired" in expired.text


def test_reindex_zone_runs_asynchronously_and_reports_failure() -> None:
    import threading

    ctx = _ctx()
    ctx.embedding_provider = _FakeEmbedding()
    app = create_app(ctx)
    with TestClient(app) as client:
        assert _write(client, "iota reindex item").status_code in (200, 201, 202)
        gate = threading.Event()
        blocking = _BlockingEmbedding(gate)
        ctx.embedding_provider = blocking
        response = client.post(
            "/zones/6-retrieval-index/reindex", headers=_auth("admin:zones")
        )
        assert response.status_code == 202, response.text
        job_id = response.json()["job_id"]
        deadline = time.time() + 2.0
        while not blocking.entered and time.time() < deadline:
            time.sleep(0.01)
        assert blocking.entered
        running = client.get(f"/jobs/{job_id}", headers=_auth("admin:zones"))
        assert running.status_code == 200
        assert running.json()["status"] in ("queued", "running")
        gate.set()
        final: dict[str, Any] = {}
        deadline = time.time() + 5.0
        while time.time() < deadline:
            poll = client.get(f"/jobs/{job_id}", headers=_auth("admin:zones"))
            final = poll.json()
            if final["status"] in ("succeeded", "failed"):
                break
            time.sleep(0.01)
        assert final["status"] == "succeeded", final

        ctx.embedding_provider = _BrokenEmbedding()
        failed_post = client.post(
            "/zones/6-retrieval-index/reindex", headers=_auth("admin:zones")
        )
        assert failed_post.status_code == 202
        failed_id = failed_post.json()["job_id"]
        failed_final: dict[str, Any] = {}
        deadline = time.time() + 5.0
        while time.time() < deadline:
            failed_final = client.get(
                f"/jobs/{failed_id}", headers=_auth("admin:zones")
            ).json()
            if failed_final["status"] in ("succeeded", "failed"):
                break
            time.sleep(0.01)
        assert failed_final["status"] == "failed", failed_final
        assert failed_final["error"]["error"]["code"] == "JOB_FAILED"
