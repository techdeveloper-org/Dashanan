"""Live Shape B Zone 6 adapter tests against real Qdrant and OpenSearch containers."""

from __future__ import annotations

import secrets
import shutil
import socket
import subprocess
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from dashanan.domain.lexical_doc import LexicalDoc
from dashanan.domain.ports import ZoneQuery
from dashanan.domain.vector_entry import VectorEntry
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.hybrid_retrieval_index_repository import (
    HybridRetrievalIndexRepository,
)
from dashanan.infrastructure.opensearch_lexical_index import OpenSearchLexicalIndex
from dashanan.infrastructure.qdrant_vector_index import QdrantVectorIndex


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _docker_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    result = subprocess.run(
        ["docker", "info"], capture_output=True, timeout=15, check=False
    )
    return result.returncode == 0


@pytest.fixture(scope="module")
def shape_b_zone6() -> Iterator[dict[str, Any]]:
    if not _docker_ready():
        pytest.skip("Docker daemon unavailable; live Qdrant/OpenSearch test skipped")
    qdrant_port = _free_port()
    opensearch_port = _free_port()
    qdrant_name = f"dash-v7-qdrant-{uuid.uuid4().hex[:8]}"
    opensearch_name = f"dash-v7-os-{uuid.uuid4().hex[:8]}"
    qdrant_key = secrets.token_urlsafe(18)
    os_password = f"Aa1!{secrets.token_urlsafe(16)}"
    subprocess.run(
        [
            "docker", "run", "-d", "--rm", "--name", qdrant_name,
            "-p", f"127.0.0.1:{qdrant_port}:6333",
            "-e", f"QDRANT__SERVICE__API_KEY={qdrant_key}",
            "qdrant/qdrant:v1.11.0",
        ],
        check=True, capture_output=True, timeout=60,
    )
    subprocess.run(
        [
            "docker", "run", "-d", "--rm", "--name", opensearch_name,
            "-p", f"127.0.0.1:{opensearch_port}:9200",
            "-e", "discovery.type=single-node",
            "-e", f"OPENSEARCH_INITIAL_ADMIN_PASSWORD={os_password}",
            "-e", "OPENSEARCH_JAVA_OPTS=-Xms512m -Xmx512m",
            "opensearchproject/opensearch:2.17.0",
        ],
        check=True, capture_output=True, timeout=60,
    )
    try:
        qdrant = QdrantVectorIndex(
            host="127.0.0.1", port=qdrant_port, api_key=qdrant_key
        )
        opensearch = OpenSearchLexicalIndex(
            host="127.0.0.1",
            port=opensearch_port,
            username="admin",
            password=os_password,
            verify_tls=False,
            timeout_seconds=15.0,
        )
        deadline = time.time() + 180.0
        qdrant_ok = False
        os_ok = False
        while time.time() < deadline and not (qdrant_ok and os_ok):
            if not qdrant_ok:
                qdrant_ok = qdrant.is_available()
            if not os_ok:
                os_ok = opensearch.is_available()
            if not (qdrant_ok and os_ok):
                time.sleep(2.0)
        if not (qdrant_ok and os_ok):
            pytest.fail(
                f"Shape B Zone 6 containers not ready: qdrant={qdrant_ok} opensearch={os_ok}"
            )
        yield {"qdrant": qdrant, "opensearch": opensearch}
    finally:
        for name in (qdrant_name, opensearch_name):
            subprocess.run(
                ["docker", "rm", "-f", name],
                capture_output=True, timeout=30, check=False,
            )


def _entry(tenant: str, item_id: str, vector: tuple[float, ...], updated: Any = None) -> VectorEntry:
    return VectorEntry(
        tenant_id=tenant,
        item_id=item_id,
        source_zone=ZoneId.EPISODIC,
        vector=vector,
        model_id="m1",
        updated_at=updated,
    )


