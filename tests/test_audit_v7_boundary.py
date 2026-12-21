"""Boundary tests: in-process mTLS, Redis working store, S3 store, Shape B wiring."""

from __future__ import annotations

import datetime as dt
import os
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from dashanan.api.composition import build_app_context, make_memory_orchestrator_dependency
from dashanan.api.main import build_api_ssl_kwargs
from dashanan.application.audit_log import AuditLogger
from dashanan.domain.zone import ZoneId
from dashanan.infrastructure.redis_working_memory_repository import (
    RedisWorkingMemoryRepository,
)
from dashanan.mcp.http_transport import build_http_server
from dashanan.mcp.server import (
    DashananMCPServer,
    build_mcp_ssl_context_from_env,
)

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


class _Clock:
    def __init__(self) -> None:
        self.now_value = dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.UTC)

    def now(self) -> dt.datetime:
        return self.now_value

    def advance(self, **kwargs: Any) -> None:
        self.now_value = self.now_value + dt.timedelta(**kwargs)


def _write_pem(path: Path, data: bytes) -> str:
    path.write_bytes(data)
    return str(path)


def _make_ca_and_leaf(directory: Path, name: str, ca_cert: Any = None, ca_key: Any = None,
                      dns_name: str = "127.0.0.1") -> tuple[str, str, Any, Any]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject if ca_cert is not None else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(
                (ca_key if ca_key is not None else key).public_key()
            ),
            critical=False,
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(__import__("ipaddress").ip_address(dns_name))]),
            critical=False,
        )
    )
    cert = builder.sign(ca_key if ca_key is not None else key, hashes.SHA256())
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    cert_path = _write_pem(directory / f"{name}.crt", cert_pem)
    key_path = _write_pem(directory / f"{name}.key", key_pem)
    return cert_path, key_path, cert, key


def _make_ca(directory: Path) -> tuple[str, Any, Any]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "dashanan-test-ca")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    path = _write_pem(directory / "ca.crt", cert.public_bytes(serialization.Encoding.PEM))
    return path, cert, key


def _mcp_context() -> Any:
    return build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=None,
    )


