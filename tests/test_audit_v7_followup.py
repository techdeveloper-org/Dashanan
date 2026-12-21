"""Audit v7 follow-up tests: colon ids, MCP HTTP auth, Qdrant/OpenSearch adapters."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jwt
import pytest

from dashanan.api.composition import AppContext, build_app_context
from dashanan.application.audit_log import AuditLogger
from dashanan.application.zone6_projection import rebuild_zone6_from_sources
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.ports import ZoneQuery
from dashanan.mcp.http_transport import build_http_server
from dashanan.mcp.server import DashananMCPServer, build_token_validator

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


class _FakeEmbedding:
    model_id = "fake-embed-v1"
    is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> tuple[float, ...]:
        bucket = sum(ord(ch) for ch in text) % 4
        return tuple(1.0 if i == bucket else 0.0 for i in range(4))


def _ctx() -> AppContext:
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_FakeEmbedding(),
    )


def test_zone6_projection_encodes_and_decodes_colon_episode_ids() -> None:
    ctx = _ctx()
    episode = Episode(
        tenant_id="t1",
        session_id="s1",
        episode_id="t1:s1:0",
        seq=0,
        occurred_at=_NOW,
        written_at=_NOW,
        payload="episode with deterministic colon id",
        actors=("user",),
        token_count=8,
        state=EpisodeState.ACTIVE,
    )
    ctx.shape_a_episodic.append(episode)
    outcome = rebuild_zone6_from_sources(ctx, tenant_id="t1", force=True)
    assert outcome["reindexed"] == 1
    assert outcome["errors"] == 0
    snapshot = ctx.shape_a_retrieval_index.catalog_snapshot("t1")
    assert [entry["item_id"] for entry in snapshot] == ["t1:s1:0"]
    hits = ctx.shape_a_retrieval_index.fetch(
        ZoneQuery(
            tenant_id="t1",
            task="episode deterministic colon",
            query_embedding=(0.25, 0.25, 0.25, 0.25),
            max_items=5,
            min_provenance_conf=0.0,
        )
    )
    assert [item.item_id for item in hits] == ["t1:s1:0"]
    assert ctx.shape_a_retrieval_index.item_vector("t1", "t1:s1:0") is not None
    assert ctx.shape_a_retrieval_index.item_model_id("t1", "t1:s1:0") == "fake-embed-v1"
    ctx.shape_a_retrieval_index.delete_item("t1", "t1:s1:0")
    assert ctx.shape_a_retrieval_index.catalog_snapshot("t1") == []


def _jwt_token(
    tenant_id: str, *, scope: str = "mcp:access", ttl_seconds: int = 300
) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": tenant_id,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + ttl_seconds,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _post_auth(
    base: str,
    payload: dict[str, Any],
    *,
    session: str | None = None,
    token: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], Any]:
    headers = {"Content-Type": "application/json"}
    if session is not None:
        headers["Mcp-Session-Id"] = session
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if extra_headers:
        headers.update(extra_headers)
    request = urllib.request.Request(
        base + "/mcp",
        data=json.dumps(payload).encode(),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        raw = response.read()
        return (
            response.status,
            {k.lower(): v for k, v in response.headers.items()},
            json.loads(raw) if raw else None,
        )


def _initialize_auth(base: str, token: str, extra: dict[str, str] | None = None) -> str:
    status, headers, body = _post_auth(
        base,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        },
        token=token,
        extra_headers=extra,
    )
    assert status == 200 and body is not None
    session = headers.get("mcp-session-id")
    assert session
    _post_auth(
        base,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        session=session,
        token=token,
        extra_headers=extra,
    )
    return session


@pytest.fixture
def auth_http(tmp_path: Path) -> Any:
    ctx = _ctx()
    primary = DashananMCPServer(
        ctx,
        tenant_id="tenant-a",
        audit_logger=AuditLogger(path=str(tmp_path / "auth-audit.jsonl")),
    )
    validator = build_token_validator(ctx, required_scope="mcp:access")
    server = build_http_server(
        primary,
        host="127.0.0.1",
        port=0,
        tenant_ids=["tenant-a", "tenant-b"],
        token_validator=validator,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_mcp_http_auth_requires_valid_bearer_token(auth_http: str) -> None:
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post_auth(
            auth_http,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
    assert excinfo.value.code == 401
    wrong_scope = _jwt_token("tenant-a", scope="context:read")
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post_auth(
            auth_http,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            token=wrong_scope,
        )
    assert excinfo.value.code == 401
    expired = _jwt_token("tenant-a", ttl_seconds=-10)
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post_auth(
            auth_http,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            token=expired,
        )
    assert excinfo.value.code == 401


def test_mcp_http_auth_binds_session_and_tenant_from_token(auth_http: str) -> None:
    token_a = _jwt_token("tenant-a")
    token_b = _jwt_token("tenant-b")
    token_c = _jwt_token("tenant-c")
    session_a = _initialize_auth(auth_http, token_a)
    session_b = _initialize_auth(auth_http, token_b)
    assert session_a != session_b
    status, _headers, _body = _post_auth(
        auth_http,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "memory_remember", "arguments": {"text": "alpha secret"}},
        },
        session=session_a,
        token=token_a,
    )
    assert status == 200
    _post_auth(
        auth_http,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "memory_remember", "arguments": {"text": "beta secret"}},
        },
        session=session_b,
        token=token_b,
    )
    recall_b = _post_auth(
        auth_http,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "memory_recall", "arguments": {"query": "secret"}},
        },
        session=session_b,
        token=token_b,
    )[2]
    payload_b = json.loads(recall_b["result"]["content"][0]["text"])
    assert [item["payload"] for item in payload_b["items"]] == ["beta secret"]
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post_auth(
            auth_http,
            {"jsonrpc": "2.0", "id": 5, "method": "tools/list"},
            session=session_a,
            token=token_b,
        )
    assert excinfo.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post_auth(
            auth_http,
            {"jsonrpc": "2.0", "id": 6, "method": "tools/list"},
            session=session_a,
            token=token_a,
            extra_headers={"X-Dashanan-Tenant": "tenant-b"},
        )
    assert excinfo.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _post_auth(
            auth_http,
            {"jsonrpc": "2.0", "id": 7, "method": "initialize", "params": {}},
            token=token_c,
        )
    assert excinfo.value.code == 403
    delete_bad = urllib.request.Request(
        auth_http + "/mcp",
        headers={"Mcp-Session-Id": session_a, "Authorization": f"Bearer {token_b}"},
        method="DELETE",
    )
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(delete_bad, timeout=5)
    assert excinfo.value.code == 403
    delete_ok = urllib.request.Request(
        auth_http + "/mcp",
        headers={"Mcp-Session-Id": session_a, "Authorization": f"Bearer {token_a}"},
        method="DELETE",
    )
    with urllib.request.urlopen(delete_ok, timeout=5) as response:
        assert response.status == 200


def _token(tenant_id: str, *, scope: str = "mcp:access", ttl: int = 300) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": tenant_id,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + ttl,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _http_post(
    base: str,
    payload: dict[str, Any],
    *,
    token: str | None = None,
    session: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], Any]:
    request_headers = {"Content-Type": "application/json"}
    if token is not None:
        request_headers["Authorization"] = f"Bearer {token}"
    if session is not None:
        request_headers["Mcp-Session-Id"] = session
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(
        base + "/mcp",
        data=json.dumps(payload).encode(),
        headers=request_headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        raw = response.read()
        return (
            response.status,
            {k.lower(): v for k, v in response.headers.items()},
            json.loads(raw) if raw else None,
        )


@pytest.fixture
def auth_http_server(tmp_path: Path) -> Any:
    ctx = _ctx()
    base_mcp = DashananMCPServer(
        ctx,
        tenant_id="tenant-a",
        audit_logger=AuditLogger(path=str(tmp_path / "audit.jsonl")),
    )
    validator = build_token_validator(ctx, required_scope="mcp:access")
    server = build_http_server(
        base_mcp,
        host="127.0.0.1",
        port=0,
        tenant_ids=["tenant-a", "tenant-b"],
        token_validator=validator,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _initialize_with_token(base: str, token: str) -> str:
    status, headers, body = _http_post(
        base,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        },
        token=token,
    )
    assert status == 200 and body is not None
    session = headers["mcp-session-id"]
    assert _http_post(
        base,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        token=token,
        session=session,
    )[0] == 202
    return session


def test_http_auth_requires_valid_bearer_token(auth_http_server: str) -> None:
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _http_post(
            auth_http_server,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
    assert excinfo.value.code == 401
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _http_post(
            auth_http_server,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            token=_token("tenant-a", scope="context:read"),
        )
    assert excinfo.value.code == 401
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _http_post(
            auth_http_server,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            token=_token("tenant-a", ttl=-10),
        )
    assert excinfo.value.code == 401


def test_http_auth_derives_tenant_from_token_and_isolates_sessions(
    auth_http_server: str,
) -> None:
    token_a = _token("tenant-a")
    token_b = _token("tenant-b")
    session_a = _initialize_with_token(auth_http_server, token_a)
    session_b = _initialize_with_token(auth_http_server, token_b)
    assert session_a != session_b
    status, _headers, _body = _http_post(
        auth_http_server,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "memory_remember", "arguments": {"text": "auth alpha fact"}},
        },
        token=token_a,
        session=session_a,
    )
    assert status == 200
    recall_b = _http_post(
        auth_http_server,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "memory_recall", "arguments": {"query": "auth alpha fact"}},
        },
        token=token_b,
        session=session_b,
    )[2]
    payload_b = json.loads(recall_b["result"]["content"][0]["text"])
    assert payload_b["items"] == []
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _http_post(
            auth_http_server,
            {"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
            token=token_b,
            session=session_a,
        )
    assert excinfo.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _http_post(
            auth_http_server,
            {"jsonrpc": "2.0", "id": 5, "method": "tools/list"},
            token=token_a,
            session=session_a,
            headers={"X-Dashanan-Tenant": "tenant-b"},
        )
    assert excinfo.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _initialize_with_token(auth_http_server, _token("tenant-c"))
    assert excinfo.value.code == 403
    delete_bad = urllib.request.Request(
        auth_http_server + "/mcp",
        headers={"Mcp-Session-Id": session_a, "Authorization": f"Bearer {token_b}"},
        method="DELETE",
    )
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(delete_bad, timeout=5)
    assert excinfo.value.code == 403
    delete_ok = urllib.request.Request(
        auth_http_server + "/mcp",
        headers={"Mcp-Session-Id": session_a, "Authorization": f"Bearer {token_a}"},
        method="DELETE",
    )
    with urllib.request.urlopen(delete_ok, timeout=5) as response:
        assert response.status == 200
