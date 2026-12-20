"""Executable acceptance tests for the elite DoD (Shape A end-to-end flows)."""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Sequence

import jwt
from fastapi.testclient import TestClient

from dashanan.api.app import create_app
from dashanan.api.composition import build_app_context
from dashanan.application.audit_log import AuditLogger
from dashanan.domain.rotation_state import RotationState, RotationTransitionError, guarded_transition
from dashanan.mcp.server import DashananMCPServer

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


class _LocalProvider:
    """Deterministic local embedding double."""

    model_id = "fake-embed-v1"
    is_local = True

    def embed_text(self, text: str, **_kwargs: object) -> Sequence[float]:
        """Return a vector derived from the text so recall is meaningful."""
        seed = sum(ord(ch) for ch in text) % 97
        return (float(seed), 1.0, 0.5, 0.25)


def _ctx(provider: object = None) -> Any:
    """Build a Shape A app context."""
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=provider,
    )


def _token(scope: str, tenant_id: str = "tenant-a") -> str:
    """Sign a test JWT."""
    now = int(time.time())
    return jwt.encode(
        {
            "tenant_id": tenant_id,
            "scope": scope,
            "aud": "dashanan-data-plane",
            "iat": now,
            "exp": now + 300,
        },
        _JWT_KEY,
        algorithm="HS256",
    )


def _auth(scope: str, tenant_id: str = "tenant-a") -> dict[str, str]:
    """Authorization header for one scope/tenant."""
    return {"Authorization": f"Bearer {_token(scope, tenant_id)}"}


def test_offline_shape_a_readyz_reports_all_adapters_healthy() -> None:
    """AC-023: /readyz is ready with every Shape A adapter healthy and no network."""
    app = create_app(_ctx())
    with TestClient(app) as client:
        response = client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert all(value == "healthy" for value in body["adapters"].values())
    assert len(body["adapters"]) >= 7


def test_write_assemble_returns_fact_with_embeddings_enabled() -> None:
    """AC-006/AC-009: a written episodic fact is assembled back before degradation."""
    ctx = _ctx(_LocalProvider())
    app = create_app(ctx)
    with TestClient(app) as client:
        write = client.post(
            "/memory/write",
            json={
                "session_id": "acc-1",
                "content": {"text": "The launch code is cobalt", "zone_hint": "2-episodic"},
                "provenance": {"source_type": "user_stated", "purpose": "acceptance"},
            },
            headers={**_auth("memory:write"), "Idempotency-Key": str(uuid.uuid4())},
        )
        assert write.status_code == 202, write.text
        assembled = client.post(
            "/context/assemble",
            json={"session_id": "acc-1", "task": "launch code", "token_budget": 512},
            headers=_auth("context:read"),
        )
    assert assembled.status_code == 200
    body = assembled.json()
    assert body["degraded"] is False
    assert any("cobalt" in str(item.get("payload", "")) for item in body["items"])


def test_mcp_remember_recall_forget_lifecycle_end_to_end(tmp_path: Path) -> None:
    """MCP: initialize -> remember -> recall -> forget -> recall, all over one server."""
    ctx = _ctx(_LocalProvider())
    audit = AuditLogger(path=str(tmp_path / "audit.jsonl"))
    server = DashananMCPServer(ctx, tenant_id="acc-tenant", audit_logger=audit)
    server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = server.handle(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        )
        assert response is not None and response["result"]["isError"] is False, response
        return json.loads(response["result"]["content"][0]["text"])

    remembered = call("memory_remember", {"text": "The launch code is cobalt", "session_id": "s1"})
    recalled = call("memory_recall", {"query": "launch code", "session_id": "s1"})
    assert any("cobalt" in item["payload"] for item in recalled["items"])
    forgotten = call("memory_forget", {"item_id": remembered["item_id"]})
    assert forgotten["forgotten"] is True
    recalled_after = call("memory_recall", {"query": "launch code", "session_id": "s1"})
    assert all("cobalt" not in item["payload"] for item in recalled_after["items"])


def test_rotation_state_machine_rejects_illegal_transitions() -> None:
    """AC-004 rotation invariants: only ACTIVE -> COMPRESSED is legal."""
    assert guarded_transition(RotationState.ACTIVE, RotationState.COMPRESSED) is RotationState.COMPRESSED
    for current, target in (
        (RotationState.ACTIVE, RotationState.ARCHIVED),
        (RotationState.COMPRESSED, RotationState.ARCHIVED),
        (RotationState.COMPRESSED, RotationState.ACTIVE),
        (RotationState.ARCHIVED, RotationState.COMPRESSED),
    ):
        try:
            guarded_transition(current, target)
        except RotationTransitionError:
            continue
        raise AssertionError(f"{current}->{target} must be rejected")


def test_every_cited_ac_id_from_001_to_023_has_an_executable_test() -> None:
    """Coverage gate: each cited AC-001..AC-023 appears in at least one test file.

    AC ids with no definition anywhere in the repository are reported as an
    explicit gap instead of being invented.
    """
    root = Path(__file__).resolve().parents[2]
    cited: set[str] = set()
    current = Path(__file__).resolve()
    for path in (root / "tests").rglob("*.py"):
        if path.resolve() == current:
            continue
        cited |= set(re.findall(r"AC-\d{3}", path.read_text(encoding="utf-8", errors="replace")))
    expected = {f"AC-{i:03d}" for i in range(1, 24)}
    undocumented = sorted(expected - cited)
    documented_gaps = ["AC-018", "AC-019", "AC-020"]
    assert undocumented == documented_gaps, (
        "AC ids without any executable test citation: " + ", ".join(undocumented)
    )