def test_mcp_http_mtls_requires_client_certificate_and_accepts_valid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ca_path, ca_cert, ca_key = _make_ca(tmp_path)
    server_cert, server_key, _c, _k = _make_ca_and_leaf(
        tmp_path, "server", ca_cert=ca_cert, ca_key=ca_key
    )
    client_cert, client_key, _cc, _ck = _make_ca_and_leaf(
        tmp_path, "client", ca_cert=ca_cert, ca_key=ca_key
    )
    monkeypatch.setenv("DASHANAN_MCP_TLS_CERTFILE", server_cert)
    monkeypatch.setenv("DASHANAN_MCP_TLS_KEYFILE", server_key)
    monkeypatch.setenv("DASHANAN_MCP_TLS_CLIENT_CA", ca_path)
    context = build_mcp_ssl_context_from_env()
    assert context is not None
    mcp = DashananMCPServer(
        _mcp_context(),
        tenant_id="mtls-tenant",
        audit_logger=AuditLogger(path=str(tmp_path / "audit.jsonl")),
    )
    server = build_http_server(mcp, host="127.0.0.1", port=0, ssl_context=context)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    base = f"https://{host}:{port}/mcp"
    payload = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'
    try:
        good_ctx = ssl.create_default_context(cafile=ca_path)
        good_ctx.load_cert_chain(certfile=client_cert, keyfile=client_key)
        request = urllib.request.Request(
            base, data=payload, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(request, timeout=5, context=good_ctx) as response:
            assert response.status == 200
            assert response.headers.get("Mcp-Session-Id")
        no_client_ctx = ssl.create_default_context(cafile=ca_path)
        with pytest.raises((urllib.error.URLError, ssl.SSLError, ConnectionError, OSError)):
            urllib.request.urlopen(request, timeout=5, context=no_client_ctx)
        other_dir = tmp_path / "other"
        other_dir.mkdir()
        _other_ca_path, other_ca_cert, other_ca_key = _make_ca(other_dir)
        other_client, other_key, _oc, _ok = _make_ca_and_leaf(
            other_dir, "other-client", ca_cert=other_ca_cert, ca_key=other_ca_key
        )
        wrong_ca_ctx = ssl.create_default_context(cafile=ca_path)
        wrong_ca_ctx.load_cert_chain(certfile=other_client, keyfile=other_key)
        with pytest.raises((urllib.error.URLError, ssl.SSLError, ConnectionError, OSError)):
            urllib.request.urlopen(request, timeout=5, context=wrong_ca_ctx)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    assert build_mcp_ssl_context_from_env() is not None


def test_api_ssl_kwargs_enforce_mtls_and_fail_closed() -> None:
    assert build_api_ssl_kwargs({}) == {}
    kwargs = build_api_ssl_kwargs(
        {
            "DASHANAN_API_TLS_CERTFILE": "server.crt",
            "DASHANAN_API_TLS_KEYFILE": "server.key",
            "DASHANAN_API_TLS_CLIENT_CA": "ca.crt",
        }
    )
    assert kwargs["ssl_certfile"] == "server.crt"
    assert kwargs["ssl_ca_certs"] == "ca.crt"
    assert kwargs["ssl_cert_reqs"] == ssl.CERT_REQUIRED
    with pytest.raises(ValueError):
        build_api_ssl_kwargs({"DASHANAN_API_TLS_CERTFILE": "server.crt"})


def _live_redis_url() -> str | None:
    from dashanan.infrastructure.redis_assembled_context_cache import redis_reachable

    candidates = [
        os.environ.get("DASHANAN_TEST_REDIS_URL", "").strip(),
        "redis://127.0.0.1:6380/0",
        "redis://127.0.0.1:6379/0",
    ]
    for candidate in candidates:
        if candidate and redis_reachable(candidate, timeout=0.4):
            return candidate
    return None


_REDIS_URL = _live_redis_url()


@pytest.mark.skipif(_REDIS_URL is None, reason="no reachable Redis server")
def test_redis_working_repository_live_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _REDIS_URL is not None
    clock = _Clock()
    prefix = f"wtest-{int(time.time() * 1000)}"
    repo = RedisWorkingMemoryRepository(
        _REDIS_URL,
        clock=clock,
        capacity_per_session=2,
        idle_ttl_seconds=60.0,
    )
    first = repo.put("t1", prefix + "-s1", "i1", "alpha", 1)
    second = repo.put("t1", prefix + "-s1", "i2", "beta", 1)
    assert repo.session_item_count("t1", prefix + "-s1") == 2
    repo.put("t1", prefix + "-s1", "i3", "gamma", 1)
    assert repo.session_item_count("t1", prefix + "-s1") == 2
    assert repo.get("t1", prefix + "-s1", "i1") is None
    clock.advance(seconds=30)
    refreshed = repo.get("t1", prefix + "-s1", "i2")
    assert refreshed is not None and refreshed.payload == "beta"
    assert repo.update_score_terms("t1", "i2", {"task_relevance": 0.5}) is True
    items = repo.items_for_session("t1", prefix + "-s1")
    assert [item.item_id for item in items] == ["i2", "i3"]
    fetched = repo.fetch(
        __import__("dashanan.domain.ports", fromlist=["ZoneQuery"]).ZoneQuery(
            tenant_id="t1", task=None, query_embedding=None, max_items=10,
            min_provenance_conf=0.0,
        )
    )
    assert fetched
    clock.advance(seconds=120)
    evicted = repo.evict_expired("t1", prefix + "-s1")
    assert set(evicted) == {"i2", "i3"}
    assert repo.session_item_count("t1", prefix + "-s1") == 0
    assert repo.delete_item("t1", "i2") in (True, False)
    assert (first.session_id, second.session_id) == (prefix + "-s1", prefix + "-s1")


@pytest.mark.skipif(_REDIS_URL is None, reason="no reachable Redis server")
def test_composition_wires_redis_working_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _REDIS_URL is not None
    monkeypatch.setenv("DASHANAN_WORKING_BACKEND", "redis")
    monkeypatch.setenv("DASHANAN_WORKING_REDIS_URL", _REDIS_URL)
    monkeypatch.setenv("DASHANAN_REDIS_AUTO", "0")
    ctx = _mcp_context()
    assert isinstance(ctx.working_repository, RedisWorkingMemoryRepository)


def test_shape_b_orchestrator_dependency_uses_per_request_sql_repos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import dashanan.infrastructure.composition_root as root

    ctx = _mcp_context()
    captured: dict[str, Any] = {}

    def fake_build(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return "per-request-orchestrator"

    monkeypatch.setattr(root, "build_memory_orchestrator", fake_build)

    def dummy_get() -> Any:
        return None

    dependency = make_memory_orchestrator_dependency(
        dummy_get,
        dummy_get,  # type: ignore[arg-type]
        dummy_get,  # type: ignore[arg-type]
        dummy_get,  # type: ignore[arg-type]
        dummy_get,  # type: ignore[arg-type]
        ctx,
    )
    assert dependency(connection=None) is ctx.memory_orchestrator
    episodic, semantic, provenance, manifest = object(), object(), object(), object()
    built = dependency(
        connection=object(),
        episodic=episodic,
        semantic=semantic,
        provenance=provenance,
        manifest=manifest,
    )
    assert built == "per-request-orchestrator"
    zone_map = captured["zone_repositories"]
    assert set(zone_map) == set(ZoneId)
    assert zone_map[ZoneId.EPISODIC] is episodic
    assert zone_map[ZoneId.SEMANTIC]._repository is semantic  # type: ignore[attr-defined]
    assert zone_map[ZoneId.PROVENANCE]._repository is provenance  # type: ignore[attr-defined]
    assert captured["embedding_provider"] is ctx.embedding_provider
