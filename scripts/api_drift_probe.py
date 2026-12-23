"""Per-operation spec-drift probe (api-testing-engineer task 6).

Runs the API contract suites while recording every `(method, path, status)` the real app
answers, then compares that against the codes declared in `docs/phase-1.5-api/openapi.yaml`
operation by operation.

Verdicts per operation:
  MATCH            every declared code was observed, no undeclared code was observed
  UNDECLARED-ONLY  the app answered a code the spec does not declare
  PARTIAL          some declared codes were never observed in this probe (see covered_triples
                   for the full-suite coverage number)

Writes docs/testing/d3-api-drift-report.json
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "docs" / "phase-1.5-api" / "openapi.yaml"
OUT = ROOT / "docs" / "testing" / "d3-api-drift-report.json"
_TRIPLE_LOG = ROOT / "docs" / "testing" / "_observed_triples.json"

_PROBE_PLUGIN = '''
import json
from pathlib import Path

_OBSERVED: list[list[object]] = []


def pytest_configure(config):  # noqa: ARG001
    from starlette.testclient import TestClient

    original = TestClient.request

    def recording(self, method, url, *args, **kwargs):
        response = original(self, method, url, *args, **kwargs)
        _OBSERVED.append([str(method).upper(), str(url), int(response.status_code)])
        return response

    TestClient.request = recording


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001
    Path(r"%s").write_text(json.dumps(_OBSERVED), encoding="utf-8")
'''


def _template_regex(template: str) -> str:
    """Compile an OpenAPI path template into an anchored regex (`{param}` -> `[^/]+`)."""
    parts: list[str] = []
    for chunk in re.split(r"(\{[^}]+\})", template):
        if chunk.startswith("{") and chunk.endswith("}"):
            parts.append("[^/]+")
        else:
            parts.append(re.escape(chunk))
    return "^" + "".join(parts) + "$"


def _normalise(path: str, templates: list[str]) -> str:
    """Map a concrete request path onto the OpenAPI template that matches it."""
    path = path.split("?", 1)[0]
    for template in templates:
        if re.match(_template_regex(template), path):
            return template
    return path


def main() -> int:
    """Run the contract suites under the recording plugin and diff against the spec."""
    plugin_path = ROOT / "docs" / "testing" / "_record_plugin.py"
    plugin_path.write_text(_PROBE_PLUGIN % _TRIPLE_LOG.as_posix(), encoding="utf-8")
    try:
        subprocess.run(
            [
                sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider",
                "-p", "_record_plugin", *(["tests", "--ignore=tests/integration"] if "--full" in sys.argv else [
                    "tests/test_api_contract_negative_paths.py",
                    "tests/test_api_contract_success_and_boundary.py",
                    "tests/test_openapi_spec_drift.py",
                ]),
            ],
            cwd=ROOT, env={**_env(), "PYTHONPATH": str(ROOT / "docs" / "testing") + ";" + str(ROOT / "src")},
            capture_output=True, text=True, timeout=1800, check=False,
        )
        observed: list[list[Any]] = json.loads(_TRIPLE_LOG.read_text(encoding="utf-8"))
    finally:
        plugin_path.unlink(missing_ok=True)
        _TRIPLE_LOG.unlink(missing_ok=True)

    spec = yaml.safe_load(SPEC.read_text(encoding="utf-8"))
    paths: dict[str, Any] = spec["paths"]
    declared: dict[tuple[str, str], set[int]] = {}
    for template, item in paths.items():
        for method, operation in item.items():
            if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                continue
            codes = {int(code) for code in operation.get("responses", {}) if str(code).isdigit()}
            declared[(method.upper(), template)] = codes

    seen: dict[tuple[str, str], set[int]] = {}
    for method, raw_path, status in observed:
        template = _normalise(str(raw_path), list(paths))
        seen.setdefault((method, template), set()).add(int(status))

    operations: list[dict[str, Any]] = []
    for key, codes in sorted(declared.items()):
        observed_codes = seen.get(key, set())
        undeclared = sorted(observed_codes - codes)
        missing = sorted(codes - observed_codes)
        verdict = "MATCH" if not undeclared and not missing else ("UNDECLARED-ONLY" if undeclared else "PARTIAL")
        operations.append(
            {
                "operation": f"{key[0]} {key[1]}",
                "declared": sorted(codes),
                "observed": sorted(observed_codes),
                "undeclared_observed": undeclared,
                "declared_not_observed_here": missing,
                "verdict": verdict,
            }
        )

    declared_total = sum(len(v) for v in declared.values())
    covered_total = sum(len(codes & seen.get(key, set())) for key, codes in declared.items())
    report = {
        "agent": "api-testing-engineer",
        "mode": "full-suite" if "--full" in sys.argv else "contract-suites",
        "declared_triples": declared_total,
        "covered_declared_triples": covered_total,
        "C_api": round(covered_total / declared_total, 4) if declared_total else 0.0,
        "date": "2026-12-22",
        "spec": "docs/phase-1.5-api/openapi.yaml",
        "operations": len(declared),
        "triples_recorded": len(observed),
        "verdict_summary": {
            v: sum(1 for op in operations if op["verdict"] == v) for v in ("MATCH", "PARTIAL", "UNDECLARED-ONLY")
        },
        "undeclared_observed_total": sum(len(op["undeclared_observed"]) for op in operations),
        "operations_detail": operations,
        "note": (
            "PARTIAL means a declared code was not exercised by these three suites in this run; "
            "C_api=112/112 is the full-suite number recorded in d3-api-report.json"
        ),
    }
    OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report["verdict_summary"]))
    print("undeclared observed:", report["undeclared_observed_total"])
    for op in operations:
        if op["undeclared_observed"]:
            print("  UNDECLARED", op["operation"], op["undeclared_observed"], "declared", op["declared"])
    return 0


def _env() -> dict[str, str]:
    import os

    return dict(os.environ)


if __name__ == "__main__":
    raise SystemExit(main())
