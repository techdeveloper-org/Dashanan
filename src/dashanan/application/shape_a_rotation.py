"""Shape A RotationEngine runtime: shared timer wheel, ports, scoring, config.

One `ShapeARotationRuntime` per application context owns the Zone 2
`RotationEngine` (its timer wheel lives for the whole process), the two ports
backed by the episodic store, and the scoring function used to compute
deadlines. Write paths call `schedule_episode` immediately after an episodic
append; the lifecycle sweep re-schedules live items and runs the engine sweep.
"""

from __future__ import annotations

import os
import time
from dataclasses import replace
from typing import Any

from dashanan.application.memory_score_engine import MemoryScoreEngine, ScoreInputs
from dashanan.application.rotation_engine import (
    RotationCandidateSnapshot,
    RotationCompressionResult,
    RotationEngine,
    RotationEnginePortError,
    RotationScheduleOutcome,
    RotationSweepResult,
)
from dashanan.domain.f_cap_calibration import calibrate_f_cap
from dashanan.domain.memory_score import ScoreWeights
from dashanan.domain.rotation_deadline import weighted_non_recency_sum
from dashanan.domain.rotation_state import RotationState
from dashanan.domain.rotation_zone_policy import RotationZonePolicy
from dashanan.domain.zone import ZoneId

DEFAULT_EPISODIC_HALF_LIFE_SECONDS = 172_800.0
DEFAULT_EPISODIC_COMPRESS_THRESHOLD = 0.35
DEFAULT_EPISODIC_F_CAP = 100
DEFAULT_EPISODIC_MAX_AGE_SECONDS = 2_592_000.0
MIN_F_CAP_TELEMETRY_SAMPLE = 30
F_CAP_TELEMETRY_CACHE_SECONDS = 30.0


class _SchedulingClock:
    """Clock that can temporarily report an episode's write instant."""

    def __init__(self, context: Any) -> None:
        self._context = context
        self.override: Any = None

    def now(self) -> Any:
        """Return the override when scheduling, otherwise the context clock."""
        return self._context.clock.now() if self.override is None else self.override


class _ContextEventBus:
    """Delegate event publication to the context's current event bus."""

    def __init__(self, context: Any) -> None:
        self._context = context

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        """Publish through the context event bus."""
        self._context.event_bus.publish(event_type, payload)


def _rotation_state_for(episode_state_value: str) -> RotationState:
    """Map the episodic state wire value onto the shared RotationState."""
    try:
        return RotationState(episode_state_value)
    except ValueError as exc:  # pragma: no cover - locked shared value set
        raise RotationEnginePortError(f"unknown episodic state {episode_state_value!r}") from exc


class ShapeAEpisodicCandidatePort:
    """RotationCandidatePort backed by an episodic repository."""

    def __init__(self, episodic: Any, score_episode: Any) -> None:
        """Bind the candidate port to its store and scoring callable."""
        self._episodic = episodic
        self._score_episode = score_episode

    def current_state(
        self, tenant_id: str, zone_id: ZoneId, item_id: str
    ) -> RotationCandidateSnapshot:
        """Return the episode's live state and freshly computed score."""
        episode = self._episodic.get_episode(tenant_id, item_id)
        if episode is None:
            raise RotationEnginePortError(
                f"episode {item_id!r} not found for tenant {tenant_id!r}"
            )
        return RotationCandidateSnapshot(
            lifecycle_state=_rotation_state_for(episode.state.value),
            memory_score=float(self._score_episode(tenant_id, episode).value),
        )


class ShapeAEpisodicTransitionPort:
    """RotationTransitionPort persisting ACTIVE -> COMPRESSED in Zone 2."""

    def __init__(self, episodic: Any) -> None:
        """Bind the transition port to its episodic repository."""
        self._episodic = episodic

    def compress(
        self, tenant_id: str, zone_id: ZoneId, item_id: str
    ) -> RotationCompressionResult:
        """Mark the episode COMPRESSED and return generation/token metadata."""
        outcome = self._episodic.mark_compressed(tenant_id, item_id)
        if outcome is None:
            raise RotationEnginePortError(
                f"episode {item_id!r} could not be compressed for tenant {tenant_id!r}"
            )
        generation, original_tokens, compressed_tokens = outcome
        return RotationCompressionResult(
            generation=generation,
            original_tokens=original_tokens,
            compressed_tokens=compressed_tokens,
        )


