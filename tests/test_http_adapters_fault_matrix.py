"""HTTP adapter fault matrix (S3 object store, Qdrant vector index, OpenSearch lexical index).

These adapters share one shape: a urllib request against an operator-configured endpoint,
a circuit breaker, and a documented degradation contract. The tests drive them through a
scripted `urllib.request.urlopen` so that BOTH the success path and every error path in
`_request`/`get_range`/`put_if_absent`/`delete`/`is_available` is exercised deterministically
(no network, no Docker).
"""

from __future__ import annotations

import datetime as dt
import io
import json
import urllib.error
import urllib.request
from typing import Any

import pytest

from dashanan.application.zone8_consolidation_store import (
    Zone8ObjectStoreUnavailableError,
    Zone8StorePortError,
)
from dashanan.domain.consolidated_blob import ByteRange
from dashanan.domain.lexical_doc import LexicalDoc
from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.opensearch_lexical_index import OpenSearchLexicalIndex
from dashanan.infrastructure.qdrant_vector_index import QdrantVectorIndex
from dashanan.infrastructure.s3_object_store import S3ObjectStore


class _FakeResponse:
    """Minimal `urlopen` context manager that replays a scripted (status, body)."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


class _ScriptedOpen:
    """Scripted replacement for `urllib.request.urlopen`."""

    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request, **_kwargs: object) -> Any:
        self.requests.append(request)
        if not self._script:
            raise AssertionError("scripted urlopen ran out of responses")
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        status, body = item
        if status >= 400:
            raise urllib.error.HTTPError(
                request.full_url, status, "err", hdrs={}, fp=io.BytesIO(body)  # type: ignore[arg-type]
            )
        return _FakeResponse(status, body)


def _patch(monkeypatch: pytest.MonkeyPatch, script: list[Any]) -> _ScriptedOpen:
    scripted = _ScriptedOpen(script)
    monkeypatch.setattr(urllib.request, "urlopen", scripted)
    return scripted


# ---------------------------------------------------------------------------
# S3 object store
# ---------------------------------------------------------------------------


def _store() -> S3ObjectStore:
    return S3ObjectStore(
        endpoint_url="http://127.0.0.1:9000",
        access_key="access",
        secret_key="secret",
        bucket="dashanan-test",
        timeout_seconds=1.0,
    )


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"endpoint_url": " "}, "endpoint_url"),
        ({"access_key": " "}, "credentials"),
        ({"secret_key": ""}, "credentials"),
        ({"bucket": " "}, "bucket"),
        ({"endpoint_url": "ftp://host"}, "http\\(s\\)"),
    ],
)
def test_s3_rejects_invalid_configuration(kwargs: dict[str, str], message: str) -> None:
    """Configuration validation fails fast with a message naming the offending field."""
    base = {
        "endpoint_url": "http://127.0.0.1:9000",
        "access_key": "a",
        "secret_key": "s",
        "bucket": "b",
    }
    base.update(kwargs)
    with pytest.raises(ValueError, match=message):
        S3ObjectStore(**base)  # type: ignore[arg-type]


def test_s3_put_if_absent_creates_only_when_the_head_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    """HEAD 404 then PUT stores the blob; a second call whose HEAD is 200 is a no-op."""
    scripted = _patch(
        monkeypatch,
        [(200, b""), (200, b"")],  # HEAD 404 (raised as HTTPError -> allowed), PUT 200
    )
    # first response must be the 404 HEAD
    scripted._script = [(404, b""), (200, b"")]
    store = _store()
    store.put_if_absent("blob-1", b"payload")
    assert [r.get_method() for r in scripted.requests] == ["HEAD", "PUT"]

    scripted2 = _patch(monkeypatch, [(200, b"")])
    store.put_if_absent("blob-1", b"payload")  # already present -> only a HEAD
    assert [r.get_method() for r in scripted2.requests] == ["HEAD"]


def test_s3_put_if_absent_rejects_a_path_like_blob_id() -> None:
    """A blob id containing a separator or `..` is rejected before any I/O."""
    store = _store()
    for bad in ("../escape", "a/b", "a\\b", "  "):
        with pytest.raises(ValueError, match="invalid blob_id"):
            store.put_if_absent(bad, b"x")


def test_s3_get_range_returns_the_requested_slice(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 206 with the right length returns exactly the requested bytes."""
    _patch(monkeypatch, [(206, b"hello")])
    assert _store().get_range("blob-1", ByteRange(start=0, end=5)) == b"hello"


