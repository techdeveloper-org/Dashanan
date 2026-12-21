"""TaskRelevance/UserAffinity real cosine persistence tests (OAQ-5, OAQ-19)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context
from dashanan.application.session_embeddings import SessionEmbeddingStore
from dashanan.domain.episode import Episode, EpisodeState
from dashanan.domain.vector_entry import normalized_cosine

_JWT_KEY = bytes(range(32))
_TENANT_KEY = bytes(range(32, 64))
_TENANT = "tenant-a"


class _MappingProvider:
    """Local provider with deterministic text->vector mapping and calibration."""

    is_local = True
    model_id = "cal-model"
    cosine_calibration = (0.0, 1.0)

    def __init__(self, mapping: dict[str, list[float]]) -> None:
        self._mapping = mapping

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Return the mapped vector (fallback for unknown text)."""
        return self._mapping.get(text, [0.0, 0.0, 1.0, 0.0])


def _token(scope: str) -> str:
    """Sign a test JWT for the tenant."""
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": _TENANT,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 300,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str) -> dict[str, str]:
    """Authorization header."""
    return {"Authorization": f"Bearer {_token(scope)}"}


def _write(client: TestClient, session_id: str, text: str) -> str:
    """Write one episodic item."""
    response = client.post(
        "/memory/write",
        json={
            "session_id": session_id,
            "content": {"text": text, "zone_hint": "2-episodic"},
            "provenance": {"source_type": "user_stated", "purpose": "qa"},
        },
        headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
    )
    assert response.status_code == 202, response.text
    return response.json()["write_id"]


def test_normalized_cosine_is_bounded_min_max() -> None:
    """Adapter calibration maps cos_min..cos_max into 0..1 with clamping."""
    assert normalized_cosine(0.0, 0.0, 1.0) == 0.0
    assert normalized_cosine(1.0, 0.0, 1.0) == 1.0
    assert normalized_cosine(0.25, 0.0, 0.5) == pytest.approx(0.5)
    assert normalized_cosine(-5.0, 0.0, 1.0) == 0.0
    assert normalized_cosine(9.0, 0.0, 1.0) == 1.0
    assert normalized_cosine(0.4, 0.5, 0.5) == 0.0


def test_task_relevance_persists_raw_normalized_cosine_not_rrf_rank() -> None:
    """TaskRelevance on retrieved items equals calibrated raw cosine (OAQ-5)."""
    mapping = {
        "alpha fact": [0.8, 0.6],
        "beta fact": [0.6, 0.8],
        "gamma fact": [0.0, 1.0],
    }
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_MappingProvider(mapping),
    )
    app = create_app(ctx)
    with TestClient(app) as client:
        alpha_id = _write(client, "s1", "alpha fact")
        _write(client, "s1", "beta fact")
        _write(client, "s1", "gamma fact")
        assembled = client.post(
            "/context/assemble",
            json={
                "session_id": "s1",
                "task": "query",
                "query_embedding": [1.0, 0.0],
                "token_budget": 1024,
                "max_items": 10,
                "zones": ["2-episodic", "6-retrieval-index"],
            },
            headers=_auth("context:read"),
        )
        assert assembled.status_code == 200, assembled.text
        explained = client.post(f"/items/{alpha_id}/score:explain", headers=_auth("context:read"))
    stored = {e.episode_id: e.score_terms for e in ctx.shape_a_episodic.all_episodes(_TENANT)}
    assert stored[alpha_id]["task_relevance"] == pytest.approx(0.8, abs=1e-6)
    values = sorted(
        round(terms["task_relevance"], 4) for terms in stored.values() if "task_relevance" in terms
    )
    assert values == [0.0, 0.6, 0.8]
    assert explained.status_code == 200
    assert explained.json()["score_terms"]["task_relevance"] == pytest.approx(0.8, abs=1e-6)


def test_user_affinity_compares_current_query_with_other_sessions() -> None:
    """UserAffinity is the calibrated cosine to the mean of other session means."""
    mapping = {"s1 fact": [1.0, 0.0], "s2 fact": [1.0, 0.0], "s3 fact": [1.0, 0.0]}
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=_MappingProvider(mapping),
    )
    app = create_app(ctx)
    with TestClient(app) as client:
        s1_id = _write(client, "sess-1", "s1 fact")
        s2_id = _write(client, "sess-2", "s2 fact")
        s3_id = _write(client, "sess-3", "s3 fact")
        for session_id, vector in (
            ("sess-1", [1.0, 0.0]),
            ("sess-2", [1.0, 0.0]),
            ("sess-3", [0.0, 1.0]),
        ):
            response = client.post(
                "/context/assemble",
                json={
                    "session_id": session_id,
                    "task": "q",
                    "query_embedding": vector,
                    "token_budget": 1024,
                    "max_items": 10,
                },
                headers=_auth("context:read"),
            )
            assert response.status_code == 200, response.text
    stored = {e.episode_id: e.score_terms for e in ctx.shape_a_episodic.all_episodes(_TENANT)}
    assert "user_affinity" not in stored[s1_id]
    assert stored[s2_id]["user_affinity"] == pytest.approx(1.0, abs=1e-6)
    assert stored[s3_id]["user_affinity"] == pytest.approx(0.0, abs=1e-6)


def test_rotation_runtime_uses_persisted_task_and_user_terms() -> None:
    """The rotation score honours persisted TaskRelevance/UserAffinity overrides."""
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
    )
    repo = ctx.shape_a_episodic
    base = Episode(
        tenant_id="t1",
        session_id="s1",
        episode_id="ep-plain",
        seq=0,
        occurred_at=ctx.clock.now(),
        written_at=ctx.clock.now(),
        payload="p",
        actors=(),
        token_count=4,
        state=EpisodeState.ACTIVE,
        score_terms={},
    )
    tuned = Episode(
        tenant_id="t1",
        session_id="s1",
        episode_id="ep-tuned",
        seq=1,
        occurred_at=ctx.clock.now(),
        written_at=ctx.clock.now(),
        payload="p",
        actors=(),
        token_count=4,
        state=EpisodeState.ACTIVE,
        score_terms={"task_relevance": 1.0, "user_affinity": 1.0},
    )
    repo.append(base)
    repo.append(tuned)
    runtime = ctx.episodic_rotation_runtime
    plain_score = runtime.score_episode("t1", base)
    tuned_score = runtime.score_episode("t1", tuned)
    assert tuned_score.terms.task_relevance == 1.0
    assert tuned_score.terms.user_affinity == 1.0
    assert tuned_score.value > plain_score.value


def test_session_embedding_store_persists_means_across_restart(tmp_path: Path) -> None:
    """Session means survive a SQLite restart and stay per tenant/model."""
    db_path = tmp_path / "sessions.db"
    store = SessionEmbeddingStore(db_path)
    store.record("t1", "s1", "m1", [1.0, 0.0])
    store.record("t1", "s1", "m1", [1.0, 0.0])
    store.record("t1", "s2", "m1", [0.0, 1.0])
    reopened = SessionEmbeddingStore(db_path)
    assert reopened.mean_for("t1", "s1", "m1") == (1.0, 0.0)
    assert reopened.user_affinity_cosine("t1", "s2", "m1", [1.0, 0.0]) == pytest.approx(1.0, abs=1e-6)
    assert reopened.user_affinity_cosine("t1", "s1", "m1", [1.0, 0.0]) == pytest.approx(0.0, abs=1e-6)
    assert reopened.user_affinity_cosine("t2", "s1", "m1", [1.0, 0.0]) is None
