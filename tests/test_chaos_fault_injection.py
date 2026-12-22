"""Chaos / fault-injection suite (G-07 closure).

Every test here injects ONE real fault (an unreachable dependency or a failing port) and
asserts the documented degradation contract: the breaker/fallback path returns an empty
result or raises the documented error — never an unhandled exception, and never a hang.

The ports used are deliberately closed (bound then released) so each adapter fails for
real over the network rather than being mocked.
"""

from __future__ import annotations

import socket
import time
from collections.abc import Iterator

import pytest

from dashanan.application.zone8_consolidation_store import Zone8ObjectStoreUnavailableError
from dashanan.infrastructure.opensearch_lexical_index import OpenSearchLexicalIndex
from dashanan.infrastructure.qdrant_vector_index import QdrantVectorIndex
from dashanan.infrastructure.redis_assembled_context_cache import (
    RedisAssembledContextCache,
    redis_reachable,
)
from dashanan.infrastructure.s3_object_store import S3ObjectStore


def _closed_port() -> int:
    """Return a localhost port that is (almost certainly) not listening."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def dead_port() -> Iterator[int]:
    """A port nothing is listening on."""
    yield _closed_port()


# ---------------------------------------------------------------------------
# Redis L2 cache down
# ---------------------------------------------------------------------------


def test_redis_cache_degrades_to_miss_when_unreachable(dead_port: int) -> None:
    """An unreachable Redis never raises: writes are dropped and reads report a miss."""
    url = f"redis://127.0.0.1:{dead_port}/0"
    cache = RedisAssembledContextCache(url, ttl_seconds=1.0, socket_timeout=0.2)
    cache.put("k", {"assembly_id": "asm-1"})  # type: ignore[arg-type]
    assert cache.get("k") is None
    assert redis_reachable(url, timeout=0.2) is False


def test_redis_cache_rejects_an_unreachable_host_without_blocking() -> None:
    """A DNS-less host fails fast instead of hanging the request path."""
    start = time.monotonic()
    assert redis_reachable("redis://127.0.0.1:1/0", timeout=0.2) is False
    assert time.monotonic() - start < 5.0


# ---------------------------------------------------------------------------
# Qdrant vector index down — breaker opens and the search degrades to empty
# ---------------------------------------------------------------------------


def test_qdrant_breaker_opens_and_search_returns_empty(dead_port: int) -> None:
    """After `breaker_threshold` real transport failures the breaker opens: no raise, empty result."""
    index = QdrantVectorIndex(
        host="127.0.0.1",
        port=dead_port,
        timeout_seconds=0.2,
        breaker_threshold=2,
        breaker_reset_seconds=0.5,
    )
    assert index.is_available() is False
    results = [index.search("tenant-a", (0.1, 0.2, 0.3, 0.4), 5) for _ in range(4)]
    assert all(r == [] for r in results), results


# ---------------------------------------------------------------------------
# OpenSearch lexical index down
# ---------------------------------------------------------------------------


def test_opensearch_breaker_opens_and_search_returns_empty(dead_port: int) -> None:
    """An unreachable OpenSearch degrades to an empty lexical result, never a 500."""
    index = OpenSearchLexicalIndex(
        host="127.0.0.1",
        port=dead_port,
        username="u",
        password="p",
        timeout_seconds=0.2,
        breaker_threshold=2,
        breaker_reset_seconds=0.5,
    )
    assert index.is_available() is False
    results = [index.search("tenant-a", "hello", 5) for _ in range(4)]
    assert all(r == [] for r in results), results


# ---------------------------------------------------------------------------
# S3 / object store down
# ---------------------------------------------------------------------------


def test_s3_object_store_reports_unavailable_and_raises_a_typed_error(dead_port: int) -> None:
    """With the object store down, `is_available()` is False and a write fails with a typed error."""
    store = S3ObjectStore(
        endpoint_url=f"http://127.0.0.1:{dead_port}",
        access_key="test",
        secret_key="test",
        bucket="dashanan-test",
        timeout_seconds=0.3,
    )
    assert store.is_available() is False
    with pytest.raises((Zone8ObjectStoreUnavailableError, OSError)):
        store.put_if_absent("k", b"payload")


# ---------------------------------------------------------------------------
# Embedding provider down — context assembly still answers (lexical-only)
# ---------------------------------------------------------------------------


def test_assemble_still_answers_when_the_embedding_provider_fails() -> None:
    """A failing embedding provider must not fail `context.assemble` (AC-022 spirit)."""
    from fastapi.testclient import TestClient

    from dashanan.api import app as app_module
    from dashanan.api.composition import build_app_context

    class _BrokenProvider:
        model_id = "broken-embed"
        is_local = True

        def embed_text(self, text: str, **_kwargs: object) -> list[float]:
            raise RuntimeError("embedding backend down")

    import time as _time

    import jwt as _jwt

    key = bytes(range(32))
    ctx = build_app_context(
        tenant_credential_signing_key=bytes(range(32, 64)),
        jwt_signing_key=key,
        postgres_pool=None,
        embedding_provider=_BrokenProvider(),
    )
    token = _jwt.encode(
        {
            "tenant_id": "tenant-a",
            "scope": "context:read",
            "aud": "dashanan-data-plane",
            "iat": int(_time.time()),
            "exp": int(_time.time()) + 300,
        },
        key,
        algorithm="HS256",
    )
    with TestClient(app_module.create_app(ctx)) as client:
        response = client.post(
            "/context/assemble",
            headers={"Authorization": f"Bearer {token}"},
            json={"session_id": "s1", "task": "hello", "token_budget": 256},
        )
    assert response.status_code == 200, response.text