def test_s3_get_range_maps_404_and_416_and_short_bodies_to_typed_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """404 -> 'no blob', 416 -> 'out of bounds', short body -> 'incomplete data'."""
    store = _store()
    _patch(monkeypatch, [(404, b"")])
    with pytest.raises(Zone8StorePortError, match="has no blob"):
        store.get_range("blob-1", ByteRange(start=0, end=5))

    _patch(monkeypatch, [(416, b"")])
    with pytest.raises(Zone8StorePortError, match="out of bounds"):
        store.get_range("blob-1", ByteRange(start=0, end=5))

    _patch(monkeypatch, [(206, b"he")])
    with pytest.raises(Zone8StorePortError, match="incomplete data"):
        store.get_range("blob-1", ByteRange(start=0, end=5))


def test_s3_delete_returns_false_when_the_blob_was_already_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HEAD 404 -> delete reports False without issuing a DELETE."""
    scripted = _patch(monkeypatch, [(404, b"")])
    assert _store().delete("blob-1") is False
    assert [r.get_method() for r in scripted.requests] == ["HEAD"]

    scripted2 = _patch(monkeypatch, [(200, b""), (204, b"")])
    assert _store().delete("blob-1") is True
    assert [r.get_method() for r in scripted2.requests] == ["HEAD", "DELETE"]


def test_s3_is_available_reports_false_when_the_endpoint_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transport failure makes is_available() False rather than raising."""
    _patch(monkeypatch, [urllib.error.URLError("connection refused")])
    assert _store().is_available() is False
    _patch(monkeypatch, [(200, b"")])
    assert _store().is_available() is True


def test_s3_ensure_bucket_creates_a_missing_bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    """HEAD 404 triggers one PUT; HEAD 200 is a no-op."""
    scripted = _patch(monkeypatch, [(404, b""), (200, b"")])
    _store().ensure_bucket()
    assert [r.get_method() for r in scripted.requests] == ["HEAD", "PUT"]

    scripted2 = _patch(monkeypatch, [(200, b"")])
    _store().ensure_bucket()
    assert [r.get_method() for r in scripted2.requests] == ["HEAD"]


def test_s3_raises_unavailable_when_the_transport_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """A URLError during _request becomes Zone8ObjectStoreUnavailableError."""
    _patch(monkeypatch, [urllib.error.URLError("boom")])
    with pytest.raises(Zone8ObjectStoreUnavailableError):
        _store()._request("HEAD", "blob-1")


# ---------------------------------------------------------------------------
# Qdrant vector index
# ---------------------------------------------------------------------------


def _vector_entry() -> VectorEntry:
    # Zone 1 is not an indexable zone (HLD 3.7) -- the vector entry source must be Zone 3.
    return VectorEntry(
        tenant_id="tenant-a",
        item_id="item-1",
        source_zone=ZoneId.SEMANTIC,
        vector=(0.1, 0.2, 0.3, 0.4),
        model_id="fake-embed",
        updated_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    )


def test_qdrant_upsert_creates_the_collection_then_upserts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A first upsert issues a collection create (or probe) and then the points PUT."""
    scripted = _patch(
        monkeypatch,
        [
            (404, b""),                       # GET collection -> absent
            (200, b'{"result":true}'),        # PUT create collection
            (200, b'{"result":true}'),        # PUT points
        ],
    )
    QdrantVectorIndex(host="127.0.0.1", port=6333, timeout_seconds=1.0).upsert(_vector_entry())
    methods = [r.get_method() for r in scripted.requests]
    assert methods == ["GET", "PUT", "PUT"]
    assert any("/points" in r.full_url for r in scripted.requests)


def test_qdrant_search_returns_item_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Qdrant search response is mapped to the item ids in result order."""
    body = json.dumps(
        {
            "result": [
                {"id": "p1", "score": 0.9, "payload": {"item_id": "item-1"}},
                {"id": "p2", "score": 0.5, "payload": {"item_id": "item-2"}},
            ]
        }
    ).encode()
    _patch(monkeypatch, [(200, body)])
    index = QdrantVectorIndex(host="127.0.0.1", port=6333, timeout_seconds=1.0)
    assert index.search("tenant-a", (0.1, 0.2, 0.3, 0.4), top_k=2) == ["item-1", "item-2"]


