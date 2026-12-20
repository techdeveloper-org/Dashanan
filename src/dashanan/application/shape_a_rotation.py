"""Shape A adapters wiring RotationEngine's timer wheel to the episodic store.

`RotationEngine` owns the per-zone `RotationTimerWheel`, the deadline math
(`schedule_or_pin`) and the guarded sweep (`run_sweep`). These adapters give it
a real Zone 2 backing store:

- `ShapeAEpisodicCandidatePort` re-scores an episode at sweep time from the
  live store (never a cached score);
- `ShapeAEpisodicTransitionPort` persists ACTIVE -> COMPRESSED in the store and
  returns generation/token metadata for the `memory.compressed` event.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dashanan.application.rotation_engine import (
    RotationCandidateSnapshot,
    RotationCompressionResult,
    RotationEnginePortError,
)
from dashanan.domain.rotation_state import RotationState
from dashanan.domain.zone import ZoneId


def _rotation_state_for(episode_state_value: str) -> RotationState:
    """Map the episodic state wire value onto the shared RotationState."""
    try:
        return RotationState(episode_state_value)
    except ValueError as exc:  # pragma: no cover - locked shared value set
        raise RotationEnginePortError(f"unknown episodic state {episode_state_value!r}") from exc


class ShapeAEpisodicCandidatePort:
    """RotationCandidatePort backed by an episodic repository."""

    def __init__(
        self,
        episodic: Any,
        score_episode: Callable[[Any], float],
    ) -> None:
        """Bind the candidate port to its store and scoring function."""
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
            memory_score=float(self._score_episode(episode)),
        )


class ShapeAEpisodicTransitionPort:
    """RotationTransitionPort persisting ACTIVE -> COMPRESSED in Zone 2."""

    def __init__(self, episodic: Any) -> None:
        """Bind the transition port to its episodic repository."""
        self._episodic = episodic

    def compress(
        self, tenant_id: str, zone_id: ZoneId, item_id: str
    ) -> RotationCompressionResult:
        """Mark the episode COMPRESSED and return generation/token metadata.

        Shape A performs no LLM summarization yet, so compressed_tokens equals
        original_tokens; the generation counter still advances per compression.
        """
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
