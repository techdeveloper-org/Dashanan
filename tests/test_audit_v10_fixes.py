"""Audit v10 fixes: readyz real adapter state, budget cap, JSON logs."""

from __future__ import annotations

import io
import json
import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context
from dashanan.application.context_assembly_request import ContextAssemblyRequest
from dashanan.infrastructure.redis_working_memory_repository import (
    RedisWorkingMemoryRepository,
)
from dashanan.infrastructure.structured_logging import (
    JsonLogFormatter,
    configure_structured_logging,
)

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


def _ctx() -> Any:
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=None,
    )


def test_readyz_marks_retrieval_index_down_when_adapter_unhealthy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx()
    monkeypatch.setattr(
        ctx.shape_a_retrieval_index, "is_available", lambda: False
    )
    app = create_app(ctx)
    with TestClient(app) as client:
        response = client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["ready"] is False
    assert body["adapters"]["retrieval_index"] == "down"


def test_readyz_marks_consolidation_down_when_object_store_unhealthy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx()
    monkeypatch.setattr(ctx.zone8_object_store, "is_available", lambda: False)
    app = create_app(ctx)
    with TestClient(app) as client:
        response = client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["adapters"]["consolidation"] == "down"


def test_redis_working_is_available_ping_and_failure() -> None:
    class _PingClient:
        def __init__(self, reply: Any, fail: bool = False) -> None:
            self.reply = reply
            self.fail = fail

        def execute(self, *parts: str) -> Any:
            assert parts == ("PING",)
            if self.fail:
                raise ConnectionError("down")
            return self.reply

    class _Clock:
        def now(self) -> Any:
            import datetime as dt

            return dt.datetime(2026, 1, 1, tzinfo=dt.UTC)

    repo = RedisWorkingMemoryRepository(
        "redis://unused", _Clock(), client=_PingClient("PONG")
    )
    assert repo.is_available() is True
    down = RedisWorkingMemoryRepository(
        "redis://unused", _Clock(), client=_PingClient("NO", fail=True)
    )
    assert down.is_available() is False
    wrong = RedisWorkingMemoryRepository(
        "redis://unused", _Clock(), client=_PingClient("NO")
    )
    assert wrong.is_available() is False


def test_context_assembly_request_enforces_token_budget_cap() -> None:
    ok = ContextAssemblyRequest(
        tenant_id="t1", session_id="s1", task="hi", token_budget=262_144
    )
    assert ok.token_budget == 262_144
    with pytest.raises(ValueError):
        ContextAssemblyRequest(
            tenant_id="t1", session_id="s1", task="hi", token_budget=262_145
        )
    with pytest.raises(ValueError):
        ContextAssemblyRequest(
            tenant_id="t1", session_id="s1", task="hi", token_budget=0
        )


def test_json_log_formatter_emits_structured_fields() -> None:
    stream = io.StringIO()
    record = logging.LogRecord(
        name="dashanan.audit",
        level=logging.WARNING,
        pathname="x.py",
        lineno=1,
        msg="tool call",
        args=(),
        exc_info=None,
    )
    record.route = "mcp.tools.call.memory_remember"
    record.actor = "hashed-actor"
    record.outcome = "ok"
    stream_handler = logging.StreamHandler(stream)
    stream_handler.setFormatter(JsonLogFormatter())
    logger = logging.getLogger("dashanan.test.structured")
    logger.propagate = False
    logger.addHandler(stream_handler)
    try:
        logger.warning("tool call", extra={"route": record.route, "actor": record.actor, "outcome": "ok"})
    finally:
        logger.removeHandler(stream_handler)
    payload = json.loads(stream.getvalue().strip())
    assert payload["level"] == "WARNING"
    assert payload["message"] == "tool call"
    assert payload["route"] == "mcp.tools.call.memory_remember"
    assert payload["actor"] == "hashed-actor"
    assert payload["outcome"] == "ok"
    assert "timestamp" in payload


def test_configure_structured_logging_is_idempotent_and_restores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = logging.getLogger()
    original_handlers = list(root.handlers)
    original_level = root.level
    stream = io.StringIO()
    try:
        monkeypatch.setenv("DASHANAN_LOG_FORMAT", "json")
        handler = configure_structured_logging(level="DEBUG", stream=stream)
        assert isinstance(handler.formatter, JsonLogFormatter)
        assert root.handlers == [handler]
        root.removeHandler(handler)
        configure_structured_logging(level="INFO", stream=stream)
        assert len(root.handlers) == 1
        assert root.level == logging.INFO
    finally:
        root.handlers.clear()
        root.handlers.extend(original_handlers)
        root.setLevel(original_level)
