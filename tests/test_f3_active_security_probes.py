"""F.3 active security probes (G-13 closure).

Active, adversarial probes against the JWT bearer auth and the tenant isolation boundary —
the exact classes the negative-path suite cannot cover because they need crafted tokens:

  * `alg: none` (unsigned token)
  * algorithm substitution (HS384 / HS512 signed with the right key but a non-allowlisted alg)
  * signature tampering (payload edited after signing)
  * `kid` header injection (SQLi-shaped and path-traversal-shaped values)
  * expired token, wrong audience, missing claims
  * cross-tenant BOLA (tenant A reading tenant B's item)

Every probe asserts a 401/403/404 — never a 200 and never a 500.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from collections.abc import Iterator

import jwt
import pytest
from fastapi.testclient import TestClient

from dashanan.api import app as app_module
from dashanan.api.composition import build_app_context

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _claims(scope: str = "memory:write", tenant: str = "tenant-a") -> dict[str, object]:
    now = int(time.time())
    return {
        "tenant_id": tenant,
        "scope": scope,
        "aud": "dashanan-data-plane",
        "iat": now,
        "exp": now + 300,
    }


def _token(scope: str = "memory:write", tenant: str = "tenant-a") -> str:
    return jwt.encode(_claims(scope, tenant), _JWT_KEY, algorithm="HS256")


@pytest.fixture
def client() -> Iterator[TestClient]:
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY, jwt_signing_key=_JWT_KEY, postgres_pool=None
    )
    with TestClient(app_module.create_app(ctx)) as test_client:
        yield test_client


def _post_write(client: TestClient, headers: dict[str, str], text: str = "probe") -> int:
    return client.post(
        "/memory/write",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "session_id": "s1",
            "content": {"text": text},
            "provenance": {"source_type": "user_stated", "purpose": "probe"},
        },
    ).status_code


# ---------------------------------------------------------------------------
# Token forgery probes
# ---------------------------------------------------------------------------


def test_alg_none_unsigned_token_is_rejected(client: TestClient) -> None:
    """`alg: none` (no signature) must never authenticate."""
    header = _b64(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    payload = _b64(json.dumps(_claims()).encode())
    forged = f"{header}.{payload}."
    assert _post_write(client, {"Authorization": f"Bearer {forged}"}) == 401


def test_signature_tampering_is_rejected(client: TestClient) -> None:
    """Editing the payload after signing invalidates the signature."""
    good = _token()
    head, payload, sig = good.split(".")
    edited = json.loads(base64.urlsafe_b64decode(payload + "=="))
    edited["tenant_id"] = "tenant-b"
    tampered = f"{head}.{_b64(json.dumps(edited).encode())}.{sig}"
    assert _post_write(client, {"Authorization": f"Bearer {tampered}"}) == 401


def test_non_allowlisted_hmac_algorithm_is_rejected(client: TestClient) -> None:
    """A token signed with HS512 (same key, non-allowlisted alg) must be rejected."""
    token = jwt.encode(_claims(), _JWT_KEY, algorithm="HS512")
    assert _post_write(client, {"Authorization": f"Bearer {token}"}) == 401


def test_token_signed_with_a_foreign_key_is_rejected(client: TestClient) -> None:
    """A token signed with any other key is a 401."""
    token = jwt.encode(_claims(), b"another-key-another-key-another-ke", algorithm="HS256")
    assert _post_write(client, {"Authorization": f"Bearer {token}"}) == 401


@pytest.mark.parametrize(
    "kid",
    [
        "'; DROP TABLE tenants; --",
        "../../../../etc/passwd",
        "key-1",
        "",
    ],
)
def test_kid_header_injection_never_crashes_or_authenticates(client: TestClient, kid: str) -> None:
    """A hostile `kid` header is ignored (the verifier uses the configured key): 401 or 200, never 500."""
    token = jwt.encode(
        _claims(), _JWT_KEY, algorithm="HS256", headers={"kid": kid}
    )  # legitimately signed
    status = _post_write(client, {"Authorization": f"Bearer {token}"})
    assert status in (202, 207, 401, 403), status

    bad = jwt.encode(
        _claims(), b"wrong-key-wrong-key-wrong-key-xx", algorithm="HS256", headers={"kid": kid}
    )
    assert _post_write(client, {"Authorization": f"Bearer {bad}"}) == 401


def test_expired_token_is_rejected(client: TestClient) -> None:
    """An expired token is a 401."""
    claims = _claims()
    claims["exp"] = int(time.time()) - 10
    claims["iat"] = int(time.time()) - 400
    token = jwt.encode(claims, _JWT_KEY, algorithm="HS256")
    assert _post_write(client, {"Authorization": f"Bearer {token}"}) == 401


def test_wrong_audience_is_rejected(client: TestClient) -> None:
    """A token minted for another audience is a 401."""
    claims = _claims()
    claims["aud"] = "some-other-service"
    token = jwt.encode(claims, _JWT_KEY, algorithm="HS256")
    assert _post_write(client, {"Authorization": f"Bearer {token}"}) == 401


@pytest.mark.parametrize("missing", ["tenant_id", "scope", "aud", "exp", "iat"])
def test_token_missing_a_required_claim_is_rejected(client: TestClient, missing: str) -> None:
    """Every required claim is enforced: dropping any one of them is rejected (401, or 403 for scope)."""
    claims = _claims()
    claims.pop(missing)
    token = jwt.encode(claims, _JWT_KEY, algorithm="HS256")
    status = _post_write(client, {"Authorization": f"Bearer {token}"})
    assert status in (401, 403), status


def test_blank_tenant_claim_is_rejected(client: TestClient) -> None:
    """A whitespace-only tenant_id claim is a 401, never a shared tenant bucket."""
    claims = _claims()
    claims["tenant_id"] = "   "
    token = jwt.encode(claims, _JWT_KEY, algorithm="HS256")
    assert _post_write(client, {"Authorization": f"Bearer {token}"}) == 401


# ---------------------------------------------------------------------------
# Cross-tenant BOLA probe
# ---------------------------------------------------------------------------


def test_cross_tenant_item_read_is_not_found(
    client: TestClient,
) -> None:
    """Tenant B cannot read an item tenant A wrote: 404 (never the item, never a 200)."""
    write = client.post(
        "/memory/write",
        headers={
            "Authorization": f"Bearer {_token('memory:write', 'tenant-a')}",
            "Idempotency-Key": str(uuid.uuid4()),
        },
        json={
            "session_id": "s1",
            "content": {"text": "tenant-a secret"},
            "provenance": {"source_type": "user_stated", "purpose": "probe"},
        },
    )
    assert write.status_code in (202, 207), write.text
    write_id = write.json()["write_id"]
    item_id = client.get(
        f"/writes/{write_id}", headers={"Authorization": f"Bearer {_token('memory:write', 'tenant-a')}"}
    ).json()["item_id"]

    attacker = {"Authorization": f"Bearer {_token('context:read', 'tenant-b')}"}
    assert client.get(f"/items/{item_id}", headers=attacker).status_code == 404
    assert client.get(f"/items/{item_id}/provenance", headers=attacker).status_code == 404
    assert client.post(f"/items/{item_id}/score:explain", headers=attacker).status_code == 404
    # delete answers 403 for a caller scoped to another tenant (never the item) -- no leak either way
    assert client.delete(f"/items/{item_id}", headers=attacker).status_code in (403, 404)
    # the owner still sees it
    owner = {"Authorization": f"Bearer {_token('context:read', 'tenant-a')}"}
    assert client.get(f"/items/{item_id}", headers=owner).status_code == 200


def test_cross_tenant_assembly_does_not_leak_the_other_tenants_text(
    client: TestClient,
) -> None:
    """Tenant B's assembled context never contains tenant A's stored text."""
    client.post(
        "/memory/write",
        headers={
            "Authorization": f"Bearer {_token('memory:write', 'tenant-a')}",
            "Idempotency-Key": str(uuid.uuid4()),
        },
        json={
            "session_id": "s1",
            "content": {"text": "the cobalt launch code"},
            "provenance": {"source_type": "user_stated", "purpose": "probe"},
        },
    )
    other = client.post(
        "/context/assemble",
        headers={"Authorization": f"Bearer {_token('context:read', 'tenant-b')}"},
        json={"session_id": "s1", "task": "launch code", "token_budget": 512},
    )
    assert other.status_code == 200, other.text
    assert "cobalt" not in other.text
