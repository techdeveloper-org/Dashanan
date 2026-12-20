"""Tests for the 413 body-size cap middleware (Phase 5 hardening)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context
from dashanan.api.middleware import (
    DEFAULT_MAX_BODY_BYTES,
    BodySizeLimitMiddleware,
    max_body_bytes_from_env,
)

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


def _ctx() -> Any:
    """Build a Shape A context for API tests."""
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )


class _Recorder:
    """Minimal downstream ASGI app recording the received body."""

    def __init__(self) -> None:
        self.bodies: list[bytes] = []

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        chunks = []
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                break
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                break
        self.bodies.append(b"".join(chunks))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def _run_asgi(
    middleware: BodySizeLimitMiddleware,
    messages: list[dict[str, Any]],
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[list[dict[str, Any]], list[bytes]]:
    """Drive the middleware with scripted receive messages; return sent + bodies."""
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    pending = list(messages)

    async def receive() -> dict[str, Any]:
        if pending:
            return pending.pop(0)
        return {"type": "http.disconnect"}

    scope = {"type": "http", "method": "POST", "path": "/x", "headers": headers or []}
    asyncio.run(middleware(scope, receive, send))

    bodies: list[bytes] = []
    for message in sent:
        if message.get("type") == "http.response.body" and message.get("body"):
            bodies.append(message["body"])
    return sent, bodies


def test_declared_content_length_over_limit_returns_413() -> None:
    """Content-Length above the cap is rejected before reading any body."""
    recorder = _Recorder()
    middleware = BodySizeLimitMiddleware(recorder, max_body_bytes=10)
    sent, bodies = _run_asgi(
        middleware,
        [{"type": "http.request", "body": b"x" * 11, "more_body": False}],
        headers=[(b"content-length", b"11")],
    )
    assert sent[0]["status"] == 413
    assert json.loads(bodies[0])["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert recorder.bodies == []


def test_streamed_chunked_body_over_limit_returns_413() -> None:
    """A chunked body with no Content-Length is counted as it streams."""
    recorder = _Recorder()
    middleware = BodySizeLimitMiddleware(recorder, max_body_bytes=10)
    sent, _bodies = _run_asgi(
        middleware,
        [
            {"type": "http.request", "body": b"12345", "more_body": True},
            {"type": "http.request", "body": b"678901", "more_body": False},
        ],
    )
    assert sent[0]["status"] == 413
    assert recorder.bodies == []


def test_small_body_reaches_downstream_app_intact() -> None:
    """A body within the limit is replayed to the wrapped app byte-for-byte."""
    recorder = _Recorder()
    middleware = BodySizeLimitMiddleware(recorder, max_body_bytes=10)
    sent, _bodies = _run_asgi(
        middleware,
        [
            {"type": "http.request", "body": b"hel", "more_body": True},
            {"type": "http.request", "body": b"lo", "more_body": False},
        ],
    )
    assert sent[0]["status"] == 200
    assert recorder.bodies == [b"hello"]


def test_non_http_scope_passes_through() -> None:
    """Lifespan scopes bypass the body cap entirely."""
    recorder = _Recorder()
    middleware = BodySizeLimitMiddleware(recorder, max_body_bytes=10)
    sent, _ = _run_asgi(middleware, [{"type": "http.disconnect"}])
    assert sent[0]["status"] == 200


def test_middleware_rejects_non_positive_limit() -> None:
    """max_body_bytes must be positive."""
    with pytest.raises(ValueError):
        BodySizeLimitMiddleware(_Recorder(), max_body_bytes=0)


def test_env_default_is_used_when_unset(monkeypatch) -> None:
    """Unset DASHANAN_MAX_BODY_BYTES falls back to the documented default."""
    monkeypatch.delenv("DASHANAN_MAX_BODY_BYTES", raising=False)
    assert max_body_bytes_from_env() == DEFAULT_MAX_BODY_BYTES


def test_env_invalid_values_fail_closed(monkeypatch) -> None:
    """Non-numeric or non-positive env values raise at app construction."""
    monkeypatch.setenv("DASHANAN_MAX_BODY_BYTES", "abc")
    with pytest.raises(ValueError):
        max_body_bytes_from_env()
    monkeypatch.setenv("DASHANAN_MAX_BODY_BYTES", "0")
    with pytest.raises(ValueError):
        max_body_bytes_from_env()
    monkeypatch.setenv("DASHANAN_MAX_BODY_BYTES", "256")
    assert max_body_bytes_from_env() == 256


def test_app_returns_413_for_oversized_request_body(monkeypatch) -> None:
    """POST /memory/write over the configured cap returns the 413 envelope."""
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DASHANAN_MAX_BODY_BYTES", "64")
    app = create_app(_ctx())
    with TestClient(app) as client:
        response = client.post(
            "/memory/write",
            content=b"x" * 200,
            headers={"content-type": "application/json"},
        )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


def test_app_small_invalid_body_is_not_413(monkeypatch) -> None:
    """A small malformed body passes the cap and fails later validation."""
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DASHANAN_MAX_BODY_BYTES", "1024")
    app = create_app(_ctx())
    with TestClient(app) as client:
        response = client.post(
            "/memory/write",
            content=b"{}",
            headers={"content-type": "application/json"},
        )
    assert response.status_code != 413
