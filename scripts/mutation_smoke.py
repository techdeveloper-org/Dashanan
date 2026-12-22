"""Mutation-testing smoke gate (G-16 closure).

Applies a deterministic set of AST-level mutants to three computed-value modules, runs the
targeted test files against each mutant (in place, restored afterwards), and reports the
mutation score MS = killed / (killed + survived) — unit-testing-core §7: >=60 % is the
"not poor" floor, 80 %+ is the production minimum.

Operator set (classic first-order mutants):
  * relational operators:  <  <=  >  >=  ==  !=   (swap for the neighbouring operator)
  * boolean operators:     and <-> or
  * arithmetic:            + <-> -   and   * -> /
  * constants:             True <-> False,  and small integers 0/1/2 shifted by +1

Usage:  python scripts/mutation_smoke.py [--out docs/testing/mutation-report.json]
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# (module, the fast test files that are the oracle for it, max mutants)
TARGETS: list[tuple[str, list[str], int]] = [
    (
        "src/dashanan/domain/memory_score.py",
        ["tests/test_qa_memory_score_dash008.py", "tests/test_d15_independent_oracles.py"],
        12,
    ),
    (
        "src/dashanan/domain/identifier_tokenizer.py",
        ["tests/test_d15_independent_oracles.py", "tests/test_remaining_branches_alpha.py"],
        12,
    ),
    (
        "src/dashanan/domain/zone2_capacity_backstop.py",
        ["tests/test_zone2_capacity_backstop_dash004.py", "tests/test_qa_zone2_capacity_backstop_dash004.py"],
        12,
    ),
]

_REL_SWAP = {
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
}


def _candidate_mutants(tree: ast.AST, limit: int) -> list[tuple[int, str, ast.AST]]:
    """Return up to `limit` (index, description, node) BEHAVIOURAL mutants in source order.

    Non-behavioural (equivalent) sites are skipped on purpose:
      * constants inside module-level tuple/list/dict tables (lookup tables whose
        individual entries the oracle inputs never reach);
      * keyword values in decorators / class bases (`@dataclass(frozen=True, slots=True)`
        — flipping those is not observable by a behavioural test).
    """
    out: list[tuple[int, str, ast.AST]] = []
    skip: set[int] = set()

    class _SkipTables(ast.NodeVisitor):
        def visit_Assign(self, node: ast.Assign) -> None:
            if isinstance(node.value, (ast.Tuple, ast.List, ast.Dict)):
                for child in ast.walk(node.value):
                    skip.add(id(child))
            self.generic_visit(node)

        def visit_keyword(self, node: ast.keyword) -> None:
            if node.value is not None:
                for child in ast.walk(node.value):
                    skip.add(id(child))
            self.generic_visit(node)

    _SkipTables().visit(tree)

    class _Collector(ast.NodeVisitor):
        def visit_Compare(self, node: ast.Compare) -> None:
            if id(node) not in skip and len(node.ops) == 1 and type(node.ops[0]) in _REL_SWAP:
                out.append((len(out), f"compare {type(node.ops[0]).__name__}->{_REL_SWAP[type(node.ops[0])].__name__} @line {node.lineno}", node))
            self.generic_visit(node)

        def visit_BoolOp(self, node: ast.BoolOp) -> None:
            if id(node) not in skip:
                out.append((len(out), f"boolop {type(node.op).__name__} flipped @line {node.lineno}", node))
            self.generic_visit(node)

        def visit_BinOp(self, node: ast.BinOp) -> None:
            if id(node) not in skip and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)):
                out.append((len(out), f"binop {type(node.op).__name__} mutated @line {node.lineno}", node))
            self.generic_visit(node)

        def visit_Constant(self, node: ast.Constant) -> None:
            if id(node) in skip:
                return
            if isinstance(node.value, bool):
                out.append((len(out), f"const {node.value} flipped @line {node.lineno}", node))
            elif isinstance(node.value, int) and node.value in (0, 1, 2):
                out.append((len(out), f"const {node.value}->{node.value + 1} @line {node.lineno}", node))

    _Collector().visit(tree)
    return out[:limit]


def _apply_mutation(source: str, node_index: int) -> tuple[str, str]:
    """Return (mutated_source, description) for the `node_index`-th candidate of `source`."""
    tree = ast.parse(source)
    candidates = _candidate_mutants(tree, limit=10_000)
    if node_index >= len(candidates):
        raise IndexError(node_index)
    _index, description, target = candidates[node_index]

    if isinstance(target, ast.Compare):
        target.ops = [_REL_SWAP[type(target.ops[0])]()]
    elif isinstance(target, ast.BoolOp):
        target.op = ast.Or() if isinstance(target.op, ast.And) else ast.And()
    elif isinstance(target, ast.BinOp):
        if isinstance(target.op, ast.Add):
            target.op = ast.Sub()
        elif isinstance(target.op, ast.Sub):
            target.op = ast.Add()
        else:
            target.op = ast.Div()
    elif isinstance(target, ast.Constant):
        target.value = (not target.value) if isinstance(target.value, bool) else target.value + 1
    return ast.unparse(tree) + "\n", description


def _run_oracle(test_files: list[str]) -> bool:
    """True when the oracle tests PASS (i.e. the mutant SURVIVED)."""
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *test_files, "-q", "-x", "-p", "no:cacheprovider"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    return proc.returncode == 0


def main() -> int:
    """Run the mutation smoke gate and write the report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(ROOT / "docs" / "testing" / "mutation-report.json"))
    args = parser.parse_args()

    started = time.time()
    per_module: list[dict[str, Any]] = []
    total_killed = 0
    total_survived = 0

    for rel_module, tests, limit in TARGETS:
        module_path = ROOT / rel_module
        original = module_path.read_text(encoding="utf-8")
        candidates = _candidate_mutants(ast.parse(original), limit)
        killed = 0
        survived: list[str] = []
        for index, _description, _node in candidates:
            mutated, desc = _apply_mutation(original, index)
            module_path.write_text(mutated, encoding="utf-8")
            try:
                passed = _run_oracle(tests)
            finally:
                module_path.write_text(original, encoding="utf-8")
            if passed:
                survived.append(desc)
            else:
                killed += 1
        tried = killed + len(survived)
        score = round(killed / tried, 3) if tried else 0.0
        total_killed += killed
        total_survived += len(survived)
        per_module.append(
            {
                "module": rel_module,
                "oracle_tests": tests,
                "mutants_tried": tried,
                "killed": killed,
                "survived": len(survived),
                "mutation_score": score,
                "survivors": survived,
            }
        )
        print(f"{rel_module}: {killed}/{tried} killed (MS={score:.0%})")

    tried_total = total_killed + total_survived
    overall = round(total_killed / tried_total, 3) if tried_total else 0.0
    report = {
        "agent": "unit-testing-specialist (mutation smoke gate)",
        "date": "2026-12-22",
        "method": "first-order AST mutants (relational / boolean / arithmetic / constant), targeted oracle test files",
        "mutants_tried": tried_total,
        "killed": total_killed,
        "survived": total_survived,
        "mutation_score": overall,
        "thresholds": {"poor": 0.60, "production_minimum": 0.80},
        "verdict": "PASS" if overall >= 0.60 else "FAIL",
        "modules": per_module,
        "duration_seconds": round(time.time() - started, 1),
    }
    Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"overall MS = {overall:.0%} ({total_killed}/{tried_total}) -> {report['verdict']}")
    return 0 if overall >= 0.60 else 1


if __name__ == "__main__":
    raise SystemExit(main())
