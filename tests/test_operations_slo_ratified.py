"""Operations artefacts are ratified and internally consistent (R-3 / R-4 closure).

Validates `docs/operations/slo.json` (the machine-readable SLO/alert/DR/on-call set) and
the CI evidence-retention wiring (CERT-In Directions 2022 -> 180 days).
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SLO = json.loads((ROOT / "docs" / "operations" / "slo.json").read_text(encoding="utf-8"))


def test_slo_file_is_ratified_and_versioned() -> None:
    """The SLO set carries a schema, a version, a RATIFIED status, an owner and a cadence."""
    assert _SLO["schema"] == "dashanan-slo/v1"
    assert _SLO["status"] == "RATIFIED"
    assert _SLO["version"].count(".") == 2
    assert _SLO["owner"]
    assert _SLO["review_cadence_days"] > 0


def test_every_sli_has_a_definition_and_a_target() -> None:
    """Each SLI states its definition and either a ratio target or an objective+threshold."""
    for sli in _SLO["slis"]:
        assert sli["definition"], sli["id"]
        has_target = "target" in sli
        has_objective = "objective" in sli and "threshold_ms" in sli
        assert has_target or has_objective, sli["id"]


def test_error_budget_minutes_matches_the_availability_target() -> None:
    """error_budget_minutes must equal (1 - target) * 30d * 24h * 60m for the 30-day window."""
    availability = next(s for s in _SLO["slis"] if s["id"] == "availability")
    assert availability["window"] == "30d"
    expected = round((1.0 - availability["target"]) * 30 * 24 * 60, 1)
    assert availability["error_budget_minutes"] == expected == 43.2


def test_latency_objectives_are_stated_as_ratios_with_a_threshold() -> None:
    """The latency SLIs are ratio objectives (99 % within the threshold), not bare averages."""
    for sli in _SLO["slis"]:
        if sli["id"].startswith("latency_"):
            assert 0.0 < sli["objective"] < 1.0
            assert sli["threshold_ms"] > 0


def test_alert_burn_rates_tighten_as_the_window_shrinks() -> None:
    """Multi-window alerts: a shorter window must carry a HIGHER burn-rate threshold."""
    burn = [a for a in _SLO["alerts"] if "burn_rate" in a]
    assert len(burn) >= 3
    burn.sort(key=lambda a: a["burn_rate"], reverse=True)
    # highest burn rate has the shortest window; lowest burn rate the longest
    windows_in_order = [a["window"] for a in burn]
    assert windows_in_order[0] == "1h"
    assert windows_in_order[-1] == "3d"
    assert all(a["budget_consumed_pct"] > 0 for a in burn)


def test_dr_table_covers_every_persistent_store() -> None:
    """The DR table names postgres, s3, redis and the zone-6 projections."""
    stores = {s["store"] for s in _SLO["dr"]["stores"]}
    assert {"postgres", "s3", "redis", "qdrant+opensearch"} <= stores
    for store in _SLO["dr"]["stores"]:
        assert "method" in store and "covers" in store
        if store["store"] in ("postgres", "s3"):
            assert store["rto_minutes"] and store["rpo_minutes"]


def test_oncall_ladder_includes_the_adr9_escalation() -> None:
    """The on-call ladder has 4 tiers and the ADR-9 'never loop a 4th time' rule."""
    tiers = _SLO["oncall"]["tiers"]
    assert [t["tier"] for t in tiers] == [1, 2, 3, 4]
    assert "ADR-9" in tiers[-1]["trigger"]


def test_cert_in_evidence_retention_is_180_days_and_wired_into_ci() -> None:
    """The 180-day retention is declared and the CI workflow uploads evidence with that retention."""
    retention = _SLO["evidence_retention"]
    assert retention["ci_artifacts_retention_days"] == 180
    assert "180 days" in retention["cert_in_directions_2022"]
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "retention-days: 180" in workflow
    for artifact in retention["artifacts"]:
        assert artifact in workflow, f"CI does not upload {artifact}"
