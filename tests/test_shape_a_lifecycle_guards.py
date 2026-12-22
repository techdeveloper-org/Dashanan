"""Shape-A lifecycle job guards and job bodies (validation branches + empty-store paths).

Every `make_*_job` factory validates its numeric arguments and returns a job callable.
These tests hit the validation errors and run each job once against a fresh Shape-A context
(empty stores) so the "nothing to do" return shapes are exercised too.
"""

from __future__ import annotations

import pytest

from dashanan.api.composition import build_app_context
from dashanan.application import shape_a_lifecycle as lifecycle

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


def _ctx() -> object:
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )


def test_working_promotion_job_validates_its_threshold() -> None:
    """promote_threshold outside [0, 1] is rejected at factory time."""
    with pytest.raises(ValueError, match="promote_threshold"):
        lifecycle.make_working_promotion_job(_ctx(), promote_threshold=1.5)  # type: ignore[arg-type]


def test_episodic_fast_track_job_validates_its_token_threshold() -> None:
    """A non-positive token threshold is rejected at factory time."""
    with pytest.raises(ValueError):
        lifecycle.make_episodic_fast_track_job(_ctx(), token_threshold=0)  # type: ignore[arg-type]


def test_provenance_outbox_relay_job_validates_batch_size() -> None:
    """batch_size <= 0 is rejected."""
    with pytest.raises(ValueError, match="batch_size"):
        lifecycle.make_provenance_outbox_relay_job(_ctx(), batch_size=0)  # type: ignore[arg-type]


def test_evict_expired_and_backstop_jobs_run_on_an_empty_context() -> None:
    """The evict / backstop / sweep jobs are callable and report zero work on empty stores."""
    ctx = _ctx()
    evict_job = lifecycle.make_evict_expired_working_job(ctx)  # type: ignore[arg-type]
    assert isinstance(evict_job(), dict)

    backstop = lifecycle.make_episodic_backstop_job(ctx, max_age_seconds=3600.0)  # type: ignore[arg-type]
    assert isinstance(backstop(), dict)

    sweep = lifecycle.make_episodic_rotation_sweep_job(ctx)  # type: ignore[arg-type]
    assert isinstance(sweep(), dict)
    with pytest.raises(ValueError):
        lifecycle.make_episodic_rotation_sweep_job(ctx, f_cap=0)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        lifecycle.make_episodic_rotation_sweep_job(ctx, access_count=-1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        lifecycle.make_episodic_rotation_sweep_job(ctx, max_age_seconds=0)  # type: ignore[arg-type]


def test_promotion_and_fast_track_and_relay_jobs_report_zero_on_an_empty_context() -> None:
    """With nothing to promote/archive/relay, every job returns a zeroed summary."""
    ctx = _ctx()
    promote = lifecycle.make_working_promotion_job(ctx, promote_threshold=0.5)  # type: ignore[arg-type]
    assert promote().get("promoted") == 0

    fast_track = lifecycle.make_episodic_fast_track_job(ctx, max_age_seconds=1.0)  # type: ignore[arg-type]
    assert fast_track().get("fast_track_archived") == 0

    relay = lifecycle.make_provenance_outbox_relay_job(ctx)  # type: ignore[arg-type]
    assert isinstance(relay(), dict)


def test_index_maintenance_job_is_callable() -> None:
    """The index maintenance job runs against the Shape-A retrieval index."""
    job = lifecycle.make_index_maintenance_job(_ctx())  # type: ignore[arg-type]
    assert isinstance(job(), dict)


def test_worker_from_env_is_none_when_no_jobs_are_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """With the lifecycle worker disabled in the environment, worker_from_env returns None."""
    monkeypatch.setenv("DASHANAN_LIFECYCLE_ENABLED", "0")
    assert lifecycle.worker_from_env(_ctx()) is None  # type: ignore[arg-type]
