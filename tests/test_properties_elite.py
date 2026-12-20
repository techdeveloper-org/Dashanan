"""Hypothesis property tests for elite invariants (standing rule 2)."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from dashanan.application.memory_score_engine import MemoryScoreEngine, ScoreInputs
from dashanan.domain.rotation_state import (
    RotationState,
    RotationTransitionError,
    guarded_transition,
)
from dashanan.domain.vector_entry import VectorEntry, cosine_similarity
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.in_memory_vector_index import InMemoryVectorIndex


@given(
    dt=st.floats(min_value=-1000.0, max_value=4_000_000.0, allow_nan=False, allow_infinity=False),
    half_life=st.one_of(st.none(), st.floats(min_value=1.0, max_value=10_000_000.0, allow_nan=False)),
    access=st.integers(min_value=0, max_value=100_000),
    f_cap=st.integers(min_value=1, max_value=100_000),
    tag=st.sampled_from([None, "critical", "high", "normal", "low", "unknown"]),
    conf=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
)
@settings(max_examples=120, deadline=None)
def test_memory_score_is_always_within_unit_interval(
    dt: float, half_life: float | None, access: int, f_cap: int, tag: str | None, conf: float
) -> None:
    """MemoryScore.value stays in [0, 1] for every valid ScoreInputs combination."""
    engine = MemoryScoreEngine()
    score = engine.score(
        ScoreInputs(
            dt_seconds=dt,
            half_life_seconds=half_life,
            access_count=access,
            f_cap=f_cap,
            importance_tag=tag,
            provenance_confidence=conf,
            user_cosine=None,
            task_cosine=None,
            cos_min=0.0,
            cos_max=1.0,
        )
    )
    assert 0.0 <= score.value <= 1.0


@given(a=st.tuples(st.floats(-10, 10), st.floats(-10, 10)))
@settings(max_examples=60, deadline=None)
def test_cosine_similarity_is_bounded_and_symmetric(a: tuple[float, float]) -> None:
    """Cosine similarity is symmetric and stays in [-1, 1]."""
    b = (0.3, -0.7)
    assert -1.0000001 <= cosine_similarity(a, b) <= 1.0000001
    assert cosine_similarity(a, b) == pytest.approx(cosine_similarity(b, a), abs=1e-12)


def test_guarded_transition_only_allows_active_to_compressed() -> None:
    """The locked state machine permits exactly one transition and never archived."""
    legal = {(RotationState.ACTIVE, RotationState.COMPRESSED)}
    for current in RotationState:
        for target in RotationState:
            if (current, target) in legal:
                assert guarded_transition(current, target) is target
            else:
                with pytest.raises(RotationTransitionError):
                    guarded_transition(current, target)


@given(
    tenants=st.lists(st.sampled_from(["t1", "t2", "t3"]), min_size=1, max_size=6),
    ids=st.lists(st.text(alphabet="abcdefg", min_size=1, max_size=6), min_size=1, max_size=6),
    vec=st.lists(st.floats(-1, 1, allow_nan=False), min_size=2, max_size=2),
)
@settings(max_examples=60, deadline=None)
def test_vector_search_never_returns_another_tenants_items(
    tenants: list[str], ids: list[str], vec: list[float]
) -> None:
    """Structural tenant isolation: search results are drawn only from own collection."""
    index = InMemoryVectorIndex()
    for i, tenant in enumerate(tenants):
        item_id = f"{ids[i % len(ids)]}-{i}"
        index.upsert(
            VectorEntry(
                tenant_id=tenant,
                item_id=item_id,
                source_zone=ZoneId.EPISODIC,
                model_id="m",
                vector=tuple(vec),
                quantization="none",
            )
        )
    query = tuple(vec)
    for tenant in set(tenants):
        own = {f"{ids[i % len(ids)]}-{i}" for i, t in enumerate(tenants) if t == tenant}
        results = index.search(tenant, query, top_k=50)
        assert set(results) <= own


def test_default_config_threshold_ordering_invariant() -> None:
    """Promote > Compress > Archive holds for every zone and scoring default."""
    from dashanan.api import state as st

    store = st.ZoneConfigStore()
    for zone in ZoneId:
        entry = store.get("t", zone)
        assert entry.promote_threshold > entry.compress_threshold > entry.archive_threshold
    scoring = st.ScoringConfigStore().get("t")
    assert scoring.promote_threshold > scoring.compress_threshold > scoring.archive_threshold
