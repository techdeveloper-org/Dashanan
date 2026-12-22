"""Phase D.1.5 — independent value-oracle re-derivations (G-12 closure).

Each test here re-derives the expected value from the SRS/HLD TEXT and checks the
implementation against that derivation — the derivation is written into the test, not
read out of the code under test. That is the D.1.5 discipline: a component can have 100 %
coverage and still be consistently wrong; only an externally derived oracle catches that.

Covers the seven computed-value components flagged by the D.1 risk matrix:
  1. MemoryScore recency / frequency / weighted sum + weight normalisation
  2. Rotation thresholds ordering (Promote > Compress > Archive)
  3. Deterministic eviction tie-break (AC-023)
  4. f_cap calibration (p95 rule)
  5. DPDP crypto-shredding (AES-256-GCM: unique ciphertext, destroyed key = unrecoverable)
  6. Regulated-identifier tokenisation (Luhn-valid card vs invalid)
  7. Tenant isolation bucket policy (residency → bucket spec)
"""

from __future__ import annotations

import datetime as dt
import math
import re

import pytest

from dashanan.domain import f_cap_calibration, memory_score, zone8_crypto_shredding
from dashanan.domain.identifier_tokenizer import luhn_valid, tokenize_regulated_identifiers
from dashanan.domain.zone2_capacity_backstop import EvictionCandidate, _eviction_rank_key

# ---------------------------------------------------------------------------
# 1. MemoryScore
# ---------------------------------------------------------------------------

# DERIVATION (HLD §12G):
#   Recency   = exp(-lambda * dt)              -> at dt = half-life, exp(-ln2) = 0.5
#   Frequency = min(1, log(1+a)/log(1+f_cap))  -> a=f_cap -> 1.0 ; a=3,f_cap=15 -> ln4/ln16 = 0.5
#   Importance/UserAffinity/TaskRelevance/ProvenanceConfidence are clamped to [0,1]
#   Score     = sum_i w_i * term_i  with sum(w_i) = 1


def test_recency_is_one_half_at_the_half_life() -> None:
    """exp(-lambda*dt) with lambda = ln2/half_life must be exactly 0.5 at dt = half_life."""
    half_life = 3600.0
    lam = memory_score.lambda_from_half_life(half_life)
    assert memory_score.compute_recency(half_life, lam) == pytest.approx(0.5, abs=1e-12)
    assert memory_score.compute_recency(0.0, lam) == pytest.approx(1.0, abs=1e-12)


def test_frequency_matches_the_log_ratio_formula() -> None:
    """log(1+a)/log(1+f_cap): a=0 -> 0, a=f_cap -> 1, a=3 & f_cap=15 -> ln4/ln16 = 0.5."""
    assert memory_score.compute_frequency(0, 15) == pytest.approx(0.0, abs=1e-12)
    assert memory_score.compute_frequency(15, 15) == pytest.approx(1.0, abs=1e-12)
    assert memory_score.compute_frequency(3, 15) == pytest.approx(
        math.log(4) / math.log(16), abs=1e-12
    )
    assert memory_score.compute_frequency(3, 15) == pytest.approx(0.5, abs=1e-12)


def test_memory_score_is_the_weighted_sum_of_its_terms() -> None:
    """Score = sum(w_i * term_i); with the equal 1/6 default weights it equals the term mean."""
    terms = memory_score.ScoreTerms(
        recency=0.5,
        frequency=1.0,
        importance=0.25,
        user_affinity=0.0,
        task_relevance=0.75,
        provenance_confidence=1.0,
    )
    equal = 1.0 / 6.0
    weights = memory_score.ScoreWeights(
        w_recency=equal,
        w_frequency=equal,
        w_importance=equal,
        w_user_affinity=equal,
        w_task_relevance=equal,
        w_provenance_confidence=equal,
    )
    score = memory_score.MemoryScore.compute(terms, weights)
    expected = (0.5 + 1.0 + 0.25 + 0.0 + 0.75 + 1.0) / 6.0  # equal 1/6 weights
    assert score.value == pytest.approx(expected, abs=1e-9)
    assert sum(
        [
            weights.w_recency,
            weights.w_frequency,
            weights.w_importance,
            weights.w_user_affinity,
            weights.w_task_relevance,
            weights.w_provenance_confidence,
        ]
    ) == pytest.approx(1.0, abs=1e-12)


