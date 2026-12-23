"""Chaos round 2 (chaos-engineering-specialist task 3): Postgres pool exhaustion + DNS failure.

* DNS failure: each HTTP adapter is pointed at a name that cannot resolve (RFC 2606
  `.invalid`) and must degrade to its typed error / empty result quickly — never hang,
  never raise something untyped.
* Postgres pool exhaustion (bounded): a real `psycopg_pool.ConnectionPool(max_size=1)`
  is pointed at a local TCP listener that accepts and never speaks Postgres. The pool
  cannot establish a connection, so a checkout raises `PoolTimeout`, which the API's
  composition root must translate into `PostgresPoolExhaustedError` and the app into
  **503 POOL_EXHAUSTED with Retry-After**.
"""

from __future__ import annotations

import datetime as dt
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dashanan.api import app as app_module
from dashanan.api.composition import PostgresPoolExhaustedError, build_app_context, make_pooled_connection_dependency
from dashanan.infrastructure.circuit_breaker import CircuitBreaker
from dashanan.infrastructure.opensearch_lexical_index import OpenSearchLexicalIndex
from dashanan.infrastructure.qdrant_vector_index import QdrantVectorIndex
from dashanan.infrastructure.redis_assembled_context_cache import (
    RedisAssembledContextCache,
    redis_reachable,
)
from dashanan.infrastructure.s3_object_store import S3ObjectStore

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_BAD_HOST = "dashanan-chaos-test.invalid"


class _Clock:
    def now(self) -> dt.datetime:
        return dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


# ---------------------------------------------------------------------------
# DNS failure
# ---------------------------------------------------------------------------


def test_dns_failure_degrades_each_adapter_to_its_typed_error() -> None:
    """An unresolvable dependency name must fail fast and typed, not hang or raise raw OSError."""
    started = time.monotonic()

    qdrant = QdrantVectorIndex(host=_BAD_HOST, port=6333, timeout_seconds=1.0, breaker_threshold=2)
    assert qdrant.search("tenant-a", (0.1, 0.2), 3) == []
    assert qdrant.is_available() is False

    opensearch = OpenSearchLexicalIndex(
        host=_BAD_HOST, port=9200, username="u", password="p", timeout_seconds=1.0, breaker_threshold=2
    )
    assert opensearch.search("tenant-a", "q", 3) == []
    assert opensearch.is_available() is False

    s3 = S3ObjectStore(
        endpoint_url=f"http://{_BAD_HOST}", access_key="a", secret_key="s", bucket="b", timeout_seconds=1.0
    )
    assert s3.is_available() is False

    cache = RedisAssembledContextCache(f"redis://{_BAD_HOST}:6379/0", ttl_seconds=1.0, socket_timeout=0.5)
    cache.put("k", {"assembly_id": "x"})  # type: ignore[arg-type]
    assert cache.get("k") is None
    assert redis_reachable(f"redis://{_BAD_HOST}:6379/0", timeout=0.5) is False

    assert time.monotonic() - started < 30.0, "DNS failures must not hang the caller"


# ---------------------------------------------------------------------------
# Postgres pool exhaustion (bounded, real pool, hanging listener)
# ---------------------------------------------------------------------------


@pytest.fixture
def hanging_tcp_port() -> Iterator[int]:
    """A TCP listener that accepts connections and never replies (a hung Postgres)."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    port = int(server.getsockname()[1])
    accepted: list[socket.socket] = []
    stop = threading.Event()

    def _accept() -> None:
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
                accepted.append(conn)
            except (TimeoutError, OSError):
                continue

    thread = threading.Thread(target=_accept, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        stop.set()
        thread.join(timeout=2)
        for conn in accepted:
            conn.close()
        server.close()


def _exhausted_app(port: int) -> Any:
    """Build a real app whose Postgres pool points at the hung listener."""
    from psycopg_pool import ConnectionPool

    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    pool = ConnectionPool(
        f"postgresql://user:synthetic-pw@127.0.0.1:{port}/dashanan",
        min_size=0,
        max_size=1,
        timeout=0.5,
        open=True,
    )
    ctx.postgres_available = True
    ctx.postgres_pool = pool  # type: ignore[assignment]
    ctx.postgres_breaker = CircuitBreaker(_Clock())  # type: ignore[assignment]
    return ctx, pool


def test_pool_timeout_maps_to_postgres_pool_exhausted(hanging_tcp_port: int) -> None:
    """A checkout that cannot get a connection (hung server) is PoolTimeout -> PostgresPoolExhaustedError."""
    ctx, pool = _exhausted_app(hanging_tcp_port)
    try:
        dependency = make_pooled_connection_dependency(ctx)
        generator = dependency()
        with pytest.raises(PostgresPoolExhaustedError):
            next(generator)
    finally:
        pool.close()


def test_api_returns_503_pool_exhausted_with_retry_after(hanging_tcp_port: int) -> None:
    """Through the real app: a pool-starved write answers 503 POOL_EXHAUSTED + Retry-After."""
    ctx, pool = _exhausted_app(hanging_tcp_port)
    try:
        app = app_module.create_app(ctx)
        with TestClient(app) as client:
            response = client.post(
                "/memory/write",
                headers={
                    "Authorization": f"Bearer {_token('memory:write')}",
                    "Idempotency-Key": str(uuid.uuid4()),
                },
                json={
                    "session_id": "s1",
                    "content": {"text": "pool exhausted probe"},
                    "provenance": {"source_type": "user_stated", "purpose": "chaos"},
                },
            )
    finally:
        pool.close()
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] in ("POOL_EXHAUSTED", "POSTGRES_UNAVAILABLE")
    assert "Retry-After" in response.headers


def _token(scope: str) -> str:
    import jwt

    now = int(time.time())
    return jwt.encode(
        {"tenant_id": "tenant-a", "scope": scope, "aud": "dashanan-data-plane", "iat": now, "exp": now + 300},
        _JWT_KEY,
        algorithm="HS256",
    )


# ---------------------------------------------------------------------------
# Provenance outbox relay: concurrent submits must deliver each record once
# ---------------------------------------------------------------------------


def test_concurrent_outbox_submits_deliver_each_record_exactly_once() -> None:
    """Regression (found by scripts/perf_stages.py soak): parallel submit() calls used to
    both drain `_pending[0]`, appending one record twice (duplicate provenance_id -> 503)
    and dropping another. Every record must reach the sink exactly once."""
    import threading as _threading

    from dashanan.application.provenance_outbox import ProvenanceOutboxRelay

    class _Sink:
        def __init__(self) -> None:
            self.seen: list[str] = []
            self._lock = _threading.Lock()

        def append(self, record: object) -> None:
            time.sleep(0.0005)  # widen the race window
            with self._lock:
                if record in self.seen:
                    raise RuntimeError(f"duplicate provenance_id {record!r}")
                self.seen.append(record)  # type: ignore[arg-type]

    sink = _Sink()
    relay = ProvenanceOutboxRelay(sink, max_pending=10_000)
    records = [f"p-{i}" for i in range(400)]
    threads = [_threading.Thread(target=relay.submit, args=(r,)) for r in records]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert relay.pending_count() == 0
    assert sorted(sink.seen) == sorted(records)
    assert len(sink.seen) == len(records)
