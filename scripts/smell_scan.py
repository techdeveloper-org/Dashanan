"""Phase D.0 smell pass (static-analysis-engineer task 3-4): AND-condition smells over src/.

Rules (static-code-analysis-engine-core M2/M4/M6):
  * LongMethod  <=>  LOC > tau_LOC  AND  CC > tau_CC
  * GodClass    <=>  class LOC > tau_cls_LOC  AND  method count > tau_cls_methods
Every threshold is derived as the p90 of the ACTUAL population (N = measured functions /
classes) — never a hard-coded magic number (anti-pattern "CC > 10"). Severity follows the
M6 cost model: a smell whose late-detection cost is high (a long method inside the
application/domain core, where it silently carries the score/rotation rules) is ADVISORY;
one in leaf/utility code is INFO. A single-metric hit is never reported.

Usage:  python scripts/smell_scan.py [--out docs/testing/d0-smell-report.json]
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "dashanan"


def _cc(node: ast.AST) -> int:
    """Approximate cyclomatic complexity: 1 + branch points inside one function."""
    branches = 0
    for child in ast.walk(node):
        if isinstance(child, (ast.If, ast.For, ast.While, ast.Try, ast.ExceptHandler, ast.IfExp, ast.BoolOp)):
            branches += 1
        elif isinstance(child, ast.comprehension):
            branches += len(child.ifs)
    return branches + 1


def _quantile(values: list[int], q: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, round(q * (len(ordered) - 1)))
    return ordered[idx]


def scan() -> dict[str, Any]:
    """Scan every function and class, deriving the thresholds from the population."""
    functions: list[dict[str, Any]] = []
    classes: list[dict[str, Any]] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = str(path.relative_to(ROOT)).replace("\\", "/")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                loc = (node.end_lineno or node.lineno) - node.lineno + 1
                functions.append(
                    {"file": rel, "name": node.name, "line": node.lineno, "loc": loc, "cc": _cc(node)}
                )
            elif isinstance(node, ast.ClassDef):
                methods = [n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
                loc = (node.end_lineno or node.lineno) - node.lineno + 1
                classes.append(
                    {"file": rel, "name": node.name, "line": node.lineno, "loc": loc, "methods": len(methods)}
                )

    tau_loc = _quantile([f["loc"] for f in functions], 0.90)
    tau_cc = _quantile([f["cc"] for f in functions], 0.90)
    tau_cls_loc = _quantile([c["loc"] for c in classes], 0.90)
    tau_cls_methods = _quantile([c["methods"] for c in classes], 0.90)

    findings: list[dict[str, Any]] = []
    for f in functions:
        if f["loc"] > tau_loc and f["cc"] > tau_cc:
            core = f["file"].startswith(("src/dashanan/application/", "src/dashanan/domain/"))
            findings.append(
                {
                    "rule": "LongMethod",
                    "file": f["file"],
                    "line": f["line"],
                    "symbol": f["name"],
                    "metrics": {"loc": f["loc"], "cc": f["cc"]},
                    "thresholds": {"tau_loc_p90": tau_loc, "tau_cc_p90": tau_cc},
                    "severity": "ADVISORY" if core else "INFO",
                    "economic_reason": (
                        "application/domain core: a defect here is detected late (high c_late)"
                        if core
                        else "leaf/utility code: cheap to fix late (low c_late)"
                    ),
                }
            )
    for c in classes:
        if c["loc"] > tau_cls_loc and c["methods"] > tau_cls_methods:
            findings.append(
                {
                    "rule": "GodClass",
                    "file": c["file"],
                    "line": c["line"],
                    "symbol": c["name"],
                    "metrics": {"class_loc": c["loc"], "methods": c["methods"]},
                    "thresholds": {"tau_cls_loc_p90": tau_cls_loc, "methods_p90": tau_cls_methods},
                    "severity": "ADVISORY",
                    "economic_reason": "large multi-responsibility class: late-detection cost is high",
                }
            )

    findings.sort(key=lambda f: (-f["metrics"].get("loc", f["metrics"].get("class_loc", 0)), f["file"]))
    return {
        "agent": "static-analysis-engineer",
        "phase": "D.0",
        "date": "2026-12-22",
        "method": "AND-condition smells, thresholds derived as p90 of the measured population (never a hard-coded magic number)",
        "population": {
            "functions": len(functions),
            "classes": len(classes),
            "thresholds": {
                "tau_loc_p90": tau_loc,
                "tau_cc_p90": tau_cc,
                "tau_cls_loc_p90": tau_cls_loc,
                "tau_cls_methods_p90": tau_cls_methods,
            },
        },
        "findings": findings,
        "counts": {
            "LongMethod": sum(1 for f in findings if f["rule"] == "LongMethod"),
            "GodClass": sum(1 for f in findings if f["rule"] == "GodClass"),
            "ADVISORY": sum(1 for f in findings if f["severity"] == "ADVISORY"),
            "INFO": sum(1 for f in findings if f["severity"] == "INFO"),
        },
        "skipped": [
            "clone / duplication detection — owned by code-duplication-analyst (d0-duplication-report.json)",
            "architecture / layering / ADR drift — owned by architecture-conformance-auditor",
            "SAST (injection, secrets) — owned by F.2 (bandit + secret_scan)",
            "LCOM3 cohesion metric — not implemented in this scanner (needs call-graph field access)",
        ],
        "note": "complexity numbers are a triage signal only (Goodhart caveat), never a numeric hard-fail gate",
    }


def main() -> int:
    """Run the smell pass and write the report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(ROOT / "docs" / "testing" / "d0-smell-report.json"))
    args = parser.parse_args()
    report = scan()
    Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("population:", report["population"]["functions"], "functions /", report["population"]["classes"], "classes")
    print("thresholds:", report["population"]["thresholds"])
    print("findings:", report["counts"])
    for f in report["findings"][:8]:
        print("  ", f["severity"], f["rule"], f["file"], f["line"], f["metrics"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