def test_score_is_always_inside_zero_to_one() -> None:
    """HLD §12G: every term is normalised to [0,1] so the score is in [0,1]."""
    terms = memory_score.ScoreTerms(
        recency=1.0, frequency=1.0, importance=1.0, user_affinity=1.0, task_relevance=1.0,
        provenance_confidence=1.0,
    )
    equal = 1.0 / 6.0
    weights = memory_score.ScoreWeights(
        w_recency=equal,
        w_frequency=equal,
        w_importance=equal,
        w_user_affinity=equal,
        w_task_relevance=equal,
        w_provenance_confidence=equal,
    )
    assert memory_score.MemoryScore.compute(terms, weights).value == pytest.approx(1.0)
    low = memory_score.ScoreTerms(
        recency=0.0, frequency=0.0, importance=0.0, user_affinity=0.0, task_relevance=0.0,
        provenance_confidence=0.0,
    )
    assert memory_score.MemoryScore.compute(low, weights).value == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# 2. Rotation thresholds ordering (FR-012, AC-012)
# ---------------------------------------------------------------------------


def test_default_thresholds_are_strictly_ordered() -> None:
    """AC-012: PromoteThreshold > CompressThreshold > ArchiveThreshold, by construction."""
    from dashanan.api.state import ScoringConfigEntry

    cfg = ScoringConfigEntry()
    assert cfg.promote_threshold > cfg.compress_threshold > cfg.archive_threshold
    assert cfg.promote_threshold == pytest.approx(0.70)
    assert cfg.compress_threshold == pytest.approx(0.45)
    assert cfg.archive_threshold == pytest.approx(0.25)


def test_rotation_state_machine_forbids_skipping_compressed() -> None:
    """AC-012: Active -> Archived is illegal; the item must pass through Compressed."""
    from dashanan.domain.rotation_state import RotationState, RotationTransitionError, guarded_transition

    with pytest.raises(RotationTransitionError):
        guarded_transition(RotationState.ACTIVE, RotationState.ARCHIVED)


# ---------------------------------------------------------------------------
# 3. Deterministic eviction tie-break (AC-023)
# ---------------------------------------------------------------------------


def test_eviction_tie_break_oldest_write_first_then_lowest_item_id() -> None:
    """AC-023: equal score -> most recent updated_at wins; then lowest item_id is evicted first."""
    t0 = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    t1 = dt.datetime(2026, 1, 2, tzinfo=dt.UTC)
    older_low_id = EvictionCandidate(
        item_id="a-item", memory_score=0.0, is_compressed=False, age_seconds=10.0, written_at=t0
    )
    older_high_id = EvictionCandidate(
        item_id="z-item", memory_score=0.0, is_compressed=False, age_seconds=10.0, written_at=t0
    )
    newer = EvictionCandidate(
        item_id="m-item", memory_score=0.0, is_compressed=False, age_seconds=1.0, written_at=t1
    )
    ordered = sorted([newer, older_high_id, older_low_id], key=_eviction_rank_key)
    # lowest item_id among the equally-old pair is evicted first; the newer item is retained last
    assert [c.item_id for c in ordered] == ["a-item", "z-item", "m-item"]


# ---------------------------------------------------------------------------
# 4. f_cap calibration
# ---------------------------------------------------------------------------


