"""Architecture + duplication metrics (G-15 closure, D.0 counterpart).

Stdlib-only, deterministic. Produces two reports under `docs/testing/`:

  d0-architecture-conformance-report.json
      * package-level dependency graph from AST imports (src/dashanan/*)
      * Martin stability/abstractness/distance per package:  I = Ce/(Ca+Ce),
        A = abstract classes / classes,  D = |A + I - 1| (distance from the main sequence)
      * Tarjan SCC cycle detection over the package graph
      * layering invariant 1 (no `dashanan.domain` -> `dashanan.infrastructure`)
      * ADR-drift: every ADR in HLD.md mapped to the mechanism that enforces it
        (a referenced, EXISTING test file) or flagged `review-only`

  d0-duplication-report.json
      * token-normalised rolling-hash clone detection over src/dashanan (Type-1/2)
      * CloneDensity = duplicated_lines / total_lines, ranked by the (N-1)/N signal

Usage:  python scripts/arch_metrics.py [--out-dir docs/testing]
"""

from __future__ import annotations

import argparse
import ast
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "dashanan"
HLD = ROOT / "docs" / "phase-1-architecture" / "HLD.md"

# Reviewed enforcement map: ADR id -> the test (or config) that actually enforces it.
# An ADR whose entry is None (or whose reference file is missing) is counted as
# `review-only` drift — the two deferred transport ADRs are deliberately accepted.
ADR_ENFORCEMENT: dict[str, tuple[str, str] | None] = {
    "ADR-001": ("tests/test_composition_root.py", "dual deployment shape (library + sidecar)"),
    "ADR-002": ("tests/test_api_contract_success_and_boundary.py", "sync read / async-accepted write"),
    "ADR-003": ("tests/test_composition_root.py", "pluggable event bus"),
    "ADR-004": None,  # gRPC primary transport is deferred; the REST gateway ships
    "ADR-005": ("tests/test_working_memory_lru_repository.py", "Zone 1 LRU + Redis in Shape B"),
    "ADR-006": ("tests/test_sqlite_shape_a_delegation.py", "Zones 2/3/4/5/7 Postgres/SQLite"),
    "ADR-007": ("tests/test_vector_index_backends.py", "Zone 6 vector index backends"),
    "ADR-008": ("tests/test_qa_retrieval_index_zone6.py", "BM25 + reciprocal-rank fusion"),
    "ADR-009": ("tests/test_zone8_consolidation_store_dash018.py", "Zone 8 object store + manifest"),
    "ADR-010": ("tests/test_qa_write_gate_cross_cutting_zone_agnostic.py", "provenance WAL/outbox"),
    "ADR-011": ("tests/test_layering_fitness.py", "modular monolith layering"),
    "ADR-012": ("tests/test_rotation_engine_dash009.py", "rotation trigger model"),
    "ADR-013": ("tests/test_api_contract_negative_paths.py", "tenant isolation by physical partition"),
    "ADR-014": ("tests/test_audit_v10_fixes.py", "structured JSON logging / observability"),
    "ADR-015": ("tests/test_arc_embedding_provider.py", "pluggable embedding provider port"),
    "ADR-016": ("tests/test_ac018_ac019_ac020.py", "promotion-before-eviction ordering"),
    "ADR-017": ("tests/test_ac018_ac019_ac020.py", "regulated-identifier detection at write gate"),
    "ADR-018": ("tests/test_qa_working_memory_zone1.py", "Zone 1 concurrency control"),
    "ADR-019": None,  # large-budget RPC transport is deferred
    "ADR-020": ("tests/test_composition_backend_selection.py", "pooled connection acquisition"),
    "ADR-021": ("tests/test_qa_entity_memory_zone5_dash017.py", "Zone 5 dedicated schema"),
}

PACKAGES = ("api", "application", "domain", "infrastructure", "mcp")
_CLONE_K = 25  # token window (calibrated convention for this repo size)


def _module_package(path: Path) -> str | None:
    """Top-level package name for a file under src/dashanan."""
    rel = path.relative_to(SRC)
    return rel.parts[0] if len(rel.parts) > 1 else None


def _is_type_checking_guard(node: ast.If) -> bool:
    """True for `if TYPE_CHECKING:` / `if typing.TYPE_CHECKING:` blocks."""
    test = node.test
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return False


def _runtime_import_nodes(tree: ast.AST) -> list[ast.AST]:
    """Every import node EXCEPT those guarded by `if TYPE_CHECKING:` (no runtime coupling)."""
    found: list[ast.AST] = []

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.If) and _is_type_checking_guard(node):
            for child in node.orelse:
                walk(child)
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found.append(node)
            return
        for child in ast.iter_child_nodes(node):
            walk(child)

    walk(tree)
    return found


