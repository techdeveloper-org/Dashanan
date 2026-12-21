"""Shape A offline DPDP erasure cascade tests (AC-013)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import jwt
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context
from dashanan.domain.consolidated_blob import ByteRange, ManifestEntry, compute_blob_id
from dashanan.domain.ports import ZoneQuery
from dashanan.domain.procedure import Procedure
from dashanan.domain.semantic_memory import GeneralFact, SemanticEdge
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.local_object_store import LocalObjectStore

_JWT_KEY = bytes(range(32))
_TENANT_KEY = bytes(range(32, 64))
_TENANT = "tenant-a"
_SUBJECT = "subj-99"


class _LocalProvider:
    """Local embedding double."""

    is_local = True
    model_id = "fake-embed-v1"

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Return a fixed 4-d vector."""
        return [0.1, 0.2, 0.3, 0.4]


def _token(scope: str, tenant: str = _TENANT) -> str:
    """Sign a test JWT."""
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": tenant,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 300,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str, tenant: str = _TENANT) -> dict[str, str]:
    """Authorization header."""
    return {"Authorization": f"Bearer {_token(scope, tenant)}"}


def _write(
    client: TestClient, text: str, subject_id: str | None = None, hint: str = "2-episodic"
) -> tuple[str, str]:
    """POST one write with optional provenance.subject_id and return (write_id, session_id)."""
    provenance: dict[str, object] = {"source_type": "user_stated", "purpose": "qa"}
    if subject_id:
        provenance["subject_id"] = subject_id
    session_id = f"s-{uuid.uuid4().hex[:6]}"
    response = client.post(
        "/memory/write",
        json={
            "session_id": session_id,
            "content": {"text": text, "zone_hint": hint},
            "provenance": provenance,
        },
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
    )
    assert response.status_code == 202, response.text
    return response.json()["write_id"], session_id