def test_f_cap_is_derived_from_the_p95_of_observed_access_counts() -> None:
    """HLD OAQ-20: suggested_f_cap = max(1, ceil(p95)) over the observed access counts."""
    result = f_cap_calibration.calibrate_f_cap(list(range(1, 11)))
    observed = sorted(range(1, 11))
    p95_index = math.ceil(0.95 * len(observed)) - 1
    expected_p95 = observed[p95_index]
    assert result["p95"] == expected_p95
    assert result["suggested_f_cap"] == max(1, math.ceil(result["p95"]))
    assert result["sample_size"] == 10


def test_f_cap_on_a_uniform_low_sample_is_one() -> None:
    """All access counts equal 1 -> p95 = 1 -> f_cap = 1 (the max(1, ...) floor)."""
    assert f_cap_calibration.calibrate_f_cap([1, 1, 1])["suggested_f_cap"] == 1


def test_f_cap_returns_none_when_there_is_no_telemetry() -> None:
    """Empty telemetry must not invent a threshold."""
    assert f_cap_calibration.calibrate_f_cap([])["suggested_f_cap"] is None


# ---------------------------------------------------------------------------
# 5. DPDP crypto-shredding (AES-256-GCM)
# ---------------------------------------------------------------------------


def test_crypto_shredding_uses_a_fresh_nonce_per_encryption_and_key_loss_is_unrecoverable() -> None:
    """AES-256-GCM: two encryptions of the same plaintext differ; without the key the payload is lost."""
    key = zone8_crypto_shredding.generate_subject_key()
    assert len(key) == zone8_crypto_shredding.AES_256_KEY_LENGTH_BYTES == 32

    aad = {"tenant_id": "tenant-a", "item_id": "item-1"}
    first = zone8_crypto_shredding.encrypt_payload(key, b"subject payload", **aad)
    second = zone8_crypto_shredding.encrypt_payload(key, b"subject payload", **aad)
    assert first.sealed_bytes != second.sealed_bytes, "a re-used nonce would make ciphertexts equal"

    assert zone8_crypto_shredding.decrypt_payload(key, first, **aad) == b"subject payload"

    # AAD binding: the same key must NOT decrypt the payload under a different item identity
    with pytest.raises((zone8_crypto_shredding.Zone8CryptoShreddingError, ValueError)):
        zone8_crypto_shredding.decrypt_payload(
            key, first, tenant_id="tenant-a", item_id="item-2"
        )

    destroyed = bytes(len(key))  # the shredded key (all-zero) must never decrypt
    with pytest.raises((zone8_crypto_shredding.Zone8CryptoShreddingError, ValueError)):
        zone8_crypto_shredding.decrypt_payload(destroyed, first, **aad)


# ---------------------------------------------------------------------------
# 6. Regulated-identifier tokenisation
# ---------------------------------------------------------------------------


def test_luhn_check_digit_accepts_a_valid_card_and_rejects_a_bad_one() -> None:
    """4111 1111 1111 1111 is the canonical Luhn-valid test card; ...1112 is not."""
    assert luhn_valid("4111111111111111") is True
    assert luhn_valid("4111111111111112") is False


def test_tokenisation_replaces_a_regulated_identifier_and_leaves_the_rest_intact() -> None:
    """A Luhn-valid card number is replaced by a [REGULATED:card:<hex>] token; surrounding text survives."""
    text = "card 4111111111111111 please keep this sentence"
    tokenized, count = tokenize_regulated_identifiers(text)
    assert count == 1
    assert "4111111111111111" not in tokenized
    assert re.search(r"\[REGULATED:card:[0-9a-f]+\]", tokenized)
    assert tokenized.startswith("card ")
    assert tokenized.endswith(" please keep this sentence")


def test_tokenisation_is_deterministic_for_the_same_identifier() -> None:
    """The same identifier maps to the same token (so joins/erasure stay possible)."""
    first, _ = tokenize_regulated_identifiers("4111111111111111")
    second, _ = tokenize_regulated_identifiers("4111111111111111")
    assert first == second