def test_qdrant_get_entry_returns_none_for_a_missing_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing point is None, not an exception."""
    _patch(monkeypatch, [(404, b"")])
    index = QdrantVectorIndex(host="127.0.0.1", port=6333, timeout_seconds=1.0)
    assert index.get_entry("tenant-a", "item-1") is None


def test_qdrant_delete_and_is_available(monkeypatch: pytest.MonkeyPatch) -> None:
    """Delete posts a delete op; is_available reports the transport health."""
    _patch(monkeypatch, [(200, b'{"result":true}')])
    index = QdrantVectorIndex(host="127.0.0.1", port=6333, timeout_seconds=1.0)
    index.delete("tenant-a", "item-1")
    _patch(monkeypatch, [(200, b'{"result":{"collections":[]}}')])
    assert index.is_available() is True
    _patch(monkeypatch, [urllib.error.URLError("down")])
    assert index.is_available() is False


# ---------------------------------------------------------------------------
# OpenSearch lexical index
# ---------------------------------------------------------------------------


def _lexical_doc() -> LexicalDoc:
    return LexicalDoc(
        tenant_id="tenant-a",
        item_id="item-1",
        source_zone=ZoneId.SEMANTIC,
        text="the launch code is cobalt",
        updated_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    )


def _opensearch() -> OpenSearchLexicalIndex:
    return OpenSearchLexicalIndex(
        host="127.0.0.1", port=9200, username="u", password="p", timeout_seconds=1.0
    )


def test_opensearch_upsert_indexes_the_document(monkeypatch: pytest.MonkeyPatch) -> None:
    """Upsert creates the index when needed and PUTs the document."""
    scripted = _patch(
        monkeypatch,
        [
            (200, b'{"acknowledged":true}'),  # PUT index (idempotent create)
            (201, b'{"result":"created"}'),   # PUT doc
        ],
    )
    _opensearch().upsert(_lexical_doc())
    assert [r.get_method() for r in scripted.requests] == ["PUT", "PUT"]
    assert any("_doc/" in r.full_url for r in scripted.requests)


def test_opensearch_search_returns_item_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hits array is mapped to item ids in order."""
    body = json.dumps(
        {
            "hits": {
                "hits": [
                    {"_id": "d1", "_source": {"item_id": "item-1"}},
                    {"_id": "d2", "_source": {"item_id": "item-2"}},
                ]
            }
        }
    ).encode()
    _patch(monkeypatch, [(200, body)])
    assert _opensearch().search("tenant-a", "cobalt", top_k=2) == ["item-1", "item-2"]


def test_opensearch_delete_and_is_available(monkeypatch: pytest.MonkeyPatch) -> None:
    """Delete issues a DELETE; is_available maps a transport failure to False."""
    _patch(monkeypatch, [(200, b'{"result":"deleted"}')])
    _opensearch().delete("tenant-a", "item-1")
    _patch(monkeypatch, [(200, b"{}")])
    assert _opensearch().is_available() is True
    _patch(monkeypatch, [urllib.error.URLError("down")])
    assert _opensearch().is_available() is False


# ---------------------------------------------------------------------------
# Qdrant payload/validation branches
# ---------------------------------------------------------------------------


def test_qdrant_search_skips_malformed_points_and_orders_by_score(monkeypatch: pytest.MonkeyPatch) -> None:
    """Points without an item_id are skipped; ties break by updated_at then item_id."""
    body = json.dumps(
        {
            "result": [
                {"id": "p0", "score": 0.9, "payload": {}},  # skipped: no item_id
                {"id": "p1", "score": 0.9, "payload": {"item_id": "item-b", "updated_at": "2026-01-02T00:00:00Z"}},
                {"id": "p2", "score": 0.9, "payload": {"item_id": "item-a", "updated_at": "not-a-date"}},
                {"id": "p3", "score": "bad", "payload": {"item_id": "item-c"}},
            ]
        }
    ).encode()
    _patch(monkeypatch, [(200, body)])
    index = QdrantVectorIndex(host="127.0.0.1", port=6333, timeout_seconds=1.0)
    assert index.search("tenant-a", (0.1, 0.2), 3) == ["item-b", "item-a", "item-c"]


def test_qdrant_search_and_delete_validate_arguments() -> None:
    """Blank tenant, empty vector and non-positive top_k are rejected before any I/O."""
    index = QdrantVectorIndex(host="127.0.0.1", port=6333, timeout_seconds=1.0)
    with pytest.raises(ValueError, match="tenant_id"):
        index.search("  ", (0.1,), 1)
    with pytest.raises(ValueError, match="query_vector"):
        index.search("tenant-a", (), 1)
    with pytest.raises(ValueError, match="top_k"):
        index.search("tenant-a", (0.1,), 0)
    with pytest.raises(ValueError, match="tenant_id"):
        index.delete("  ", "item-1")


def test_qdrant_upsert_detects_a_collection_dimension_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An existing collection with a different vector size is rejected, not silently reused."""
    existing = json.dumps({"result": {"config": {"params": {"vectors": {"size": 8}}}}}).encode()
    _patch(monkeypatch, [(200, existing)])
    index = QdrantVectorIndex(host="127.0.0.1", port=6333, timeout_seconds=1.0)
    with pytest.raises(ValueError, match="dimension mismatch"):
        index.upsert(_vector_entry())  # the fixture vector has 4 dimensions


def test_qdrant_search_returns_empty_when_the_collection_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 404 on search means an empty collection -> [] (never an exception)."""
    _patch(monkeypatch, [(404, b"")])
    index = QdrantVectorIndex(host="127.0.0.1", port=6333, timeout_seconds=1.0)
    assert index.search("tenant-a", (0.1, 0.2), 2) == []


