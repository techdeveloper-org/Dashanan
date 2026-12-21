"""Live Shape B S3 object-store tests against a real MinIO container."""

from __future__ import annotations

import secrets
import shutil
import socket
import subprocess
import time
import urllib.request
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from dashanan.api.composition import build_app_context
from dashanan.application.zone8_consolidation_store import Zone8StorePortError
from dashanan.domain.consolidated_blob import ByteRange
from dashanan.infrastructure.s3_object_store import S3ObjectStore

_JWT_KEY = bytes(range(32))
_TENANT_CREDENTIAL_KEY = bytes(range(32, 64))


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _docker_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True, timeout=15, check=False).returncode == 0


@pytest.fixture(scope="module")
def minio_server() -> Iterator[dict[str, Any]]:
    if not _docker_ready():
        pytest.skip("Docker daemon unavailable; live MinIO test skipped")
    port = _free_port()
    name = f"dash-v7-minio-{uuid.uuid4().hex[:8]}"
    access_key = f"s3access{uuid.uuid4().hex[:8]}"
    secret_key = secrets.token_urlsafe(24)
    subprocess.run(
        [
            "docker", "run", "-d", "--rm", "--name", name,
            "-p", f"127.0.0.1:{port}:9000",
            "-e", f"MINIO_ROOT_USER={access_key}",
            "-e", f"MINIO_ROOT_PASSWORD={secret_key}",
            "quay.io/minio/minio:RELEASE.2024-10-13T13-34-11Z",
            "server", "/data",
        ],
        check=True, capture_output=True, timeout=60,
    )
    endpoint = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 60.0
        healthy = False
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(endpoint + "/minio/health/live", timeout=2) as response:
                    if response.status == 200:
                        healthy = True
                        break
            except Exception:  # noqa: BLE001 -- readiness poll
                time.sleep(1.0)
        if not healthy:
            pytest.fail("MinIO container did not become healthy")
        yield {
            "endpoint": endpoint,
            "access_key": access_key,
            "secret_key": secret_key,
            "bucket": "dashanan-test-bucket",
        }
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30, check=False)


def test_live_s3_object_store_put_range_delete_and_errors(minio_server: dict[str, Any]) -> None:
    store = S3ObjectStore(
        endpoint_url=minio_server["endpoint"],
        access_key=minio_server["access_key"],
        secret_key=minio_server["secret_key"],
        bucket=minio_server["bucket"],
    )
    store.ensure_bucket()
    blob_id = uuid.uuid4().hex + uuid.uuid4().hex
    payload = b"0123456789abcdefghijklmnopqrstuvwxyz"
    store.put_if_absent(blob_id, payload)
    store.put_if_absent(blob_id, payload)
    store.put_if_absent(blob_id, b"different-bytes-must-not-overwrite")
    assert store.get_range(blob_id, ByteRange(start=0, end=len(payload))) == payload
    assert store.get_range(blob_id, ByteRange(start=5, end=15)) == payload[5:15]
    assert store.get_range(blob_id, ByteRange(start=0, end=1)) == b"0"
    assert store.delete(blob_id) is True
    assert store.delete(blob_id) is False
    with pytest.raises(Zone8StorePortError):
        store.get_range(blob_id, ByteRange(start=0, end=4))


def test_composition_wires_s3_object_store(
    monkeypatch: pytest.MonkeyPatch, minio_server: dict[str, Any]
) -> None:
    monkeypatch.setenv("DASHANAN_OBJECT_STORE_BACKEND", "s3")
    monkeypatch.setenv("DASHANAN_S3_ENDPOINT_URL", minio_server["endpoint"])
    monkeypatch.setenv("DASHANAN_S3_ACCESS_KEY", minio_server["access_key"])
    monkeypatch.setenv("DASHANAN_S3_SECRET_KEY", minio_server["secret_key"])
    monkeypatch.setenv("DASHANAN_S3_BUCKET", minio_server["bucket"])
    monkeypatch.setenv("DASHANAN_REDIS_AUTO", "0")
    ctx = build_app_context(
        tenant_credential_signing_key=_TENANT_CREDENTIAL_KEY,
        jwt_signing_key=_JWT_KEY,
        postgres_pool=None,
        embedding_provider=None,
    )
    assert isinstance(ctx.zone8_object_store, S3ObjectStore)
    blob_id = uuid.uuid4().hex
    ctx.zone8_object_store.put_if_absent(blob_id, b"composition wired")
    assert ctx.zone8_object_store.get_range(blob_id, ByteRange(start=0, end=5)) == b"compo"
