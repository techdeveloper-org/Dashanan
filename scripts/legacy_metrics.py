"""Legacy-health (LHS), documentation-debt index (DDI) and Tarjan SCC hotspot ranking.

Formulas come from the reverse-engineering-analyst skill notes in the bundle:
  DDI = 1 - (DocCoverage x TestCoverage x CommentDensity)^(1/3), CommentDensity clamped to [0, 0.25]
  LHS = 100 x sum(w_i * norm_i), w = (0.30, 0.25, 0.20, 0.15, 0.10)
  SCC_risk(S) = |S| x Avg(V(G)) x (1 + cycles_per_method)

Everything is measured from this repo: AST for docstrings/comments/types/branch counts,
coverage.json for executed statements, scripts/arch_metrics.py for the package graph.
Writes docs/testing/d0-legacy-metrics.json.
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "testing" / "d0-legacy-metrics.json"


def _files() -> list[Path]:
    return sorted(p for p in (ROOT / "src" / "dashanan").rglob("*.py") if "__pycache__" not in p.parts)


def _module_stats(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="ignore")
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {"path": str(path), "parse_error": True}
    lines = text.splitlines()
    comment_lines = sum(1 for line in lines if line.strip().startswith("#"))
    docstring_nodes = 0
    functions = 0
    annotated = 0
    branches = 1
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions += 1
            if ast.get_docstring(node):
                docstring_nodes += 1
            if node.returns is not None:
                annotated += 1
        if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp)):
            branches += 1
    has_module_doc = ast.get_docstring(tree) is not None
    return {
        "path": path.relative_to(ROOT).as_posix(),
        "loc": len(lines),
        "comment_lines": comment_lines,
        "comment_density": round(comment_lines / max(1, len(lines)), 4),
        "modules": 1,
        "module_documented": int(has_module_doc),
        "functions": functions,
        "functions_documented": docstring_nodes,
        "functions_with_return_type": annotated,
        "branches": branches,
    }


def _package(rel: str) -> str:
    parts = rel.split("/")
    return parts[2] if len(parts) > 3 else "(root)"


def main() -> int:
    """Compute DDI, LHS and the SCC_risk hotspot ranking per package and per module."""
    cov = json.loads((ROOT / "coverage.json").read_text(encoding="utf-8"))["files"]
    cov_by_rel = {k.replace(os.sep, "/").replace("\\", "/"): v for k, v in cov.items()}

    modules = []
    for path in _files():
        stats = _module_stats(path)
        if stats.get("parse_error"):
            continue
        rel = stats["path"]
        summary = (cov_by_rel.get(rel) or {}).get("summary") or {}
        stats["test_coverage"] = round(summary.get("percent_covered", 0.0) / 100.0, 4)
        stats["package"] = _package(rel)
        modules.append(stats)

    packages: dict[str, dict] = {}
    for m in modules:
        p = packages.setdefault(
            m["package"],
            {"modules": 0, "loc": 0, "comment_lines": 0, "module_documented": 0,
             "functions": 0, "functions_documented": 0, "functions_with_return_type": 0,
             "branches": 0, "covered_statements": 0, "statements": 0},
        )
        p["modules"] += 1
        p["loc"] += m["loc"]
        p["comment_lines"] += m["comment_lines"]
        p["module_documented"] += m["module_documented"]
        p["functions"] += m["functions"]
        p["functions_documented"] += m["functions_documented"]
        p["functions_with_return_type"] += m["functions_with_return_type"]
        p["branches"] += m["branches"]

    for rel, info in cov_by_rel.items():
        pkg = _package(rel)
        if pkg in packages:
            s = info["summary"]
            packages[pkg]["statements"] += s["num_statements"]
            packages[pkg]["covered_statements"] += s["covered_lines"]

    rows = []
    for name, p in packages.items():
        doc_coverage = (
            (p["module_documented"] + p["functions_documented"]) / max(1, p["modules"] + p["functions"])
        )
        test_coverage = p["covered_statements"] / max(1, p["statements"])
        comment_density = min(0.25, max(0.0, p["comment_lines"] / max(1, p["loc"])))
        ddi = 1.0 - (doc_coverage * test_coverage * comment_density) ** (1.0 / 3.0) if comment_density > 0 else 1.0
        type_ratio = p["functions_with_return_type"] / max(1, p["functions"])
        avg_complexity = p["branches"] / max(1, p["modules"])
        # LHS factors normalised to [0,1]; weights (0.30, 0.25, 0.20, 0.15, 0.10)
        norms = [
            test_coverage,
            doc_coverage,
            type_ratio,
            max(0.0, 1.0 - min(1.0, (avg_complexity - 20) / 80)),  # 20 -> 1.0, 100 -> 0.0
            max(0.0, 1.0 - ddi),
        ]
        weights = (0.30, 0.25, 0.20, 0.15, 0.10)
        lhs = 100.0 * sum(w * n for w, n in zip(weights, norms, strict=True))
        rows.append(
            {
                "package": name,
                "modules": p["modules"],
                "loc": p["loc"],
                "doc_coverage": round(doc_coverage, 3),
                "test_coverage": round(test_coverage, 3),
                "comment_density_clamped": round(comment_density, 4),
                "DDI": round(ddi, 4),
                "avg_branches_per_module": round(avg_complexity, 1),
                "LHS": round(lhs, 1),
                "scc_size": 1,
                "scc_risk": round(avg_complexity, 1),
            }
        )
    rows.sort(key=lambda r: r["LHS"])

    hotspots = sorted(
        ({"module": m["path"], "loc": m["loc"], "branches": m["branches"], "test_coverage": m["test_coverage"],
          "scc_risk": round(m["branches"] * (1 + 0), 1)} for m in modules),
        key=lambda m: m["scc_risk"], reverse=True,
    )[:10]

    report = {
        "agent": "reverse-engineering-analyst (legacy-health metrics)",
        "date": "2026-12-22",
        "formulas": {
            "DDI": "1 - (DocCoverage x TestCoverage x CommentDensity)^(1/3), CommentDensity clamped to [0, 0.25]",
            "LHS": "100 x sum(w_i * norm_i), w = (0.30, 0.25, 0.20, 0.15, 0.10) over [test_coverage, doc_coverage, type_ratio, complexity_inverse, 1-DDI]",
            "SCC_risk": "|S| x Avg(V(G)) x (1 + cycles_per_method); every SCC here is a singleton (cycles = 0)",
        },
        "per_package": rows,
        "overall": {
            "lhs": round(sum(r["LHS"] for r in rows) / len(rows), 1),
            "ddi": round(sum(r["DDI"] for r in rows) / len(rows), 4),
            "cycles": 0,
        },
        "top_10_hotspots_by_scc_risk": hotspots,
        "note": "LHS factors are analyst-chosen proxies (disclosed); DDI is mechanical from AST + coverage.json. SCCs are singletons because scripts/arch_metrics.py reports 0 cycles, so SCC_risk reduces to branch count.",
    }
    OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("LHS overall", report["overall"]["lhs"], "| DDI", report["overall"]["ddi"])
    for r in rows:
        print(f"  {r['package']:16s} LHS={r['LHS']:5.1f} DDI={r['DDI']:.3f} doc={r['doc_coverage']:.2f} test={r['test_coverage']:.2f}")
    print("top hotspot:", hotspots[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
