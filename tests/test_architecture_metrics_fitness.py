"""Architecture fitness function (G-15 closure): no package cycles, no layering breach.

Runs the same metrics the `scripts/arch_metrics.py` report uses, so a future import that
re-introduces a cycle (or a `domain` -> `infrastructure` edge) fails CI here.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "arch_metrics.py"


def _load_metrics_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("dashanan_arch_metrics", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["dashanan_arch_metrics"] = module
    spec.loader.exec_module(module)
    return module


_METRICS = _load_metrics_module().compute_metrics()


def test_package_graph_has_no_cycles() -> None:
    """No strongly-connected component with more than one package (application <-> infrastructure etc.)."""
    assert _METRICS["cycles"] == [], f"package cycles: {_METRICS['cycles']}"


def test_domain_never_imports_infrastructure() -> None:
    """HLD 3.0 invariant 1: `dashanan.domain` must not import `dashanan.infrastructure` at runtime."""
    assert _METRICS["layering_violations"] == []


def test_every_package_reports_a_distance_from_the_main_sequence() -> None:
    """I, A and D are computed for all five packages, with D inside [0, 1]."""
    packages = _METRICS["packages"]
    assert set(packages) == {"api", "application", "domain", "infrastructure", "mcp"}
    for name, row in packages.items():
        assert 0.0 <= row["instability_I"] <= 1.0, name
        assert 0.0 <= row["abstractness_A"] <= 1.0, name
        assert 0.0 <= row["distance_D"] <= 1.0, name


def test_adr_drift_is_limited_to_the_two_deferred_transports() -> None:
    """Every ADR is enforced by a real mechanism except the two deferred transport ADRs."""
    adr = _METRICS["adr"]
    assert adr["total"] == 21
    assert sorted(adr["review_only"]) == ["ADR-004", "ADR-019"]
    assert adr["drift_fraction"] <= 0.10


def test_clone_density_stays_within_the_triage_budget() -> None:
    """Token-normalised clone density stays below the 20 % triage ceiling (Goodhart caveat applies)."""
    assert _METRICS["duplication"]["clone_density"] < 0.20