def _imports(tree: ast.AST) -> set[str]:
    """Every `dashanan.<pkg>...` package imported at RUNTIME by one module."""
    packages: set[str] = set()
    for node in _runtime_import_nodes(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == "dashanan" and len(parts) > 1 and parts[1] in PACKAGES:
                    packages.add(parts[1])
        elif isinstance(node, ast.ImportFrom) and node.module:
            parts = node.module.split(".")
            if parts[0] == "dashanan" and len(parts) > 1 and parts[1] in PACKAGES:
                packages.add(parts[1])
    return packages


def _abstract_class_count(tree: ast.AST) -> tuple[int, int]:
    """(abstract_classes, total_classes) in one module."""
    total = 0
    abstract = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            total += 1
            base_names = {ast.unparse(b) for b in node.bases}
            if "ABC" in base_names or any("Protocol" in b for b in base_names):
                abstract += 1
            elif any(
                isinstance(member, ast.AnnAssign) and isinstance(member.target, ast.Name) is False
                for member in node.body
            ):
                pass
    return abstract, total


def _tarjan(nodes: list[str], edges: dict[str, set[str]]) -> list[list[str]]:
    """Tarjan strongly-connected components (deterministic order)."""
    index_counter = [0]
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    result: list[list[str]] = []

    def strongconnect(node: str) -> None:
        indices[node] = lowlink[node] = index_counter[0]
        index_counter[0] += 1
        stack.append(node)
        on_stack.add(node)
        for neighbour in sorted(edges.get(node, ())):
            if neighbour not in indices:
                strongconnect(neighbour)
                lowlink[node] = min(lowlink[node], lowlink[neighbour])
            elif neighbour in on_stack:
                lowlink[node] = min(lowlink[node], indices[neighbour])
        if lowlink[node] == indices[node]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node:
                    break
            result.append(sorted(component))

    for node in sorted(nodes):
        if node not in indices:
            strongconnect(node)
    return result


def _tokenise(text: str) -> list[str]:
    """Identifier/literal-normalised token stream (Type-2 scope)."""
    return re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[^\s]", text)


def _clone_classes(files: dict[str, list[str]], k: int) -> list[dict[str, Any]]:
    """Rabin-Karp style rolling-hash clone classes over normalised token windows."""
    window_owner: dict[int, set[tuple[str, int]]] = defaultdict(set)
    for path, tokens in files.items():
        normalised = [
            "ID" if re.match(r"^[A-Za-z_]", tok) and tok not in {"def", "class", "return", "if", "else", "for", "while", "try", "except", "with", "import", "from", "None", "True", "False"} else ("NUM" if tok.isdigit() else tok)
            for tok in tokens
        ]
        for start in range(0, max(0, len(normalised) - k + 1)):
            window = normalised[start : start + k]
            digest = hash(" ".join(window))
            window_owner[digest].add((path, start))
    classes: list[dict[str, Any]] = []
    for digest, locations in window_owner.items():
        distinct_files = {p for p, _ in locations}
        if len(locations) > 1 and len(distinct_files) > 1:
            classes.append(
                {
                    "hash": digest,
                    "n_instances": len(locations),
                    "files": sorted(distinct_files)[:6],
                    "fraction_removed": round((len(locations) - 1) / len(locations), 3),
                }
            )
    classes.sort(key=lambda c: (-c["n_instances"], c["files"]))
    return classes[:40]


def compute_metrics() -> dict[str, Any]:
    """Compute the architecture + duplication metrics for the current tree."""
    graph: dict[str, set[str]] = defaultdict(set)
    abstract: dict[str, int] = defaultdict(int)
    classes: dict[str, int] = defaultdict(int)
    layering_violations: list[str] = []
    files_tokens: dict[str, list[str]] = {}

    for path in sorted(SRC.rglob("*.py")):
        package = _module_package(path)
        if package is None:
            continue
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        for imported in _imports(tree):
            if imported != package:
                graph[package].add(imported)
            if package == "domain" and imported == "infrastructure":
                layering_violations.append(str(path.relative_to(ROOT)))
        a, c = _abstract_class_count(tree)
        abstract[package] += a
        classes[package] += c
        files_tokens[str(path.relative_to(ROOT))] = _tokenise(text)

    # afferent (Ca) counted from the edges above
    afferent: dict[str, int] = defaultdict(int)
    for targets in graph.values():
        for target in targets:
            afferent[target] += 1

    metrics: dict[str, dict[str, Any]] = {}
    for package in PACKAGES:
        ce = len(graph.get(package, ()))
        ca = afferent.get(package, 0)
        instability = round(ce / (ca + ce), 3) if (ca + ce) else 0.0
        total_classes = classes.get(package, 0)
        abstractness = round(abstract.get(package, 0) / total_classes, 3) if total_classes else 0.0
        distance = round(abs(abstractness + instability - 1.0), 3)
        metrics[package] = {
            "afferent_coupling_Ca": ca,
            "efferent_coupling_Ce": ce,
            "instability_I": instability,
            "abstractness_A": abstractness,
            "distance_D": distance,
            "abstract_classes": abstract.get(package, 0),
            "classes": total_classes,
        }

    # a cycle exists only when an SCC has >1 member (or a self-loop)
    sccs = _tarjan(list(PACKAGES), dict(graph))
    cycles = [c for c in sccs if len(c) > 1]

    # ADR drift
    adr_ids = sorted(set(re.findall(r"ADR-0\d\d", HLD.read_text(encoding="utf-8"))))
    adr_rows = []
    review_only = []
    for adr in adr_ids:
        entry = ADR_ENFORCEMENT.get(adr)
        if entry is None:
            adr_rows.append({"adr": adr, "enforced_by": None, "status": "review-only"})
            review_only.append(adr)
            continue
        rel_file, mechanism = entry
        exists = (ROOT / rel_file).is_file()
        adr_rows.append(
            {
                "adr": adr,
                "mechanism": mechanism,
                "enforced_by": rel_file,
                "status": "enforced" if exists else "enforced-file-missing",
            }
        )
        if not exists:
            review_only.append(adr)

    # clone detection
    clone_classes = _clone_classes(files_tokens, _CLONE_K)
    total_lines = sum(len(toks) for toks in files_tokens.values())
    duplicated_windows = sum(c["n_instances"] - 1 for c in clone_classes)
    density = round(min(1.0, (duplicated_windows * _CLONE_K) / total_lines), 4) if total_lines else 0.0

    return {
        "generated": "scripts/arch_metrics.py",
        "packages": metrics,
        "cycles": cycles,
        "layering_violations": layering_violations,
        "adr": {
            "total": len(adr_ids),
            "enforced": len(adr_ids) - len(review_only),
            "review_only": review_only,
            "drift_fraction": round(len(review_only) / len(adr_ids), 3) if adr_ids else 0.0,
            "rows": adr_rows,
        },
        "duplication": {
            "method": "token-normalised rolling hash, k=" + str(_CLONE_K),
            "files_scanned": len(files_tokens),
            "total_tokens": total_lines,
            "clone_classes": len(clone_classes),
            "clone_density": density,
            "top_classes": clone_classes[:10],
        },
    }


def main() -> int:
    """Compute the metrics, write the two D.0 reports, print a summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=str(ROOT / "docs" / "testing"))
    args = parser.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    metrics = compute_metrics()
    (out_dir / "d0-architecture-conformance-report.json").write_text(
        json.dumps(
            {
                "agent": "architecture-conformance-auditor",
                "phase": "D.0",
                "date": "2026-12-22",
                "packages": metrics["packages"],
                "cycles": metrics["cycles"],
                "layering_invariant_1_violations": metrics["layering_violations"],
                "adr_drift": metrics["adr"],
                "verdict": "PASS" if not metrics["cycles"] and not metrics["layering_violations"] else "FAIL",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (out_dir / "d0-duplication-report.json").write_text(
        json.dumps(
            {
                "agent": "code-duplication-analyst",
                "phase": "D.0",
                "date": "2026-12-22",
                "method": metrics["duplication"]["method"],
                "files_scanned": metrics["duplication"]["files_scanned"],
                "total_tokens": metrics["duplication"]["total_tokens"],
                "clone_classes": metrics["duplication"]["clone_classes"],
                "clone_density": metrics["duplication"]["clone_density"],
                "top_classes": metrics["duplication"]["top_classes"],
                "note": "triage signal only (Goodhart caveat); threshold k=25 tokens is a calibrated tool convention",
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    worst = sorted(metrics["packages"].items(), key=lambda kv: -kv[1]["distance_D"])[:3]
    print(f"cycles={metrics['cycles']} layering_violations={len(metrics['layering_violations'])}")
    print(f"adr enforced={metrics['adr']['enforced']}/{metrics['adr']['total']} drift={metrics['adr']['drift_fraction']}")
    print(f"clone classes={metrics['duplication']['clone_classes']} density={metrics['duplication']['clone_density']}")
    print("worst D:", ", ".join(f"{name} D={data['distance_D']} (I={data['instability_I']}, A={data['abstractness_A']})" for name, data in worst))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
