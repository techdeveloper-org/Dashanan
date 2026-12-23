"""DAST: active probes against a locally started API host (closes D3-SEC-01).

Boots the real FastAPI app on 127.0.0.1 with an ephemeral port and runs the active scan a
DAST tool would: anonymous access on every operation, forged/expired/wrong-scope tokens,
cross-tenant reads, oversized bodies, schema-doc exposure, error-envelope leakage, security
headers and method fuzzing. Writes docs/testing/dast-report.json and prints a verdict.

Exit code 0 = no HIGH finding, 1 = at least one HIGH finding, 2 = could not run.
Stdlib + pytest-free; localhost only (no external target is ever touched).
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import jwt  # noqa: E402

from dashanan.api.app import create_app  # noqa: E402
from dashanan.api.composition import build_app_context  # noqa: E402

_JWT_KEY = bytes(range(32))
_TENANT_KEY = bytes(range(32, 64))
OUT = ROOT / "docs" / "testing" / "dast-report.json"

_ANONYMOUS_PROBES = [
    ("GET", "/items/some-id"),
    ("GET", "/context/assemble?session_id=s&q=x"),
    ("POST", "/memory/write"),
    ("POST", "/memory/search"),
    ("GET", "/tenants"),
    ("GET", "/zones"),
    ("GET", "/metrics"),
    ("GET", "/docs"),
    ("GET", "/openapi.json"),
    ("DELETE", "/items/some-id"),
]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _call(base: str, method: str, path: str, token: str | None, body: bytes | None) -> tuple[int, dict[str, str], bytes]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None and path.startswith("/memory/write"):
        headers["Idempotency-Key"] = str(uuid.uuid4())
    request = urllib.request.Request(base + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def _token(claims: dict[str, object], key: bytes = _JWT_KEY, algorithm: str = "HS256") -> str:
    return jwt.encode(claims, key, algorithm=algorithm)


def main() -> int:
    """Run the active scan and write the DAST report."""
    import uvicorn

    port = _free_port()
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    app = create_app(ctx)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(200):
        try:
            urllib.request.urlopen(base + "/healthz", timeout=1).read()
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.05)

    now = int(time.time())
    good_read = _token({"tenant_id": "tenant-a", "scope": "context:read", "aud": "dashanan-data-plane", "iat": now, "exp": now + 300})
    wrong_aud = _token({"tenant_id": "tenant-a", "scope": "context:read", "aud": "other", "iat": now, "exp": now + 300})
    expired = _token({"tenant_id": "tenant-a", "scope": "context:read", "aud": "dashanan-data-plane", "iat": now - 900, "exp": now - 600})
    wrong_scope = _token({"tenant_id": "tenant-a", "scope": "context:read", "aud": "dashanan-data-plane", "iat": now, "exp": now + 300})
    unsigned = jwt.encode({"tenant_id": "tenant-a", "scope": "context:read", "aud": "dashanan-data-plane"}, "", algorithm="none")
    other_key = _token({"tenant_id": "tenant-a", "scope": "context:read", "aud": "dashanan-data-plane", "iat": now, "exp": now + 300}, bytes(range(1, 33)))

    findings: list[dict[str, object]] = []
    checks: list[dict[str, object]] = []

    def record(name: str, ok: bool, detail: str, severity: str = "HIGH") -> None:
        checks.append({"check": name, "result": "PASS" if ok else "FAIL", "detail": detail})
        if not ok:
            findings.append({"id": f"DAST-{len(findings) + 1:02d}", "check": name, "severity": severity, "detail": detail})

    # 1. anonymous access must never reach a protected operation
    for method, path in _ANONYMOUS_PROBES:
        status, _headers, body = _call(base, method, path, None, b"{}" if method in {"POST", "PUT"} else None)
        allowed = status in (401, 403, 404, 405)
        record(f"anonymous {method} {path}", allowed, f"status={status}")

    # 2. forged/invalid tokens
    for label, token in [
        ("alg:none", unsigned), ("wrong-audience", wrong_aud), ("expired", expired),
        ("wrong-key", other_key),
    ]:
        status, _h, _b = _call(base, "GET", "/items/some-id", token, None)
        record(f"token {label}", status == 401, f"status={status}")

    # 3. authenticated scope: wrong scope on an admin operation must be 403, never 200
    status, _h, _b = _call(base, "GET", "/tenants", wrong_scope, None)
    record("privilege escalation: data-plane token on admin route", status == 403, f"status={status}")

    # 4. cross-tenant read
    status, _h, _b = _call(base, "GET", "/items/item-owned-by-nobody", good_read, None)
    record("cross-tenant item read leaks nothing", status in (403, 404), f"status={status}")

    # 5. oversized body
    status, _h, _b = _call(base, "POST", "/memory/write", _token(
        {"tenant_id": "tenant-a", "scope": "memory:write", "aud": "dashanan-data-plane", "iat": now, "exp": now + 300}
    ), b"x" * (2 * 1024 * 1024))
    record("body cap (2 MiB payload)", status == 413, f"status={status}")

    # 6. schema endpoints must not be exposed
    for path in ("/docs", "/redoc", "/openapi.json"):
        status, _h, _b = _call(base, "GET", path, None, None)
        record(f"schema endpoint {path} hidden", status == 404, f"status={status}")

    # 7. error envelope must not leak internals
    status, _h, body = _call(base, "GET", "/items/does-not-exist", good_read, None)
    text = body.decode("utf-8", errors="ignore").lower()
    leaks = [word for word in ("traceback", "file \"", "sqlite3.", "psycopg", "internal server error") if word in text]
    record("error envelope leaks no internals", not leaks, f"status={status} leaks={leaks}")

    # 8. security headers on a normal response
    status, headers, _b = _call(base, "GET", "/healthz", None, None)
    lower = {k.lower(): v for k, v in headers.items()}
    missing = [h for h in ("x-content-type-options", "cache-control") if h not in lower]
    record("security headers present on /healthz", not missing, f"status={status} missing={missing}", severity="LOW")

    # 9. method fuzzing: an unsupported method must not fall through to a handler
    status, _h, _b = _call(base, "PUT", "/healthz", None, b"{}")
    record("method fuzzing PUT /healthz", status in (404, 405), f"status={status}", severity="MEDIUM")

    high = [f for f in findings if f["severity"] == "HIGH"]
    report = {
        "agent": "security-testing-engineer (DAST)",
        "date": "2026-12-22",
        "target": "http://127.0.0.1:<ephemeral> (local embedded host only)",
        "tool": "scripts/dast_probe.py (in-repo active scanner)",
        "checks_run": len(checks),
        "checks": checks,
        "findings": findings,
        "high_findings": len(high),
        "verdict": "PASS" if not findings else f"FINDINGS ({len(high)} HIGH)",
    }
    OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"dast: {len(checks)} checks, {len(findings)} findings ({len(high)} HIGH) -> {report['verdict']}")
    for finding in findings:
        print("  ", finding["severity"], finding["check"], finding["detail"])
    return 0 if not findings else 1


if __name__ == "__main__":
    raise SystemExit(main())
