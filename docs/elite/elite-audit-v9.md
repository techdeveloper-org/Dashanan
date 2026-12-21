# Elite prompt audit v9 (2026-12-21, v0.4.13 -> v0.4.14)

Round closing the remaining "platform/scope facts" noted in `elite-audit-v8.md`. Each item is
now implemented in code and verified by an executable test, with no assumed proxy or manual
configuration.

## Closed in v0.4.14

| Note (v0.4.13) | Implementation | Verification |
|:--|:--|:--|
| mTLS termination assumed at a reverse proxy | In-process TLS/mTLS for MCP Streamable HTTP (`DASHANAN_MCP_TLS_CERTFILE`, `DASHANAN_MCP_TLS_KEYFILE`, optional `DASHANAN_MCP_TLS_CLIENT_CA` -> `ssl.CERT_REQUIRED`, TLS >= 1.2) and API uvicorn TLS/mTLS keyword builder (`DASHANAN_API_TLS_CERTFILE`, `DASHANAN_API_TLS_KEYFILE`, `DASHANAN_API_TLS_CLIENT_CA`, missing cert/key pair fails closed) | Real TLS handshake test with generated CA/server/client certs: valid client cert gets HTTP 200; no client cert fails; client cert signed by a different CA fails. API kwargs test verifies `ssl_cert_reqs=CERT_REQUIRED` and fail-closed on half-configured env |
| Redis working store (Shape B Zone 1) absent | `RedisWorkingMemoryRepository`: per-tenant/session Redis hash + sorted-set LRU/idle-TTL scoreboard, 200-item default capacity, session registry set, JSON `WorkingItem`, all Zone 1 methods (`put/get/delete/items_for_session/update_score_terms/sessions/evict_expired/session_item_count/fetch`); builtin RESP client (no redis-py required); composition wired by `DASHANAN_WORKING_BACKEND=redis` + `DASHANAN_WORKING_REDIS_URL`/`DASHANAN_REDIS_URL` | Live Redis test against reachable Redis (works on both Redis 3.0 legacy and Redis 7): capacity eviction, idle refresh, score-term persistence, fetch, expiry sweep; composition test asserts `RedisWorkingMemoryRepository` |
| S3 object store (Shape B Zone 8) absent | `S3ObjectStore`: path-style S3 REST with AWS SigV4, `ensure_bucket`, idempotent content-addressed `put_if_absent`, single ranged GET `get_range` (half-open `ByteRange` mapped to inclusive HTTP `Range`), `delete` with absent-False semantics, typed unavailable/store-port errors; composition wired by `DASHANAN_OBJECT_STORE_BACKEND=s3` + standard `DASHANAN_S3_*` settings | Live MinIO container test: bucket create, put + repeat put idempotent, ranged slices, delete true/false, missing-blob error, composition wiring (S3ObjectStore is `AppContext.zone8_object_store`) |
| Per-request SQL zone orchestration (Shape B) | SQL read paths added: `SqlSemanticRepository.fetch`, `SqlProvenanceRepository.fetch`, `SqlManifestRepository.list_by_tenant/tenants`; `ConflictAwareSemanticRepository.fetch` delegates; new `make_memory_orchestrator_dependency` builds a per-request orchestrator from the request's pooled SQL repositories (episodic/semantic/provenance/manifest+object-store consolidation) while sharing working/procedural/entity/retrieval; `POST /context/assemble`, `GET /context/assemble`, `POST /memory/search` consume it via `Depends(get_memory_orchestrator)`; Shape A path still uses `ctx.memory_orchestrator` when no connection | Unit test captures all 8 zone repositories passed to the builder; live Postgres compose test writes an episodic item via `/memory/write` then assembles it through `/context/assemble` with `degraded=false` (SQL fetch path) |
| hnswlib platform fact | Remains an optional compiled accelerator; the pure-Python HNSW implementation is first-class, parity-tested and selected automatically, with installer cross-platform tag simulation tests; no platform is assumed to have a compiled wheel | `tests/test_hnsw_optional.py` 13 passed |

## Verification

- Full suite with Docker Desktop (Postgres compose stack, live Qdrant/OpenSearch, live MinIO
  S3, live Redis 7) and in-process mTLS tests: **2164 passed, 0 skipped, 0 failed** in
  359.71 s (1 warning: pytest assertion-rewrite notice for `tests.integration.conftest_sprint2`).
- Specific live proofs in that run:
  - mTLS handshake with generated CA/server/client certificates (valid 200; missing client
    cert fails; wrong-CA client cert fails): 2 tests passed.
  - Redis working store parity + composition: live Redis tests passed.
  - S3 object store against real MinIO container: 2 tests passed.
  - Shape B Postgres per-request SQL orchestrator assemble: live compose test passed
    (39.22 s standalone).
  - Qdrant/OpenSearch live adapters remained green in the same run.
- Ruff clean; mypy strict clean across **130 source files**.
