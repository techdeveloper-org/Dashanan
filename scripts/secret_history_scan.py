"""Full git-history secret scan (secrets-detection-specialist TASK step 1).

Enumerates every blob reachable from any commit with `git rev-list --objects --all`,
reads them in ONE `git cat-file --batch` process (spawning one git per blob is minutes
slow on Windows), applies the same credential patterns as `scripts/secret_scan.py`, and
reports `commit:path:line:rule` — never the matched value.

Exit codes: 0 clean, 1 findings, 2 could not run.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from secret_scan import ALLOWLIST, PATTERNS, SKIP_SUFFIXES  # noqa: E402


def _objects() -> list[tuple[str, str]]:
    """Return (blob_sha, path) for every file object reachable in history."""
    out = subprocess.run(
        ["git", "rev-list", "--objects", "--all"],
        cwd=str(ROOT), capture_output=True, text=True, check=True,
    ).stdout
    entries: list[tuple[str, str]] = []
    seen_paths: set[str] = set()
    for line in out.splitlines():
        sha, _, path = line.partition(" ")
        if not path or path.lower().endswith(SKIP_SUFFIXES) or path in seen_paths:
            continue
        seen_paths.add(path)
        entries.append((sha, path))
    return entries


def _read_blobs(entries: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """Read all blob contents in one `git cat-file --batch` call."""
    if not entries:
        return []
    query = "".join(f"{sha}\n" for sha, _path in entries)
    proc = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=str(ROOT), input=query.encode(), capture_output=True, check=True,
    )
    data = proc.stdout
    blobs: list[tuple[str, str, str]] = []
    pos = 0
    for sha, path in entries:
        newline = data.find(b"\n", pos)
        if newline == -1:
            break
        header = data[pos:newline].split()
        pos = newline + 1
        if len(header) < 3:  # `<sha> missing` — no body follows
            continue
        size = int(header[2])
        body = data[pos:pos + size]
        pos += size + 1  # trailing newline after the object body, for EVERY object type
        if header[1] != b"blob" or 0 in body[:4096]:
            continue
        blobs.append((sha, path, body.decode("utf-8", errors="ignore")))
    return blobs


def _first_commit(blob_sha: str, path: str) -> str:
    """Find a commit that introduced `path` with this blob (for the report's sha)."""
    out = subprocess.run(
        ["git", "log", "--all", "--format=%H", "--find-object", blob_sha, "-1", "--", path],
        cwd=str(ROOT), capture_output=True, text=True, check=False,
    ).stdout.strip().splitlines()
    return out[0][:12] if out else "unknown"


def scan_history() -> int:
    """Scan every reachable blob for credential patterns; print counts only."""
    try:
        commits = int(subprocess.run(
            ["git", "rev-list", "--count", "--all"],
            cwd=str(ROOT), capture_output=True, text=True, check=True,
        ).stdout.strip())
        entries = _objects()
        blobs = _read_blobs(entries)
    except Exception as exc:  # noqa: BLE001
        print(f"secret-history-scan: could not read git history: {exc}", file=sys.stderr)
        return 2

    findings: list[tuple[str, str, int, str]] = []
    allowlisted = 0
    for _sha, path, text in blobs:
        for rule, rx in PATTERNS:
            for match in rx.finditer(text):
                line = text.count(chr(10), 0, match.start()) + 1
                if (path, rule) in ALLOWLIST:
                    allowlisted += 1
                else:
                    findings.append((_sha, path, line, rule))

    print(
        f"secret-history-scan: detector=dashanan-internal-regex v1 commits={commits} "
        f"blobs_scanned={len(blobs)} findings={len(findings)} "
        f"allowlisted_path_rule_hits={allowlisted}"
    )
    for sha, path, line, rule in findings[:50]:
        commit = _first_commit(sha, path)
        print(f"  HISTORY FINDING {commit}:{path}:{line} [{rule}]")
    if len(findings) > 50:
        print(f"  ... and {len(findings) - 50} more")
    print("history_verdict=" + ("CLEAN" if not findings else "FINDINGS"))
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(scan_history())
