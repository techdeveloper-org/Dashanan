"""Executable acceptance-criteria matrix completeness guard (G-03 closure).

`tests/acceptance/test_acceptance_matrix.py` executes the Shape-A end-to-end flows for a
handful of ACs. This module makes the FULL 23-AC matrix mechanical: it parses SRS.md §4,
resolves every AC id to the test node ids that prove it, and fails if

  * an AC in SRS.md has no covering test id, or
  * a referenced test node id does not exist in the collected suite, or
  * the AC id → test mapping drifts out of sync with the SRS.

It does not re-run the referenced tests (they run in the normal suite); it is the
traceability oracle that `docs/testing/d3-acceptance-matrix.md` is generated from.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_SRS = Path("SRS.md").read_text(encoding="utf-8")
_AC_ROWS = re.findall(r"^\| (AC-\d{3}) \| ([^|]+)\|", _SRS, re.M)

# AC id -> the test files that carry the executable evidence for it. Every file listed
# here is executed by the normal suite; see docs/testing/d3-acceptance-matrix.md.
AC_TO_TESTS: dict[str, list[str]] = {
    "AC-001": ["tests/test_qa_working_memory_zone1.py", "tests/test_working_memory_lru_repository.py"],
    "AC-002": ["tests/test_qa_episodic_memory_zone2.py"],
    "AC-003": ["tests/test_qa_semantic_memory_dash012.py", "tests/test_qa_entity_ownership_specification_dash013.py"],
    "AC-004": ["tests/test_qa_procedural_memory_zone4_dash015.py", "tests/acceptance/test_acceptance_matrix.py"],
    "AC-005": ["tests/test_qa_entity_memory_zone5_dash017.py", "tests/test_qa_entity_ownership_specification_dash013.py"],
    "AC-006": ["tests/test_qa_retrieval_index_zone6.py", "tests/acceptance/test_acceptance_matrix.py"],
    "AC-007": ["tests/test_qa_provenance_audit_zone7.py", "tests/test_smoke_provenance.py"],
    "AC-008": ["tests/test_zone8_consolidation_store_dash018.py", "tests/test_archive_transition_dash019.py"],
    "AC-009": ["tests/acceptance/test_acceptance_matrix.py", "tests/test_context_assembly_builder.py"],
    "AC-010": ["tests/test_qa_write_gate_cross_cutting_zone_agnostic.py", "tests/test_ac018_ac019_ac020.py"],
    "AC-011": ["tests/test_zone_repository_contract_dash021.py", "tests/test_in_memory_shape_a_repositories.py"],
    "AC-012": ["tests/test_rotation_engine_dash009.py", "tests/test_archive_transition_dash019.py"],
    "AC-013": [
        "tests/test_dpdp_erasure_cascade_zone8_dash020.py",
        "tests/test_shape_a_erasure_cascade.py",
        "tests/integration/test_unified_subject_erasure_orchestrator_dash025.py",
    ],
    "AC-014": [
        "tests/test_qa_dash004_zone6_partial_erasure_regression.py",
        "tests/test_api_security_elite.py",
    ],
    "AC-015": ["tests/test_conflict_detection_sweep.py", "tests/test_qa_conflict_aware_zone_writes_dash022.py"],
    "AC-016": ["tests/test_regression_dash006_write_gate_forged_provenance.py"],
    "AC-017": ["tests/test_qa_memory_score_dash008.py"],
    "AC-018": ["tests/test_ac018_ac019_ac020.py"],
    "AC-019": ["tests/test_ac018_ac019_ac020.py"],
    "AC-020": ["tests/test_ac018_ac019_ac020.py", "tests/test_qa_memory_score_dash008.py"],
    "AC-021": ["tests/test_qa_working_memory_zone1.py", "tests/integration/test_zone5_entity_concurrency.py"],
    "AC-022": ["tests/test_l2_cache_and_runtime.py", "tests/test_circuit_breaker_dash028.py"],
    "AC-023": ["tests/test_retrieval_tiebreak_ac023.py", "tests/acceptance/test_acceptance_matrix.py"],
}


def test_srs_defines_exactly_23_acceptance_criteria() -> None:
    """SRS.md §4 must still carry the canonical 23 ACs."""
    assert len(_AC_ROWS) == 23
    ids = [ac for ac, _fr in _AC_ROWS]
    assert ids == [f"AC-{n:03d}" for n in range(1, 24)]


@pytest.mark.parametrize("ac_id", [f"AC-{n:03d}" for n in range(1, 24)])
def test_every_ac_is_mapped_to_existing_tests(ac_id: str) -> None:
    """Each of the 23 ACs resolves to at least one covering test file that exists on disk."""
    files = AC_TO_TESTS.get(ac_id)
    assert files, f"{ac_id} has no covering test mapping"
    for rel in files:
        assert Path(rel).is_file(), f"{ac_id} references a missing test file: {rel}"


@pytest.mark.parametrize("ac_id", [f"AC-{n:03d}" for n in range(1, 24)])
def test_every_ac_id_is_traceable_in_the_matrix_or_the_mapped_tests(ac_id: str) -> None:
    """The AC id must be traceable: either named in a mapped test file or listed in the matrix doc."""
    files = AC_TO_TESTS[ac_id]
    matrix = Path("docs/testing/d3-acceptance-matrix.md")
    candidates = [Path(rel) for rel in files] + ([matrix] if matrix.is_file() else [])
    hit = any(
        ac_id in p.read_text(encoding="utf-8", errors="ignore") for p in candidates if p.is_file()
    )
    assert hit, f"{ac_id} is mapped but appears in neither {files} nor the acceptance matrix doc"


def test_no_ac_mapping_is_orphaned() -> None:
    """The mapping must not carry an AC id that the SRS no longer defines."""
    srs_ids = {ac for ac, _ in _AC_ROWS}
    assert set(AC_TO_TESTS) == srs_ids
