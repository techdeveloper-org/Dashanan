"""S3-compatible ObjectStorePort adapter (Shape B Zone 8, AWS SigV4, stdlib only).

Implements ``put_if_absent``, ``get_range`` and ``delete`` against an
S3-compatible endpoint (MinIO/AWS) using path-style URLs and AWS Signature
Version 4. Content-addressing means repeated PUTs of the same blob id carry
identical bytes, so an idempotent overwrite satisfies the write-once contract.
Ranged reads issue exactly one HTTP GET with a ``Range`` header.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import hmac
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from dashanan.application.zone8_consolidation_store import (
    Zone8ObjectStoreUnavailableError,
    Zone8StorePortError,
)
from dashanan.domain.consolidated_blob import ByteRange


class S3ObjectStore:
    """``ObjectStorePort`` backed by an S3-compatible HTTP endpoint."""

    def __init__(
        self,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        *,
        region: str = "us-east-1",
        timeout_seconds: float = 10.0,
    ) -> None:
        """Configure endpoint, credentials, bucket and timeout."""
        if not endpoint_url.strip():
            raise ValueError("S3 endpoint_url must not be blank")
        if not access_key.strip() or not secret_key:
            raise ValueError("S3 credentials must not be blank")
        if not bucket.strip():
            raise ValueError("S3 bucket must not be blank")
        parsed = urllib.parse.urlparse(endpoint_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("S3 endpoint_url must be an http(s) URL")
        self._endpoint = endpoint_url.rstrip("/")
        self._host = parsed.netloc
        self._access_key = access_key
        self._secret_key = secret_key
        self._bucket = bucket
        self._region = region
        self._timeout = timeout_seconds

    @classmethod
    def from_settings(cls, settings: Any, **kwargs: Any) -> S3ObjectStore:
        """Build from ``S3Settings``."""
        return cls(
            settings.endpoint_url,
            settings.access_key,
            settings.secret_key,
            settings.bucket,
            **kwargs,
        )

    @staticmethod
    def _sign(key: bytes, message: str) -> bytes:
        return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()

    def _headers(self, method: str, path: str, payload: bytes, extra: dict[str, str]) -> dict[str, str]:
        now = _dt.datetime.now(_dt.UTC)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(payload).hexdigest()
        headers = {
            "host": self._host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
            **{k.lower(): v for k, v in extra.items()},
        }
        signed_names = ";".join(sorted(headers))
        canonical_headers = "".join(f"{name}:{headers[name]}\n" for name in sorted(headers))
        canonical_uri = urllib.parse.quote(path, safe="/-_.~")
        canonical_request = (
            f"{method}\n{canonical_uri}\n\n{canonical_headers}\n{signed_names}\n{payload_hash}"
        )
        scope = f"{date_stamp}/{self._region}/s3/aws4_request"
        string_to_sign = (
            "AWS4-HMAC-SHA256\n"
            f"{amz_date}\n{scope}\n"
            f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
        )
        signing_key = self._sign(
            self._sign(self._sign(self._sign(
                ("AWS4" + self._secret_key).encode("utf-8"), date_stamp
            ), self._region), "s3"), "aws4_request"
        )
        signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        authorization = (
            f"AWS4-HMAC-SHA256 Credential={self._access_key}/{scope}, "
            f"SignedHeaders={signed_names}, Signature={signature}"
        )
        result = {k: v for k, v in headers.items() if k != "host"}
        result["Host"] = self._host
        result["Authorization"] = authorization
        return result

    def _request(
        self,
        method: str,
        key: str = "",
        payload: bytes = b"",
        *,
        headers: dict[str, str] | None = None,
        allow_status: tuple[int, ...] = (),
    ) -> tuple[int, bytes]:
        path = f"/{self._bucket}" + (f"/{key}" if key else "")
        request_headers = self._headers(method, path, payload, headers or {})
        request = urllib.request.Request(
            self._endpoint + path,
            data=payload if method in ("PUT", "POST") else None,
            headers=request_headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            if exc.code in allow_status:
                with contextlib.suppress(Exception):
                    exc.read()
                return exc.code, b""
            if exc.code >= 500:
                raise Zone8ObjectStoreUnavailableError(
                    f"S3 {method} {path} failed with HTTP {exc.code}"
                ) from exc
            raise Zone8StorePortError(f"S3 {method} {path} failed with HTTP {exc.code}") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise Zone8ObjectStoreUnavailableError(
                f"S3 {method} {path} unavailable: {exc}"
            ) from exc

    def ensure_bucket(self) -> None:
        """Create the configured bucket when it does not yet exist."""
        status, _body = self._request("HEAD", allow_status=(200, 404, 403))
        if status == 200:
            return
        self._request("PUT", allow_status=(200, 409))

    def put_if_absent(self, blob_id: str, payload: bytes) -> None:
        """Store content-addressed bytes without overwriting an existing blob."""
        if not blob_id.strip() or "/" in blob_id or "\\" in blob_id or ".." in blob_id:
            raise ValueError(f"invalid blob_id {blob_id!r}")
        head_status, _head = self._request("HEAD", blob_id, allow_status=(200, 404))
        if head_status == 200:
            return
        self._request(
            "PUT",
            blob_id,
            payload,
            headers={"If-None-Match": "*"},
            allow_status=(200, 201, 204, 412),
        )

    def is_available(self) -> bool:
        """Return True when the configured bucket answers HEAD successfully."""
        try:
            status, _body = self._request("HEAD", allow_status=(200, 403, 404))
        except (Zone8ObjectStoreUnavailableError, Zone8StorePortError):
            return False
        return status == 200

    def get_range(self, blob_id: str, byte_range: ByteRange) -> bytes:
        """Issue one ranged GET and return exactly the requested slice."""
        if not blob_id.strip():
            raise ValueError("blob_id must not be blank")
        end = byte_range.end - 1
        status, body = self._request(
            "GET",
            blob_id,
            headers={"Range": f"bytes={byte_range.start}-{end}"},
            allow_status=(404, 416),
        )
        if status == 404:
            raise Zone8StorePortError(f"S3 object store has no blob '{blob_id}'")
        if status == 416:
            raise Zone8StorePortError(f"S3 ranged GET out of bounds for blob '{blob_id}'")
        if status not in (200, 206) or len(body) < byte_range.length():
            raise Zone8StorePortError(
                f"S3 ranged GET for blob '{blob_id}' returned incomplete data"
            )
        return body[: byte_range.length()]

    def delete(self, blob_id: str) -> bool:
        """Delete one object; return False when it was already absent."""
        if not blob_id.strip():
            raise ValueError("blob_id must not be blank")
        head_status, _head = self._request("HEAD", blob_id, allow_status=(200, 404))
        if head_status == 404:
            return False
        status, _body = self._request("DELETE", blob_id, allow_status=(200, 204, 404))
        return status != 404
