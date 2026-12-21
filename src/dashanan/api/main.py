"""Uvicorn entry point for the Dashanan FastAPI host (DASH-STORY-023, FR-014).

Run with: `python -m dashanan.api.main` (reads `DASHANAN_API_HOST`/
`DASHANAN_API_PORT`, defaulting to `0.0.0.0:8000` inside a container --
`docker-compose.yml` publishes no port for this host itself, must-not-
deviate item 3: "the FR-014 host application (DASH-STORY-023) is a
separate concern" from that file's own five backing services).
"""

from __future__ import annotations

import os
import ssl
from collections.abc import Mapping
from typing import Any

import uvicorn

from dashanan.api.app import create_app


def build_api_ssl_kwargs(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Return uvicorn TLS/mTLS keyword arguments from environment variables.

    ``DASHANAN_API_TLS_CERTFILE`` and ``DASHANAN_API_TLS_KEYFILE`` enable TLS;
    ``DASHANAN_API_TLS_CLIENT_CA`` additionally requires and verifies client
    certificates (mTLS). Missing one half of the cert/key pair fails closed.
    """
    source = env if env is not None else os.environ
    certfile = source.get("DASHANAN_API_TLS_CERTFILE", "").strip()
    keyfile = source.get("DASHANAN_API_TLS_KEYFILE", "").strip()
    client_ca = source.get("DASHANAN_API_TLS_CLIENT_CA", "").strip()
    if not certfile and not keyfile and not client_ca:
        return {}
    if not certfile or not keyfile:
        raise ValueError(
            "DASHANAN_API_TLS_CERTFILE and DASHANAN_API_TLS_KEYFILE must both be set"
        )
    kwargs: dict[str, Any] = {"ssl_certfile": certfile, "ssl_keyfile": keyfile}
    if client_ca:
        kwargs["ssl_ca_certs"] = client_ca
        kwargs["ssl_cert_reqs"] = ssl.CERT_REQUIRED
    return kwargs


def main() -> None:
    """Build and serve the app. Fails closed via `create_app`'s own startup checks."""
    from dashanan.infrastructure.structured_logging import configure_structured_logging

    configure_structured_logging()
    host = os.environ.get("DASHANAN_API_HOST", "0.0.0.0")
    port = int(os.environ.get("DASHANAN_API_PORT", "8000"))
    uvicorn.run(create_app(), host=host, port=port, **build_api_ssl_kwargs())


if __name__ == "__main__":
    main()
