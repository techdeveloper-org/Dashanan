# Phase D.0 — Enforcement Coverage Matrix (static-analysis-engineer)

Rule source: `pyproject.toml`, `CLAUDE.md`, `SRS.md` NFRs, `.github/workflows/ci.yml`.
Classification: ENFORCED = a real mechanism fails the build; POLICY-ONLY = documented only.

| # | Rule (where stated) | Class | Mechanism | Status |
|---|---|---|---|---|
| E-01 | `mypy` strict on `src` (`pyproject.toml [tool.mypy]`, CLAUDE.md) | ENFORCED | `python -m mypy src` (verified: Success, 131 files) | PASS |
| E-02 | ruff rule set + line-length 120 (`pyproject.toml [tool.ruff]`) | ENFORCED | `python -m ruff check src tests` (verified: All checks passed) | PASS |
| E-03 | Python >= 3.12 (`pyproject.toml requires-python`) | ENFORCED | `pip install -e .` refuses on older interpreters | PASS (3.13.17) |
| E-04 | Layering invariant 1: no `dashanan.domain` → `dashanan.infrastructure` (HLD 3.0, CLAUDE.md) | ENFORCED | `tests/test_layering_fitness.py` (AST) | PASS |
| E-05 | Full test suite on push/PR, Python 3.12 + 3.13 (`.github/workflows/ci.yml`) | ENFORCED | CI job `test` | PRESENT |
| E-06 | Dependency vulnerability scan (`.github/workflows/ci.yml`) | ENFORCED | CI job `dependency-audit` (`pip-audit`) — but it audits the clean runner env, so it sees only declared deps | PRESENT (semantics caveat) |
| E-07 | Code coverage >= 95 % (SRS NFR / project target) | **POLICY-ONLY** | no `fail_under` in `pyproject.toml`, no CI coverage gate | **CLOSED 2026-12-22 — measured 95.12 %** |
| E-08 | DRE >= 0.95 (project target) | **POLICY-ONLY** | no mechanism computes or gates DRE | GAP |
| E-09 | Static analysis (SAST) in CI | **ABSENT** | no job, no tool config | **GAP G-04** |
| E-10 | Secret scanning in CI / pre-commit | **ABSENT** | no job, no `.pre-commit-config.yaml`, no gitleaks/trufflehog config | **GAP G-04** |
| E-11 | SBOM kept current (CERT-In / DPDP evidence) | **POLICY-ONLY** | `sbom.json` was a stale placeholder (0 components) until this run added `scripts/generate_sbom.py`; no CI step runs it | **GAP (partially closed: F-04)** |
| E-12 | Spec-drift check (live app vs `openapi.yaml`) | **ABSENT** | no Schemathesis/Dredd/contract test | GAP G-10 |
| E-13 | No bare `except:` / no `print()` in `src` (python-backend-engineer rules) | PARTIAL | ruff `BLE` catches blind except; `print()` is not covered by the selected ruff rule set | PARTIAL |

Verdict: **2 actual enforcement gaps in CI today (E-09, E-10) + 4 POLICY-ONLY rules that the repo documents but nothing enforces (E-07, E-08, E-11, E-12)** — the first-run POLICY-ONLY findings are reported, not treated as retroactively blocking, per the D.0 rule.