class ShapeARotationRuntime:
    """Shared RotationEngine + scoring + tenant configuration for Zone 2."""

    def __init__(
        self,
        context: Any,
        *,
        half_life_seconds: float = DEFAULT_EPISODIC_HALF_LIFE_SECONDS,
        compress_threshold: float = DEFAULT_EPISODIC_COMPRESS_THRESHOLD,
        f_cap: int | None = None,
        max_age_seconds: float = DEFAULT_EPISODIC_MAX_AGE_SECONDS,
    ) -> None:
        """Create the runtime around an application context."""
        self._context = context
        self._half_life = half_life_seconds
        self._default_threshold = compress_threshold
        self._explicit_f_cap = f_cap
        self._default_max_age = max_age_seconds
        self._telemetry_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        raw_min = os.environ.get("DASHANAN_F_CAP_TELEMETRY_MIN_SAMPLE", "").strip()
        self._min_telemetry_sample = int(raw_min) if raw_min else MIN_F_CAP_TELEMETRY_SAMPLE
        if self._min_telemetry_sample < 1:
            raise ValueError("DASHANAN_F_CAP_TELEMETRY_MIN_SAMPLE must be >= 1")
        raw_cache = os.environ.get("DASHANAN_F_CAP_TELEMETRY_CACHE_SECONDS", "").strip()
        self._telemetry_cache_seconds = float(raw_cache) if raw_cache else F_CAP_TELEMETRY_CACHE_SECONDS
        self._scheduling_clock = _SchedulingClock(context)
        self._engine = RotationEngine(
            transition_port=ShapeAEpisodicTransitionPort(context.shape_a_episodic),
            candidate_port=ShapeAEpisodicCandidatePort(
                context.shape_a_episodic, self.score_episode
            ),
            event_bus=_ContextEventBus(context),
            clock=self._scheduling_clock,
        )

    def _zone_config(self, tenant_id: str) -> Any:
        """Return the tenant's episodic ZoneConfigEntry, or None."""
        store = getattr(self._context, "zone_config_store", None)
        if store is None:
            return None
        return store.get(tenant_id, ZoneId.EPISODIC)

    def policy_for(self, tenant_id: str) -> RotationZonePolicy:
        """Build the tenant's RotationZonePolicy from config or defaults."""
        cfg = self._zone_config(tenant_id)
        threshold = (
            float(cfg.compress_threshold) if cfg is not None else self._default_threshold
        )
        max_age = self._default_max_age
        if cfg is not None and getattr(cfg, "max_age_seconds", None):
            max_age = float(cfg.max_age_seconds)
        return RotationZonePolicy.for_zone(
            t_half_seconds=self._half_life,
            compress_threshold=threshold,
            max_age_seconds=max_age,
        )

    def f_cap_resolution(self, tenant_id: str) -> dict[str, Any]:
        """Resolve f_cap with its source: explicit > config > telemetry (>=30) > default."""
        if self._explicit_f_cap is not None:
            return {"f_cap": int(self._explicit_f_cap), "source": "explicit"}
        cfg = self._zone_config(tenant_id)
        if cfg is not None and getattr(cfg, "f_cap_configured", False):
            return {"f_cap": int(cfg.f_cap), "source": "config"}
        now = time.monotonic()
        cached = self._telemetry_cache.get(tenant_id)
        if cached is not None and now - cached[0] < self._telemetry_cache_seconds:
            stats = cached[1]
        else:
            sampler = getattr(self._context.shape_a_episodic, "access_count_sample", None)
            sample: list[int] = []
            if sampler is not None:
                try:
                    sample = list(sampler(tenant_id))
                except Exception:  # noqa: BLE001 -- telemetry is best effort
                    sample = []
            stats = calibrate_f_cap(sample)
            self._telemetry_cache[tenant_id] = (now, stats)
        if (
            stats.get("suggested_f_cap") is not None
            and int(stats.get("sample_size", 0)) >= self._min_telemetry_sample
            and int(stats.get("max", 1)) > 1
        ):
            return {
                "f_cap": int(stats["suggested_f_cap"]),
                "source": "telemetry",
                "telemetry_sample": int(stats["sample_size"]),
            }
        fallback = (
            int(cfg.f_cap)
            if cfg is not None and getattr(cfg, "f_cap", None)
            else DEFAULT_EPISODIC_F_CAP
        )
        return {
            "f_cap": fallback,
            "source": "default",
            "telemetry_sample": int(stats.get("sample_size", 0)),
        }

    def f_cap_for(self, tenant_id: str) -> int:
        """Effective f_cap for the tenant (see f_cap_resolution)."""
        return int(self.f_cap_resolution(tenant_id)["f_cap"])

    def _weights_for(self, tenant_id: str) -> ScoreWeights | None:
        """Tenant scoring weights from ScoringConfigStore when attached."""
        store = getattr(self._context, "scoring_config_store", None)
        if store is None:
            return None
        cfg = store.get(tenant_id)
        return ScoreWeights(
            w_recency=cfg.w1,
            w_frequency=cfg.w2,
            w_importance=cfg.w3,
            w_user_affinity=cfg.w4,
            w_task_relevance=cfg.w5,
            w_provenance_confidence=cfg.w6,
        )

    def score_calibration(self) -> tuple[float, float]:
        """Return the embedding provider's calibrated (cos_min, cos_max) or 0..1."""
        provider = getattr(self._context, "embedding_provider", None)
        calibration = getattr(provider, "cosine_calibration", None)
        if calibration is None:
            return (0.0, 1.0)
        return (float(calibration[0]), float(calibration[1]))

    def score_episode(self, tenant_id: str, episode: Any) -> Any:
        """Compute one episode's MemoryScore from live store state."""
        cos_min, cos_max = self.score_calibration()
        provenance = self._context.shape_a_provenance_conflict
        record = provenance.find_latest_by_item_id(tenant_id, episode.episode_id)
        confidence = float(record.confidence) if record is not None else 0.5
        lookup = getattr(self._context.shape_a_episodic, "access_count", None)
        accesses = (
            max(1, int(lookup(tenant_id, episode.episode_id))) if lookup is not None else 1
        )
        inputs = ScoreInputs(
            dt_seconds=(self._context.clock.now() - episode.occurred_at).total_seconds(),
            half_life_seconds=self._half_life,
            access_count=accesses,
            f_cap=self.f_cap_for(tenant_id),
            importance_tag=None,
            provenance_confidence=confidence,
            user_cosine=None,
            task_cosine=None,
            cos_min=cos_min,
            cos_max=cos_max,
        )
        score = MemoryScoreEngine().score(inputs, self._weights_for(tenant_id))
        overrides = {
            name: max(0.0, min(1.0, float(episode.score_terms[name])))
            for name in ("task_relevance", "user_affinity")
            if getattr(episode, "score_terms", None) and name in episode.score_terms
        }
        if overrides:
            from dashanan.domain.memory_score import MemoryScore

            return MemoryScore.compute(replace(score.terms, **overrides), score.weights)
        return score

    def schedule_episode(self, episode: Any) -> RotationScheduleOutcome:
        """Schedule one episode's deadline from its write instant on the wheel."""
        tenant_id = episode.tenant_id
        policy = self.policy_for(tenant_id)
        score = self.score_episode(tenant_id, episode)
        terms = score.terms
        weights = score.weights
        c_weighted = weighted_non_recency_sum(
            w_frequency=weights.w_frequency,
            frequency=terms.frequency,
            w_importance=weights.w_importance,
            importance=terms.importance,
            w_user_affinity=weights.w_user_affinity,
            user_affinity=terms.user_affinity,
            w_task_relevance=weights.w_task_relevance,
            task_relevance=terms.task_relevance,
            w_provenance_confidence=weights.w_provenance_confidence,
            provenance_confidence=terms.provenance_confidence,
        )
        self._scheduling_clock.override = episode.occurred_at
        try:
            outcome = self._engine.schedule_or_pin(
                ZoneId.EPISODIC,
                episode.episode_id,
                policy,
                weights.w_recency,
                c_weighted,
                max(1.0, policy.max_age_seconds),
                0.0,
            )
        finally:
            self._scheduling_clock.override = None
        return outcome

    def run_sweep(self, tenant_id: str) -> RotationSweepResult:
        """Run one engine sweep for the tenant against its current policy."""
        return self._engine.run_sweep(tenant_id, ZoneId.EPISODIC, self.policy_for(tenant_id))