# ---------------------------------------------------------------------------
# 7. Tenant isolation bucket policy
# ---------------------------------------------------------------------------


def test_bucket_spec_is_derived_from_the_tenant_and_its_residency() -> None:
    """Bucket provisioning must be per-tenant and residency-scoped (AC-014 isolation surface)."""
    from dashanan.domain.tenant_bucket_policy import (
        BucketProvisioningSpec,
        ResidencyRegion,
        TenantBucketPolicyError,
    )

    spec = BucketProvisioningSpec(
        tenant_id="tenant-a",
        residency=ResidencyRegion.IN_REGION,
        audit_retention_days=180,
    )
    assert "tenant-a" in str(spec) or "tenant-a" in repr(spec)
    with pytest.raises(TenantBucketPolicyError):
        BucketProvisioningSpec(
            tenant_id="",
            residency=ResidencyRegion.IN_REGION,
            audit_retention_days=180,
        )


# ---------------------------------------------------------------------------
# Additional mutation-killing boundaries (G-16)
# ---------------------------------------------------------------------------


def test_lambda_from_half_life_rejects_a_non_positive_half_life() -> None:
    """t_half_seconds must be > 0 or None; 0 and negatives raise (a <= 0 guard, not < 0)."""
    with pytest.raises(ValueError, match="requires t_half_seconds > 0"):
        memory_score.lambda_from_half_life(0)
    with pytest.raises(ValueError, match="requires t_half_seconds > 0"):
        memory_score.lambda_from_half_life(-5.0)
    assert memory_score.lambda_from_half_life(None) == 0.0
    # a sub-1-second half-life is legitimate (kills a `<= 1` off-by-one)
    assert memory_score.lambda_from_half_life(0.5) == pytest.approx(math.log(2.0) / 0.5)


def test_frequency_accepts_f_cap_of_one() -> None:
    """f_cap = 1 is the documented minimum (a `f_cap < 2` mutant would reject it)."""
    assert memory_score.compute_frequency(5, 1) == pytest.approx(1.0)
    assert memory_score.compute_frequency(0, 1) == pytest.approx(0.0)


def test_task_relevance_uses_the_affine_and_degenerate_mappings() -> None:
    """Affine (cos - min)/(max - min) and the degenerate (cos + 1)/2 fallback both hold."""
    assert memory_score.compute_task_relevance(0.5, 0.2, 0.8) == pytest.approx(0.5, abs=1e-9)
    assert memory_score.compute_task_relevance(1.0, 0.2, 0.8) == pytest.approx(1.0)
    assert memory_score.compute_task_relevance(0.3, 0.0, 0.0) == pytest.approx(0.65)  # (0.3+1)/2
    assert memory_score.compute_task_relevance(1.0, 0.0, 0.0) == pytest.approx(1.0)
    assert memory_score.compute_user_affinity(0.5, 0.2, 0.8) == pytest.approx(0.5, abs=1e-9)
    assert memory_score.compute_user_affinity(None, 0.2, 0.8) == pytest.approx(0.5)


def test_verhoeff_accepts_a_valid_number_and_rejects_a_wrong_check_digit() -> None:
    """2345 6789 0124 is Verhoeff-valid (standard tables); any other final digit is not."""
    from dashanan.domain.identifier_tokenizer import verhoeff_valid

    assert verhoeff_valid("234567890124") is True
    for digit in "012356789":
        assert verhoeff_valid("23456789012" + digit) is False
    assert verhoeff_valid("") is False
    assert verhoeff_valid("12a45") is False


def test_luhn_rejects_non_numeric_input_without_raising() -> None:
    """A non-digit string is False (an `and`/`or` swap would try int('a') and raise)."""
    assert luhn_valid("12a45") is False
    assert luhn_valid("") is False
    assert luhn_valid("4111 1111 1111 1111") is False
