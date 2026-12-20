"""Executable tests for SRS AC-018, AC-019 and AC-020."""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import AppContext, build_app_context
from dashanan.application.shape_a_lifecycle import (
    make_evict_expired_working_job,
    make_working_promotion_job,
)
from dashanan.domain.identifier_tokenizer import (
    tokenize_regulated_identifiers,
    verhoeff_valid,
)
from dashanan.infrastructure.working_memory_lru_repository import (
    WorkingMemoryLRURepository,
)

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))
_TENANT = "tenant-a"


class _LocalProvider:
    """Local embedding double."""

    model_id = "fake-embed-v1"
    is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Return a fixed vector."""
        return (0.1, 0.2, 0.3, 0.4)


def _token(scope: str) -> str:
    """Sign a test JWT."""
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


def _ctx(provider: object = None) -> AppContext:
    """Shape A app context."""
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=provider,
    )


# ------------------------------------------------------------------ AC-019 ---


def test_tokenizer_replaces_aadhaar_pan_and_card_with_tokens() -> None:
    """AC-019: valid Aadhaar (Verhoeff), PAN and Luhn card become tokens."""
    assert verhoeff_valid("234123412346") is True
    text = "Note: Aadhaar 2341 2341 2346, PAN ABCDE1234F, card 4111 1111 1111 1111. Keep this sentence."
    tokenized, count = tokenize_regulated_identifiers(text, enabled=("aadhaar", "pan", "card"))
    assert count == 3
    assert "2341 2341 2346" not in tokenized
    assert "ABCDE1234F" not in tokenized
    assert "4111 1111 1111 1111" not in tokenized
    assert "[REGULATED:aadhaar:" in tokenized
    assert "[REGULATED:pan:" in tokenized
    assert "[REGULATED:card:" in tokenized
    assert "Keep this sentence." in tokenized


def test_tokenizer_leaves_invalid_or_disabled_identifiers_untouched() -> None:
    """Invalid checksums and disabled kinds stay unredacted."""
    bad_aadhaar = "234123412347"
    bad_card = "4111 1111 1111 1112"
    assert verhoeff_valid(bad_aadhaar) is False
    text = f"numbers {bad_aadhaar} and {bad_card} and PAN ABCDE1234F"
    tokenized, count = tokenize_regulated_identifiers(text, enabled=("aadhaar", "card"))
    assert count == 0
    assert tokenized == text
    tokenized_none, count_none = tokenize_regulated_identifiers(text, enabled=())
    assert tokenized_none == text and count_none == 0


def test_tokenizer_is_deterministic_per_kind_and_value() -> None:
    """Same identifier yields the same token; different values differ."""
    first, _ = tokenize_regulated_identifiers("ABCDE1234F", enabled=("pan",), salt="s")
    second, _ = tokenize_regulated_identifiers("ABCDE1234F", enabled=("pan",), salt="s")
    other, _ = tokenize_regulated_identifiers("ZZZZZ9999Z", enabled=("pan",), salt="s")
    assert first == second
    assert first != other


def test_api_write_tokenizes_regulated_identifiers_before_persistence() -> None:
    """AC-019: POST /memory/write stores tokens in zone, working mirror and Zone 6."""
    ctx = _ctx(_LocalProvider())
    app = create_app(ctx)
    text = (
        "Customer note: Aadhaar 2341 2341 2346, PAN ABCDE1234F, "
        "card 4111 1111 1111 1111. Keep this sentence."
    )
    with TestClient(app) as client:
        response = client.post(
            "/memory/write",
            json={
                "session_id": "ac019",
                "content": {"text": text, "zone_hint": "2-episodic"},
                "provenance": {"source_type": "user_stated", "purpose": "qa"},
            },
            headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        )
    assert response.status_code == 202, response.text
    episodes = ctx.shape_a_episodic.all_episodes(_TENANT)
    assert len(episodes) == 1
    stored = episodes[0].payload
    assert "2341 2341 2346" not in stored
    assert "ABCDE1234F" not in stored
    assert "4111 1111 1111 1111" not in stored
    assert "[REGULATED:aadhaar:" in stored
    assert "Keep this sentence." in stored
    index_snapshot = ctx.shape_a_retrieval_index.catalog_snapshot(_TENANT)
    assert index_snapshot and "[REGULATED:pan:" in index_snapshot[0]["text"]
    working = ctx.working_repository.items_for_session(_TENANT, "ac019")
    assert working and "ABCDE1234F" not in working[0].payload
    assert ctx.shape_a_provenance.find_by_item_id(_TENANT, episodes[0].episode_id)


# ------------------------------------------------------------------ AC-018 ---


class _RecordingBus:
    """Event bus that snapshots both stores at publish time."""

    def __init__(self, ctx: AppContext) -> None:
        self._ctx = ctx
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.snapshots: list[tuple[str, dict[str, Any]]] = []

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        """Record the event and a snapshot of working/episodic state right now."""
        self.events.append((event_type, payload))
        session = str(payload.get("session_id", "s1"))
        self.snapshots.append(
            (
                event_type,
                {
                    "episodic": [
                        e.episode_id for e in self._ctx.shape_a_episodic.all_episodes(_TENANT)
                    ],
                    "working": [
                        item.item_id
                        for item in self._ctx.working_repository.items_for_session(
                            _TENANT, session, sweep_expired=False
                        )
                    ],
                },
            )
        )


def test_promotion_commits_and_publishes_before_working_eviction() -> None:
    """AC-018: target write + memory.promoted happened while item still in Zone 1."""
    clock = datetime(2026, 6, 1, tzinfo=UTC)

    class _FixedClock:
        def now(self) -> datetime:
            return clock

    ctx = _ctx()
    ctx.working_repository = WorkingMemoryLRURepository(clock=_FixedClock(), idle_ttl_seconds=1)
    bus = _RecordingBus(ctx)
    ctx.event_bus = bus
    ctx.working_repository.put(
        _TENANT, "s1", "item-promote", "remember this fact", 4, score_terms={"recency": 0.9}
    )
    ctx.working_repository.put(
        _TENANT, "s1", "item-low", "not important", 3, score_terms={"recency": 0.1}
    )
    outcome = make_working_promotion_job(ctx)()
    assert outcome == {"promoted": 1}
    assert [e[0] for e in bus.events] == ["memory.promoted"]
    payload = bus.events[0][1]
    assert payload["item_id"] == "item-promote"
    snapshot = bus.snapshots[0][1]
    assert "item-promote" in snapshot["episodic"], "target write must be committed before the event"
    assert "item-promote" in snapshot["working"], "item must still be in Zone 1 when the event fires"
    # After the job, the promoted item left Zone 1; the low-score item stayed.
    remaining = [i.item_id for i in ctx.working_repository.items_for_session(_TENANT, "s1")]
    assert remaining == ["item-low"]
    promoted_episodes = ctx.shape_a_episodic.all_episodes(_TENANT)
    assert [e.episode_id for e in promoted_episodes] == ["item-promote"]


def test_promotion_and_expiry_in_one_sweep_keeps_promoted_item() -> None:
    """AC-018: a high-score item eligible for TTL eviction is promoted, not lost."""

    class _MutableClock:
        def __init__(self) -> None:
            self.now_value = datetime(2026, 6, 1, tzinfo=UTC)

        def now(self) -> datetime:
            return self.now_value

    clock = _MutableClock()
    ctx = _ctx()
    ctx.working_repository = WorkingMemoryLRURepository(clock=clock, idle_ttl_seconds=10)
    ctx.event_bus = _RecordingBus(ctx)
    ctx.working_repository.put(
        _TENANT, "s1", "item-hot", "promote me", 3, score_terms={"recency": 0.95}
    )
    ctx.working_repository.put(
        _TENANT, "s1", "item-cold", "let me expire", 3, score_terms={"recency": 0.05}
    )
    clock.now_value = clock.now_value + timedelta(seconds=60)
    assert make_working_promotion_job(ctx)() == {"promoted": 1}
    evicted = make_evict_expired_working_job(ctx)()
    assert evicted["evicted"] == 1
    assert [e.episode_id for e in ctx.shape_a_episodic.all_episodes(_TENANT)] == ["item-hot"]
    assert ctx.working_repository.items_for_session(_TENANT, "s1") == []


def test_promotion_failure_leaves_item_in_working_memory(monkeypatch) -> None:
    """If the Zone 2 append fails the item is never evicted from Zone 1."""
    ctx = _ctx()
    ctx.event_bus = _RecordingBus(ctx)
    ctx.working_repository.put(
        _TENANT, "s1", "item-promote", "data", 1, score_terms={"recency": 0.99}
    )

    def boom(_episode: object) -> None:
        raise RuntimeError("zone 2 down")

    monkeypatch.setattr(ctx.shape_a_episodic, "append", boom)
    try:
        make_working_promotion_job(ctx)()
    except RuntimeError:
        pass
    else:
        raise AssertionError("append failure must propagate")
    assert [i.item_id for i in ctx.working_repository.items_for_session(_TENANT, "s1")] == [
        "item-promote"
    ]


def test_promotion_ignores_items_below_threshold() -> None:
    """Items with mean score below PromoteThreshold are left in Zone 1."""
    ctx = _ctx()
    ctx.event_bus = _RecordingBus(ctx)
    ctx.working_repository.put(
        _TENANT, "s1", "item-mid", "data", 1, score_terms={"recency": 0.69}
    )
    assert make_working_promotion_job(ctx, promote_threshold=0.70)() == {"promoted": 0}
    assert [i.item_id for i in ctx.working_repository.items_for_session(_TENANT, "s1")] == [
        "item-mid"
    ]


# ------------------------------------------------------------------ AC-020 ---


def test_score_explain_response_exposes_bounded_terms_and_unit_weights() -> None:
    """AC-020: terms lie in [0,1] and configured weights sum to 1 in score:explain."""
    ctx = _ctx(_LocalProvider())
    app = create_app(ctx)
    with TestClient(app) as client:
        write = client.post(
            "/memory/write",
            json={
                "session_id": "ac020",
                "content": {"text": "score explain probe", "zone_hint": "2-episodic"},
                "provenance": {"source_type": "user_stated", "purpose": "qa"},
            },
            headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        )
        assert write.status_code == 202, write.text
        write_id = write.json()["write_id"]
        explained = client.post(
            f"/items/{write_id}/score:explain", headers=_auth("context:read")
        )
    assert explained.status_code == 200, explained.text
    body = explained.json()
    terms = body["score_terms"]
    for name in (
        "recency",
        "frequency",
        "importance",
        "task_relevance",
        "user_affinity",
        "provenance_confidence",
    ):
        assert 0.0 <= terms[name] <= 1.0, (name, terms[name])
    weights = body["weights"]
    assert set(weights) == {"w1", "w2", "w3", "w4", "w5", "w6"}
    assert abs(sum(weights.values()) - 1.0) < 1e-6
    assert 0.0 <= body["score"] <= 1.0
    # Real per-term values, not a placeholder mirror of the scalar score.
    assert terms["importance"] == 0.5
    assert terms["recency"] > 0.99
    assert 0.14 < terms["frequency"] < 0.16
    assert len({round(value, 6) for value in terms.values()}) >= 4