def test_offline_erasure_cascade_removes_subject_across_all_local_zones(tmp_path: Path) -> None:
    """DELETE subject erases every Shape A copy and keeps other data + provenance."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_LocalProvider(),
        zone8_object_store_dir=tmp_path / "zone8",
    )
    app = create_app(ctx)
    with TestClient(app) as client:
        subject_item, _subject_session = _write(client, "subject secret fact", _SUBJECT)
        other_item, _other_session = _write(client, "unrelated fact", "subj-other")
        unlinked_item, _unlinked_session = _write(client, "unlinked fact")
        working_subject, working_session = _write(client, "working secret", _SUBJECT, hint="working")
        # Direct seeds for semantic, entity, procedural and Zone 8.
        ctx.shape_a_semantic.insert_edge(
            SemanticEdge(
                tenant_id=_TENANT,
                edge_id="edge-1",
                subject_ref=_SUBJECT,
                predicate="is_a",
                object_ref="person",
            )
        )
        ctx.shape_a_semantic.insert_edge(
            SemanticEdge(
                tenant_id=_TENANT,
                edge_id="edge-keep",
                subject_ref="someone-else",
                predicate="is_a",
                object_ref="person",
            )
        )
        ctx.shape_a_semantic.insert_general_fact(
            GeneralFact(
                tenant_id=_TENANT,
                fact_id="fact-1",
                statement="secret statement",
                subject_scope=_SUBJECT,
            )
        )
        ctx.entity_memory_repository.write_attribute(
            _TENANT, _SUBJECT, "plan", "gold", provenance_id=str(uuid.uuid4())
        )
        ctx.procedural_repository.commit(
            Procedure(
                tenant_id=_TENANT,
                task_signature_hash="proc-1",
                steps=("a", "b"),
                success_count=1,
                failure_count=0,
                last_used_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        ctx.shape_a_subject_index.add(_TENANT, _SUBJECT, "proc-1")
        blob_id = compute_blob_id(b"archived secret bytes")
        other_blob_id = compute_blob_id(b"other archived bytes")
        ctx.zone8_object_store.put_if_absent(blob_id, b"archived secret bytes")
        ctx.zone8_object_store.put_if_absent(other_blob_id, b"other archived bytes")
        ctx.shape_a_manifest.insert_batch(
            [
                ManifestEntry(
                    tenant_id=_TENANT,
                    item_id="arch-1",
                    blob_id=blob_id,
                    byte_range=ByteRange(0, len(b"archived secret bytes")),
                    compression_generation=1,
                    source_zone=ZoneId.EPISODIC,
                    written_at=datetime(2026, 1, 1, tzinfo=UTC),
                    subject_id=_SUBJECT,
                ),
                ManifestEntry(
                    tenant_id=_TENANT,
                    item_id="arch-keep",
                    blob_id=other_blob_id,
                    byte_range=ByteRange(0, len(b"other archived bytes")),
                    compression_generation=1,
                    source_zone=ZoneId.EPISODIC,
                    written_at=datetime(2026, 1, 1, tzinfo=UTC),
                    subject_id="subj-other",
                ),
            ]
        )
        ctx.zone8_subject_index.record_item(_TENANT, _SUBJECT, "arch-1")
        ctx.zone8_key_store.get_or_create_key(_TENANT, _SUBJECT)

        erased = client.delete(
            f"/tenants/{_TENANT}/subjects/{_SUBJECT}", headers=_auth("admin:tenants")
        )
        assert erased.status_code == 202, erased.text
        second = client.delete(
            f"/tenants/{_TENANT}/subjects/{_SUBJECT}", headers=_auth("admin:tenants")
        )
        assert second.status_code == 202

    episode_ids = {e.episode_id for e in ctx.shape_a_episodic.all_episodes(_TENANT)}
    assert subject_item not in episode_ids
    assert other_item in episode_ids
    assert unlinked_item in episode_ids  # rows with no subject link are never guessed
    assert ctx.working_repository.get(_TENANT, working_session, working_subject) is None
    remaining_working = ctx.working_repository.fetch(
        ZoneQuery(
            tenant_id=_TENANT,
            task=None,
            query_embedding=None,
            max_items=50,
            min_provenance_conf=0.0,
        )
    )
    assert working_subject not in {item.item_id for item in remaining_working}
    catalog_ids = {entry["item_id"] for entry in ctx.shape_a_retrieval_index.catalog_snapshot(_TENANT)}
    assert subject_item not in catalog_ids
    assert other_item in catalog_ids
    assert ctx.shape_a_semantic.find_fact_by_id(_TENANT, "fact-1") is None
    assert [e.edge_id for e in ctx.shape_a_semantic.find_edges_by_subject(_TENANT, _SUBJECT)] == []
    assert [e.edge_id for e in ctx.shape_a_semantic.find_edges_by_subject(_TENANT, "someone-else")] == ["edge-keep"]
    assert ctx.entity_memory_repository.get_entity(_TENANT, _SUBJECT) is None
    assert ctx.procedural_repository.get_by_task_signature_hash(_TENANT, "proc-1") is None
    assert ctx.shape_a_manifest.find_by_item_id(_TENANT, "arch-1") is None
    assert ctx.shape_a_manifest.find_by_item_id(_TENANT, "arch-keep") is not None
    store: LocalObjectStore = ctx.zone8_object_store
    assert store.delete(blob_id) is False  # blob already removed by the cascade
    assert store.get_range(other_blob_id, ByteRange(0, 5)) == b"other"
    assert ctx.zone8_key_store.get_key(_TENANT, _SUBJECT) is None
    assert ctx.zone8_subject_index.find_item_ids(_TENANT, _SUBJECT) == ()
    assert ctx.shape_a_subject_index.items_for_subject(_TENANT, _SUBJECT) == ()
    # Provenance chain remains intact and verifiable for the erased item.
    assert ctx.shape_a_provenance.find_by_item_id(_TENANT, subject_item)


def test_provenance_subject_id_is_documented_for_erasure_attribution() -> None:
    """OpenAPI schema documents subject_id as the erasure-attribution contract."""
    from dashanan.api import schemas as sc

    schema = sc.ProvenanceWriteBlock.model_json_schema()
    description = schema["properties"]["subject_id"].get("description", "")
    assert "erasure" in description.lower()
    assert "subject" in description.lower()
