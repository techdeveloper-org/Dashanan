"""Secret scan for tracked files (CI gate) — fails the build on a credential-shaped hit.

Design notes:
  * stdlib only, deterministic, no network access.
  * scans `git ls-files` (tracked content only) — an untracked `.env` is *expected* and is
    never read; its tracked-exclusion is asserted separately.
  * reports path:line:rule and NEVER the matched value (a scanner that echoes the secret
    into CI logs is itself the leak).
  * a hit inside `tests/` is allowed when it is listed in the allowlist below with a reason.

Exit code 0 = clean, 1 = at least one non-allowlisted hit, 2 = could not run.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SKIP_SUFFIXES = (".png", ".jpg", ".jpeg", ".whl", ".zip", ".pyc", ".gz", ".ico", ".pdf", ".drawio")

# (rule, pattern) — every pattern matches CREDENTIAL material, not identifiers.
PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("aws-access-key-id", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("private-key-block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("github-pat", re.compile(r"ghp_[A-Za-z0-9]{20,}")),
    ("slack-token", re.compile(r"xox[baprs]-[0-9A-Za-z\-]{10,}")),
    (
        "generic-credential-assignment",
        re.compile(
            r"(?i)(?:password|passwd|secret|api[_-]?key|access[_-]?key|token)\s*[:=]\s*"
            r"['\"]([A-Za-z0-9+/=_\-]{12,})['\"]"
        ),
    ),
]

# A file+rule pair we have reviewed and accept: synthetic test fixtures deliberately looking
# like credentials. Keyed by (relative path, rule) so a NEW finding in the same file still fails.
ALLOWLIST: dict[tuple[str, str], str] = {
    ("tests/test_composition_root.py", "generic-credential-assignment"): "synthetic fixture password",
    ("tests/test_migration_runner_dash024.py", "generic-credential-assignment"): "synthetic fixture password",
    ("tests/test_qa_dash055_ownership_reassignment_bypass.py", "generic-credential-assignment"): "synthetic fixture",
    ("tests/test_settings_dash024.py", "generic-credential-assignment"): "synthetic fixture password/api_key",
    ("tests/test_d15_independent_oracles.py", "generic-credential-assignment"): "Luhn test card fixture",
    ("tests/test_f3_active_security_probes.py", "generic-credential-assignment"): "forged-token probe fixture",
}


def _tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=str(ROOT), capture_output=True, text=True, check=True)
    return [line for line in out.stdout.splitlines() if line.strip()]


def main() -> int:
    """Scan tracked files; print findings (path:line:rule only) and return an exit code."""
    try:
        files = _tracked_files()
    except Exception as exc:  # noqa: BLE001
        print(f"secret-scan: could not list tracked files: {exc}", file=sys.stderr)
        return 2

    hits: list[tuple[str, int, str]] = []
    allowlisted: list[tuple[str, int, str]] = []
    scanned = 0
    for rel in files:
        if rel.lower().endswith(SKIP_SUFFIXES):
            continue
        path = ROOT / rel
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        scanned += 1
        for rule, rx in PATTERNS:
            for match in rx.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                if (rel, rule) in ALLOWLIST:
                    allowlisted.append((rel, line, rule))
                else:
                    hits.append((rel, line, rule))

    # The working-tree `.env` must never be tracked (it is expected to exist locally).
    env_tracked = ".env" in files

    print("secret-scan detector: dashanan-internal-regex v1 (no external detector installed offline)")
    print(f"secret-scan: {scanned} tracked files scanned, {len(hits)} finding(s), "
          f"{len(allowlisted)} allowlisted")
    for rel, line, rule in hits:
        print(f"  FINDING {rel}:{line} [{rule}]")
    for rel, line, rule in allowlisted:
        print(f"  allowlisted {rel}:{line} [{rule}] — {ALLOWLIST[(rel, rule)]}")
    if env_tracked:
        print("  FINDING .env is tracked by git — it must stay untracked/ignored")
    if "--history" in sys.argv:
        from secret_history_scan import scan_history

        return scan_history()

    return 1 if (hits or env_tracked) else 0


if __name__ == "__main__":
    raise SystemExit(main())
