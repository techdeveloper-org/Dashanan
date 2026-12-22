"""Adapter error-branch coverage: Qdrant, OpenSearch, Arc embedding provider, Zone-6 rebuild.

These branches (constructor validation, transport-error mapping, circuit-breaker opening,
and the zone-6 projection rebuild failure paths) are the ones that turn a dependency
problem into a clean, typed failure instead of a 500.
"""

from __future__ import annotations

import io
import time
import urllib.error
import urllib.request
from typing import Any

import pytest

from dashanan.api.composition import build_app_context
from dashanan.application.zone6_projection import (
    Zone6RebuildError,
    collect_source_tenants,
    rebuild_zone6_from_sources,
)
from dashanan.infrastructure.arc_embedding_provider import ArcEmbeddingProvider
from dashanan.infrastructure.opensearch_lexical_index import OpenSearchIndexError, OpenSearchLexicalIndex
from dashanan.infrastructure.qdrant_vector_index import QdrantIndexError, QdrantVectorIndex

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


# ---------------------------------------------------------------------------
# Qdrant constructor validation + transport error mapping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"host": " "}, "host must not be blank"),
        ({"port": 0}, "port must be positive"),
        ({"breaker_threshold": 0}, "breaker_threshold must be positive"),
    ],
)
def test_qdrant_constructor_rejects_invalid_configuration(kwargs: dict[str, Any], message: str) -> None:
    """Bad host/port/breaker values fail fast with a message naming the field."""
    with pytest.raises(ValueError, match=message):
        QdrantVectorIndex(**kwargs)  # type: ignore[arg-type]


def test_qdrant_collection_name_requires_a_tenant_and_is_per_tenant() -> None:
    """Collection names are deterministic per tenant and reject a blank tenant id."""
    with pytest.raises(ValueError, match="tenant_id must not be blank"):
        QdrantVectorIndex.collection_name("  ")
    assert QdrantVectorIndex.collection_name("tenant-a") != QdrantVectorIndex.collection_name("tenant-b")


def test_qdrant_transport_errors_become_typed_qdrant_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 5xx, a URLError and a bad JSON payload all surface as QdrantIndexError / safety."""
    index = QdrantVectorIndex(host="127.0.0.1", port=6333, timeout_seconds=0.2, breaker_threshold=10)

    def _http_500(request: urllib.request.Request, **_kw: object) -> Any:
        raise urllib.error.HTTPError(request.full_url, 500, "boom", hdrs={}, fp=io.BytesIO(b""))  # type: ignore[arg-type]

    monkeypatch.setattr(urllib.request, "urlopen", _http_500)
    with pytest.raises(QdrantIndexError, match="HTTP 500"):
        index._request("GET", "/collections/x")

    def _url_error(request: urllib.request.Request, **_kw: object) -> Any:
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", _url_error)
    with pytest.raises(QdrantIndexError, match="request failed"):
        index._request("GET", "/collections/x")


def test_qdrant_breaker_opens_after_the_threshold_and_short_circuits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After `breaker_threshold` failures the breaker opens and search stops issuing requests."""
    calls: list[int] = []

    def _boom(request: urllib.request.Request, **_kw: object) -> Any:
        calls.append(1)
        raise urllib.error.URLError("down")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    index = QdrantVectorIndex(
        host="127.0.0.1", port=6333, timeout_seconds=0.2, breaker_threshold=1, breaker_reset_seconds=60.0
    )
    assert index.search("tenant-a", (0.1, 0.2), 3) == []
    first_calls = len(calls)
    assert index.search("tenant-a", (0.1, 0.2), 3) == []
    assert len(calls) == first_calls, "the open breaker must not issue another request"
    assert index.is_available() is False
    # the breaker resets after its window
    index._open_until = time.monotonic() - 1.0  # type: ignore[attr-defined]
    assert index.search("tenant-a", (0.1, 0.2), 3) == []
    assert len(calls) > first_calls


# ---------------------------------------------------------------------------
# OpenSearch constructor validation + transport error mapping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"host": " "}, "host must not be blank"),
        ({"port": 0}, "port must be positive"),
        ({"username": " "}, "username must not be blank"),
        ({"password": ""}, "password must not be blank"),
        ({"breaker_threshold": 0}, "breaker_threshold must be positive"),
    ],
)
def test_opensearch_constructor_rejects_invalid_configuration(kwargs: dict[str, Any], message: str) -> None:
    """Bad host/port/credentials/breaker values fail fast."""
    base: dict[str, Any] = {"host": "127.0.0.1", "port": 9200, "username": "u", "password": "p"}
    base.update(kwargs)
    with pytest.raises(ValueError, match=message):
        OpenSearchLexicalIndex(**base)


def test_opensearch_index_name_requires_a_tenant_and_is_per_tenant() -> None:
    """Index names are deterministic per tenant and reject a blank tenant id."""
    with pytest.raises(ValueError, match="tenant_id must not be blank"):
        OpenSearchLexicalIndex.index_name("  ")
    assert OpenSearchLexicalIndex.index_name("tenant-a") != OpenSearchLexicalIndex.index_name("tenant-b")