def test_live_qdrant_tenant_isolation_upsert_search_delete(shape_b_zone6: dict[str, Any]) -> None:
    qdrant: QdrantVectorIndex = shape_b_zone6["qdrant"]
    qdrant.upsert(_entry("tenant-a", "shared-id", (1.0, 0.0, 0.0)))
    qdrant.upsert(_entry("tenant-b", "shared-id", (0.0, 1.0, 0.0)))
    hits_a = qdrant.search("tenant-a", (1.0, 0.0, 0.0), 5)
    hits_b = qdrant.search("tenant-b", (0.0, 1.0, 0.0), 5)
    assert hits_a == ["shared-id"]
    assert hits_b == ["shared-id"]
    # tenant-a vector is orthogonal to tenant-b's vector, so cross-tenant leakage would
    # have surfaced either the wrong id or a lower score; verify deletion isolation too.
    qdrant.delete("tenant-a", "shared-id")
    assert qdrant.search("tenant-a", (1.0, 0.0, 0.0), 5) == []
    assert qdrant.search("tenant-b", (0.0, 1.0, 0.0), 5) == ["shared-id"]
    stored = qdrant.get_entry("tenant-b", "shared-id")
    assert stored is not None and stored.model_id == "m1"
    with pytest.raises(ValueError):
        qdrant.upsert(_entry("tenant-b", "bad-dim", (1.0, 0.0)))


def test_live_opensearch_bm25_isolation_update_delete(shape_b_zone6: dict[str, Any]) -> None:
    opensearch: OpenSearchLexicalIndex = shape_b_zone6["opensearch"]
    opensearch.upsert(
        LexicalDoc(
            tenant_id="tenant-a",
            item_id="doc-a",
            source_zone=ZoneId.EPISODIC,
            text="alpha offline memory orchestration",
        )
    )
    opensearch.upsert(
        LexicalDoc(
            tenant_id="tenant-b",
            item_id="doc-b",
            source_zone=ZoneId.EPISODIC,
            text="beta private tenant knowledge",
        )
    )
    assert opensearch.search("tenant-a", "offline memory", 5) == ["doc-a"]
    assert opensearch.search("tenant-b", "private knowledge", 5) == ["doc-b"]
    assert opensearch.search("tenant-a", "private knowledge", 5) == []
    opensearch.upsert(
        LexicalDoc(
            tenant_id="tenant-a",
            item_id="doc-a",
            source_zone=ZoneId.EPISODIC,
            text="gamma updated offline memory",
        )
    )
    assert opensearch.search("tenant-a", "gamma", 5) == ["doc-a"]
    assert opensearch.search("tenant-a", "alpha", 5) == []
    opensearch.delete("tenant-a", "doc-a")
    assert opensearch.search("tenant-a", "gamma", 5) == []


def test_live_hybrid_qdrant_opensearch_fetch(shape_b_zone6: dict[str, Any]) -> None:
    repo = HybridRetrievalIndexRepository(
        vector_index=shape_b_zone6["qdrant"],
        lexical_index=shape_b_zone6["opensearch"],
    )
    repo.index_item(
        tenant_id="hybrid-a",
        item_id="h-1",
        source_zone=ZoneId.EPISODIC,
        text="cobalt launch code remembered",
        vector=(1.0, 0.0, 0.0),
        model_id="m1",
    )
    repo.index_item(
        tenant_id="hybrid-b",
        item_id="h-2",
        source_zone=ZoneId.EPISODIC,
        text="cobalt launch code other tenant",
        vector=(1.0, 0.0, 0.0),
        model_id="m1",
    )
    hits = repo.fetch(
        ZoneQuery(
            tenant_id="hybrid-a",
            task="cobalt launch",
            query_embedding=(1.0, 0.0, 0.0),
            max_items=5,
            min_provenance_conf=0.0,
        )
    )
    assert [item.item_id for item in hits] == ["h-1"]
    repo.delete_item("hybrid-a", "h-1")
    remaining = repo.fetch(
        ZoneQuery(
            tenant_id="hybrid-a",
            task="cobalt launch",
            query_embedding=(1.0, 0.0, 0.0),
            max_items=5,
            min_provenance_conf=0.0,
        )
    )
    assert remaining == []