# ---------------------------------------------------------------------------
# OpenSearch payload/validation branches
# ---------------------------------------------------------------------------


def test_opensearch_search_skips_hits_without_an_item_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hits whose _source carries no item_id are skipped; well-formed hits keep their order."""
    body = json.dumps(
        {
            "hits": {
                "hits": [
                    {"_id": "d0", "_source": {}},
                    {"_id": "d1", "_source": {"item_id": "item-1"}},
                ]
            }
        }
    ).encode()
    _patch(monkeypatch, [(200, body)])
    assert _opensearch().search("tenant-a", "q", 2) == ["item-1"]


def test_opensearch_search_and_delete_validate_arguments() -> None:
    """Blank tenant / empty query / non-positive top_k are rejected before any I/O."""
    index = _opensearch()
    with pytest.raises(ValueError, match="tenant_id"):
        index.search("  ", "q", 1)
    with pytest.raises(ValueError, match="query"):
        index.search("tenant-a", "   ", 1)
    with pytest.raises(ValueError, match="top_k"):
        index.search("tenant-a", "q", 0)
    with pytest.raises(ValueError, match="tenant_id"):
        index.delete("  ", "item-1")


def test_qdrant_get_entry_handles_payload_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stored point is rebuilt from its payload; a missing vector or bad payload -> None."""
    full = json.dumps(
        {
            "result": {
                "id": "p1",
                "vector": [0.1, 0.2],
                "payload": {
                    "item_id": "item-1",
                    "model_id": "m",
                    "source_zone": "semantic",
                    "updated_at": "2026-01-01T00:00:00Z",
                },
            }
        }
    ).encode()
    _patch(monkeypatch, [(200, full)])
    index = QdrantVectorIndex(host="127.0.0.1", port=6333, timeout_seconds=1.0)
    entry = index.get_entry("tenant-a", "item-1")
    assert entry is not None and entry.item_id == "item-1" and entry.model_id == "m"

    no_vector = json.dumps({"result": {"id": "p1", "payload": {}}}).encode()
    _patch(monkeypatch, [(200, no_vector)])
    assert index.get_entry("tenant-a", "item-1") is None

    bad_zone = json.dumps(
        {"result": {"id": "p1", "vector": [0.1], "payload": {"source_zone": "not-a-zone", "updated_at": 5}}}
    ).encode()
    _patch(monkeypatch, [(200, bad_zone)])
    entry2 = index.get_entry("tenant-a", "item-1")
    assert entry2 is not None and entry2.source_zone.value == "episodic"


def test_opensearch_upsert_treats_an_already_existing_index_as_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 400 resource_already_exists_exception on index creation is not an error."""
    import urllib.error

    calls: list[str] = []

    def _scripted(request: urllib.request.Request, **_kw: object) -> Any:
        calls.append(request.get_method())
        if len(calls) == 1:
            body = b'{"error":{"type":"resource_already_exists_exception"}}'
            raise urllib.error.HTTPError(request.full_url, 400, "exists", hdrs={}, fp=io.BytesIO(body))  # type: ignore[arg-type]
        return _FakeResponse(201, b'{"result":"created"}')

    monkeypatch.setattr(urllib.request, "urlopen", _scripted)
    _opensearch().upsert(_lexical_doc())
    assert calls == ["PUT", "PUT"]


def test_opensearch_search_orders_hits_and_handles_bad_scores(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hits sort by score desc, then updated_at desc; an unparsable score counts as 0."""
    body = json.dumps(
        {
            "hits": {
                "hits": [
                    {"_id": "d0", "_score": "bad", "_source": {"item_id": "item-c"}},
                    {"_id": "d1", "_score": 2.0, "_source": {"item_id": "item-b", "updated_at": "2026-01-02T00:00:00Z"}},
                    {"_id": "d2", "_score": 2.0, "_source": {"item_id": "item-a", "updated_at": "bad-date"}},
                    "not-a-dict",
                ]
            }
        }
    ).encode()
    _patch(monkeypatch, [(200, body)])
    assert _opensearch().search("tenant-a", "q", 3) == ["item-b", "item-a", "item-c"]


def test_opensearch_search_returns_empty_on_a_missing_index(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 404 search (index not created yet) answers []."""
    _patch(monkeypatch, [(404, b"")])
    assert _opensearch().search("tenant-a", "q", 2) == []