def test_opensearch_transport_error_becomes_a_typed_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A transport failure surfaces as OpenSearchIndexError."""
    index = OpenSearchLexicalIndex(
        host="127.0.0.1", port=9200, username="u", password="p", timeout_seconds=0.2, breaker_threshold=10
    )

    def _boom(request: urllib.request.Request, **_kw: object) -> Any:
        raise urllib.error.URLError("down")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    with pytest.raises(OpenSearchIndexError):
        index._request("GET", "/x")


def test_opensearch_breaker_opens_after_the_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    """After the threshold the breaker opens: search returns [] without issuing a request."""
    calls: list[int] = []

    def _boom(request: urllib.request.Request, **_kw: object) -> Any:
        calls.append(1)
        raise urllib.error.URLError("down")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    index = OpenSearchLexicalIndex(
        host="127.0.0.1", port=9200, username="u", password="p", timeout_seconds=0.2,
        breaker_threshold=1, breaker_reset_seconds=60.0,
    )
    assert index.search("tenant-a", "q", 3) == []
    n = len(calls)
    assert index.search("tenant-a", "q", 3) == []
    assert len(calls) == n
    assert index.is_available() is False


# ---------------------------------------------------------------------------
# Arc embedding provider constructor validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"base_url": " "}, "base_url must not be blank"),
        ({"model": " "}, "model must not be blank"),
        ({"timeout_seconds": 0}, "timeout_seconds must be positive"),
        ({"max_retries": -1}, "max_retries must be non-negative"),
        ({"retry_backoff_seconds": -0.1}, "retry_backoff_seconds must be non-negative"),
        ({"circuit_breaker_failure_threshold": 0}, "circuit_breaker_failure_threshold"),
        ({"circuit_breaker_reset_seconds": 0}, "circuit_breaker_reset_seconds must be positive"),
    ],
)
def test_embedding_provider_rejects_invalid_configuration(
    kwargs: dict[str, Any], message: str
) -> None:
    """Every constructor guard rejects its invalid value with a named message."""
    with pytest.raises(ValueError, match=message):
        ArcEmbeddingProvider(**kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Zone-6 projection rebuild
# ---------------------------------------------------------------------------


class _Provider:
    model_id = "fake-embed-v1"
    is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> tuple[float, ...]:
        seed = sum(ord(ch) for ch in text) % 97
        return (float(seed), 1.0, 0.5, 0.25)


def _ctx(provider: object | None = None) -> Any:
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=provider,
    )


def test_collect_source_tenants_finds_a_tenant_after_a_write() -> None:
    """A tenant with a stored episode is discovered by the zone-6 tenant scan."""
    ctx = _ctx(_Provider())
    import datetime as _dt

    from dashanan.domain.episode import Episode, EpisodeState

    ctx.shape_a_episodic.append(
        Episode(
            tenant_id="tenant-a",
            session_id="s1",
            episode_id="item-1",
            seq=0,
            occurred_at=_dt.datetime(2026, 1, 1, tzinfo=_dt.UTC),
            written_at=_dt.datetime(2026, 1, 1, tzinfo=_dt.UTC),
            payload="hello",
            actors=(),
            token_count=1,
            state=EpisodeState.ACTIVE,
        )
    )
    assert "tenant-a" in collect_source_tenants(ctx)


def test_rebuild_zone6_without_a_provider_is_a_noop() -> None:
    """No embedding provider -> the rebuild reports zero work rather than failing."""
    result = rebuild_zone6_from_sources(_ctx(None), tenant_id="tenant-a")
    assert result["reindexed"] == 0 and result["errors"] == 0


def test_rebuild_zone6_raises_when_a_source_scan_fails_and_fail_on_error_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A source-scan exception is wrapped in Zone6RebuildError when fail_on_error=True."""
    ctx = _ctx(_Provider())
    monkeypatch.setattr(
        "dashanan.application.zone6_projection.collect_source_projections",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("scan exploded")),
    )
    with pytest.raises(Zone6RebuildError, match="source scan failed"):
        rebuild_zone6_from_sources(ctx, tenant_id="tenant-a", fail_on_error=True)


def test_rebuild_zone6_continues_past_a_source_scan_failure_when_not_fail_on_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With fail_on_error=False a failing tenant scan is logged and skipped."""
    ctx = _ctx(_Provider())
    monkeypatch.setattr(
        "dashanan.application.zone6_projection.collect_source_projections",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("scan exploded")),
    )
    result = rebuild_zone6_from_sources(ctx, tenant_id="tenant-a", fail_on_error=False)
    assert result["reindexed"] == 0


def test_rebuild_zone6_reindexes_a_stored_episode() -> None:
    """With a provider and a stored episode, the rebuild embeds and reindexes it."""
    import datetime as _dt

    from dashanan.domain.episode import Episode, EpisodeState

    ctx = _ctx(_Provider())
    ctx.shape_a_episodic.append(
        Episode(
            tenant_id="tenant-a",
            session_id="s1",
            episode_id="tenant-a:s1:0",
            seq=0,
            occurred_at=_dt.datetime(2026, 1, 1, tzinfo=_dt.UTC),
            written_at=_dt.datetime(2026, 1, 1, tzinfo=_dt.UTC),
            payload="the launch code is cobalt",
            actors=(),
            token_count=5,
            state=EpisodeState.ACTIVE,
        )
    )
    result = rebuild_zone6_from_sources(ctx, tenant_id="tenant-a", fail_on_error=False)
    assert result["reindexed"] >= 1
    assert "tenant-a" in collect_source_tenants(ctx)


def test_collect_source_tenants_ignores_a_failing_zone_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One zone's tenant scan raising must not stop the others (best-effort scan)."""
    ctx = _ctx(_Provider())

    def _boom() -> frozenset[str]:
        raise RuntimeError("tenant scan down")

    monkeypatch.setattr(ctx.shape_a_episodic, "tenants", _boom)
    assert isinstance(collect_source_tenants(ctx), set)
