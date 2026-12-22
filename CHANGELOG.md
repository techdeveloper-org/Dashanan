# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.4.19] - 2026-12-22

### End-to-end verification pass: every gate green (12 defects fixed, 16 gaps closed)

**Fixes**
- Redis reachability on Windows: `_MiniRedisClient` prefers IPv4 and the `redis_reachable`
  probe TTL is 10 s (was 500 ms); a healthy, authenticated compose Redis is no longer
  reported unreachable (`tests/test_redis_l2_cache.py` 5 failed -> 11 passed).
- API idempotency contract: `IdempotencyStore` binds `(tenant, Idempotency-Key)` to a
  canonical body hash for 24 h — a verbatim resend replays the original receipt, a
  different body returns **409 IDEMPOTENCY_CONFLICT** on `POST /memory/write` and
  `POST /memory/write:batch`.
- `POST /memory/search`: a well-formed cursor whose snapshot no longer resolves returns
  **410 STALE_CURSOR** (was 400); `GET /context/assemble`: a blank `q` returns 400 instead
  of an unhandled 500.
- `PUT /config/scoring` enforces FR-012 (promote > compress > archive) and AC-020
  (weights in [0,1] summing to 1) with 422 on a broken payload.
- openapi.yaml reconciled with the host: removed 5 unproducible statuses, added
  `/metrics` 401/403 and `POST /items:batchGet` 422; `tests/test_openapi_spec_drift.py`
  guards both directions.
- Architecture: the `application <-> infrastructure` package cycle was broken (annotation-only
  imports moved under `TYPE_CHECKING`); ADR-004/ADR-019 deferred transports ratified by
  `docs/adr/ADR-004-019-rest-gateway-only-amendment.md` (ADR drift 0/21).
- Supply chain: pyjwt floor `>=2.15` (clears 15 advisories), dev pygments `>=2.20`
  (clears 2), SBOM regenerated from the real closure (0 -> 22 components), bandit config
  with reviewed skips, stdlib secret scanner.

**Testing & gates**
- 24 new test modules: API contract (negative + success/boundary, C_api 114/114 = 1.000),
  spec-drift guard, AC-matrix completeness (23/23), D.1.5 independent value oracles,
  F.3 active security probes (18), chaos fault injection (6), MCP stdio e2e, MCP
  multi-tenant HTTP, adapter fault matrix, architecture fitness, mutation-killing
  boundaries, operations SLO ratification, offline-demo stub runner.
- Coverage 89.85 % -> **95.12 %** (9956/10467); mutation score **97 %** (35/36);
  2411 unit/functional + 177 integration + 15 compose-infra tests green, 0 skipped.
- Reliability score RS = **0.9876** (a=1.000, b=1.000, c=1.000, d=0.9512); security verdict
  **APPROVED** (Critical/High/Medium/Low/Info = 0); production readiness **GO (Tier 1)**.
- CI: 7 jobs — test (coverage >= 95 % gate), dependency-audit, lint, sast (bandit),
  secret-scan, sbom freshness, mutation-smoke — plus 180-day evidence artefact retention.
- `docs/operations/slo.json` v1.0 RATIFIED (SLIs, error budgets, burn-rate alerts, DR
  table, on-call ladder); `docs/testing/` holds the full report set and the 28-agent ledger.

## [0.4.18] - 2026-12-21

### Audit v13 fixes

- Fail-closed MCP HTTP startup: non-loopback `DASHANAN_MCP_HOST` and `DASHANAN_MCP_TENANTS`
  now refuse to start without `DASHANAN_MCP_REQUIRE_AUTH=1`; loopback single-tenant local
  defaults unchanged; tests cover both refusals and allowed auth paths.
- Added explicit SQLite WAL replay test: write with live uncheckpointed WAL, copy DB+WAL,
  reopen and verify row survives replay.
- Tests: `tests/test_audit_v13_fixes.py` (4 tests); stabilized flaky `42` substring assertion in
  MCP forget test.
- Full suite with Docker + live Postgres/Qdrant/OpenSearch/MinIO/Redis: **2182 passed,
  0 skipped, 0 failed** in 455.14 s. Version 0.4.18.

## [0.4.17] - 2026-12-21

### Audit v12 fixes

- MCP `handle()` now writes hashed-actor audit entries for every protocol path (initialize,
  notifications, ping, tools/list, resources/list, resources/read, pre-init rejections,
  unknown methods, protocol/internal errors, and tools/call protocol errors), not only
  successful stdio tool calls.
- Automatic Zone 6 model-change rebuild: `zone6_needs_model_rebuild()` detects stale
  `model_id` entries and `create_app` queues an incremental full rebuild from owning source
  zones through `BackgroundJobRunner` at startup (no manual reindex needed after model swap).
- Tests: `tests/test_audit_v12_fixes.py` (2 tests: MCP audit coverage, automatic startup
  rebuild with persisted SQLite Zone 6 cache).
- Full suite with Docker + live Postgres/Qdrant/OpenSearch/MinIO/Redis: **2178 passed,
  0 skipped, 0 failed** in 502.60 s. Version 0.4.17.

## [0.4.16] - 2026-12-21

### Audit v11 fixes

- `/zones` and `/zones/{zone}` now return real per-zone item counts (all 8 zones, Shape A
  stores or per-request Shape B SQL repositories), capacity utilization, and real adapter
  health (including Shape A healthy status and object-store check for consolidation).
- `forceZoneSweep` now runs real background jobs: working eviction+promotion, episodic
  rotation sweep+fast-track+backstop, Zone 6 index maintenance, provenance outbox relay,
  integrity read sweep for remaining zones; failures surface on `/jobs/{id}`.
- `HnswVectorIndex.search` enforces AC-023 deterministic tie-break (distance, newest
  updated_at, lowest item_id) for both hnswlib and pure-Python HNSW backends.
- Added root `.mcp.json` Claude Code registration file; MCP docs updated; test validates the
  config and performs a real stdio initialize handshake.
- Tests: `tests/test_audit_v11_fixes.py` (5 tests including both HNSW backends).
- Full suite with Docker + live Postgres/Qdrant/OpenSearch/MinIO/Redis: **2176 passed,
  0 skipped, 0 failed** in 315.07 s. Version 0.4.16.

## [0.4.15] - 2026-12-21

### Audit v10 fixes

- `/readyz` probes real adapter state: Hybrid index `is_available()` (Qdrant/OpenSearch),
  Redis working `is_available()` (PING), S3 `is_available()` (bucket HEAD), LocalObjectStore
  directory check, and consolidation object-store health; returns 503 when an adapter is down.
- `S3ObjectStore.put_if_absent` checks HEAD and uses `If-None-Match: *` so an existing blob is
  never overwritten; unsafe blob ids rejected; live MinIO test covers differing bytes.
- `ContextAssemblyRequest` enforces token_budget in `1..262144` at the domain boundary.
- Structured JSON logging (`JsonLogFormatter`, `configure_structured_logging`,
  `DASHANAN_LOG_FORMAT`, `DASHANAN_LOG_LEVEL`) installed by API and MCP entry points.
- Layering AST fitness test extended to all layer dependency directions (domain/application/
  infrastructure/api/mcp); HLD implementation-status line synced.
- Full suite with Docker + live Postgres/Qdrant/OpenSearch/MinIO/Redis: **2171 passed,
  0 skipped, 0 failed** in 336.18 s.
- Tests: `tests/test_audit_v10_fixes.py` (6 tests), extended `test_layering_fitness.py`,
  extended live MinIO overwrite test. Version 0.4.15.

## [0.4.14] - 2026-12-21

### Remaining platform/scope facts closed (no assumed proxy/config)

- In-process TLS/mTLS for MCP Streamable HTTP (`DASHANAN_MCP_TLS_CERTFILE/KEYFILE/CLIENT_CA`)
  and API uvicorn TLS/mTLS kwargs (`DASHANAN_API_TLS_*`), with fail-closed cert/key checks;
  live generated-certificate handshake tests (valid client cert 200, missing cert fails,
  wrong-CA cert fails).
- Shape B Zone 1 `RedisWorkingMemoryRepository` (hashes + sorted-set LRU/idle TTL, capacity,
  session registry, builtin RESP client, all Zone 1 methods) wired via
  `DASHANAN_WORKING_BACKEND=redis`; live Redis parity test (works on Redis 3 legacy and 7).
- Shape B Zone 8 `S3ObjectStore` (SigV4 path-style S3 REST, ensure_bucket, idempotent put,
  single ranged GET, delete absent-False, typed errors) wired via
  `DASHANAN_OBJECT_STORE_BACKEND=s3`; live MinIO test passes.
- Shape B per-request SQL orchestrator: `SqlSemanticRepository.fetch`,
  `SqlProvenanceRepository.fetch`, `SqlManifestRepository.list_by_tenant/tenants`,
  `ConflictAwareSemanticRepository.fetch`, `make_memory_orchestrator_dependency` wired into
  assemble/search routes; live Postgres compose test writes + assembles through SQL zones.
- Tests: `tests/test_audit_v7_boundary.py` (5 tests, including live mTLS + Redis+Shape B
  wiring), `tests/integration/test_shape_b_s3_object_store.py` (2 live MinIO tests), new live
  Postgres assemble test in `test_api_real_postgres_e2e_dash028_qa.py`.
- Full suite with Docker + live Postgres/Qdrant/OpenSearch/MinIO/Redis: **2164 passed,
  0 skipped, 0 failed** in 359.71 s. Version 0.4.14.

## [0.4.13] - 2026-12-21

### Audit v7 residual notes closed

- Live MCP e2e via intel-arc verified: `scripts/e2e_offline_demo.py` remembered, recalled and
  answered through `memory_ask` (`'The launch code is Cobalt.'`, `E2E_OK`).
- Shape B Zone 6 adapters: `QdrantVectorIndex` (per-tenant physical collections, UUID point
  ids, payload metadata, circuit breaker, get_entry/is_available) and
  `OpenSearchLexicalIndex` (per-tenant physical indices, BM25 k1=1.5/b=0.75 mapping, basic
  auth, TLS verify flag, breaker); wired via `DASHANAN_VECTOR_BACKEND=qdrant` and
  `DASHANAN_LEXICAL_BACKEND=opensearch`; live tested against Docker Qdrant/OpenSearch.
- MCP HTTP bearer JWT authentication (`DASHANAN_MCP_REQUIRE_AUTH=1`, `DASHANAN_MCP_REQUIRED_SCOPE`
  default `mcp:access`) with token-derived tenant, 401 missing/wrong-scope/expired, 403
  tenant/session mismatch and DELETE protections.
- Zone 6 reversible item-id encoding (`__z6_` + base64url) for deterministic ids containing
  colons: `index_source_item` path, decode on fetch/catalog, encode on vector/model/delete,
  SQLite cache; direct `index_item` keeps rejecting invalid ids (P1 regression preserved).
- Per-tenant sharded `RLock`s in `InMemoryVectorIndex` and `InMemoryLexicalIndex`.
- Simulated manylinux/macOS hnswlib wheel tag tests.
- Tests: `tests/test_audit_v7_followup.py` (5 tests), `tests/test_shape_b_zone6_adapters.py`
  (5 unit tests), `tests/integration/test_shape_b_zone6_adapters.py` (3 live Docker tests),
  `tests/test_hnsw_optional.py` (+1 cross-platform test).
- Full suite with Docker + live Qdrant/OpenSearch + Redis: **2156 passed, 0 skipped,
  0 failed** in 367.06 s. Version 0.4.13.

## [0.4.12] - 2026-12-21

### Audit v7 gaps closed

- Zone 6 projection rebuild from owning zones (`application/zone6_projection.py`) used by
  `reindexZone` (forced) and lifecycle index maintenance (incremental model/text/drop/backfill);
  tenant discovery added to semantic/procedural/entity/manifest/consolidation repositories.
- SQLite derived Zone 6 cache (`SqliteHybridRetrievalIndexRepository`, `vector_index` table)
  reloaded on startup when `DASHANAN_SHAPE_A_DB` is configured; Zone 6 remains rebuildable
  from source zones when the cache is empty.
- Streamable HTTP transport now keeps per-client sessions bound to a tenant and handler;
  `DASHANAN_MCP_TENANTS` + optional `X-Dashanan-Tenant` header enable shared multi-tenant local
  serving with cross-tenant mismatch / unknown tenant 403 and per-session DELETE.
- MCP idempotency persistence uses an exclusive lock file, re-reads and merges existing keys,
  writes a unique temp file and atomically replaces; concurrent instances no longer lose keys.
- `scripts/e2e_offline_demo.py` answers through MCP `memory_ask` with `DASHANAN_CHAT_URL`.
- Added console scripts `dashanan-mcp` and `dashanan-api`; MCP docs updated.
- Full suite with Docker + Redis live: **2142 passed, 0 skipped, 0 failed** in 349.66 s.
- Tests: `tests/test_audit_v7_fixes.py` (6 tests). Version 0.4.12.

## [0.4.11] - 2026-12-21

### Residual v5 partials closed

- MCP `memory_ask` tool: recalls memory and asks the configured chat provider
  (`DASHANAN_CHAT_URL`, falling back to `DASHANAN_EMBEDDING_URL`; model via
  `DASHANAN_CHAT_MODEL`) with residency gate, prompt-injection framing and business errors;
  `AppContext.chat_provider` wired by composition.
- `memory/search` cursor pagination now uses immutable TTL snapshots (`SearchSnapshotStore`,
  default TTL 120s, max 64, configurable via `DASHANAN_SEARCH_SNAPSHOT_TTL_SECONDS` /
  `DASHANAN_SEARCH_SNAPSHOT_MAX`, max assembled `DASHANAN_SEARCH_MAX_ITEMS` default 10000):
  concurrent writes between pages cannot duplicate or skip items, expired/unknown cursors
  return 400.
- `reindexZone` runs asynchronously via `BackgroundJobRunner` (daemon worker, queued ->
  running -> succeeded/failed); `GET /jobs/{id}` includes error detail for failed jobs;
  lifespan shuts the runner down.
- `scripts/install_hnswlib.py`: fixed wheel tag matching for normalized platform tags
  (win_amd64 etc.), added manylinux/musllinux/macosx/any matching, `HNSWLIB_WHEEL_DIR`
  override, and `--status` JSON output; docs/elite/hnswlib-install.md platform matrix.
- `tests/test_residual_fixes_v6.py` (9 tests), 3 installer tests in `test_hnsw_optional.py`, and updated MCP expectations (5 tools).
- Full suite with Docker + Redis live: **2136 passed, 0 skipped, 0 failed** in 334.97 s.
- Version 0.4.11.

## [0.4.10] - 2026-12-21

### Audit v5 gaps closed

- Assemble/search items now return real Zone 7 provenance, stored score terms and lifecycle
  state from the owning zone stores.
- Embedding provider failure during assembly sets `degraded=true`, reports
  `6-retrieval-index` unavailable, skips L2 caching and still returns lexical results.
- Zone 4 procedural and Zone 5 entity memory now persist to SQLite when `DASHANAN_SHAPE_A_DB`
  is configured (procedures, execution counts, attributes, aliases).
- Fast-track and backstop lifecycle jobs transition `Active -> Compressed -> Archived` and
  record a compression generation (AC-012).
- `listZoneItems` implemented with item-id keyset cursors; `reindexZone` rebuilds Zone 6 with
  the current provider model, drops archived/orphaned entries and enforces the residency gate;
  `searchMemory` supports base64url offset cursors and reports `retrieval_mode`.
- In-memory vector index and hybrid retrieval repository are lock-guarded for concurrent
  API/worker access.
- New `ArcChatClient` for intel-arc `/v1/chat/completions` with local-endpoint check,
  residency gate and typed `ArcChatError`.
- Tests: `tests/test_audit_v5_fixes.py` (15 tests). Version 0.4.10.

## [0.4.9] - 2026-12-21

### Platform/dependency constraints eased

- **f_cap telemetry configurable**: `DASHANAN_F_CAP_TELEMETRY_MIN_SAMPLE` (default 30, >= 1)
  and `DASHANAN_F_CAP_TELEMETRY_CACHE_SECONDS` (default 30); small read samples can drive the
  adaptive f_cap when configured.
- **Redis L2 auto-detection on by default** with a real SET/GET round-trip probe (rejects
  password-protected servers that answer PING but reject commands); `DASHANAN_REDIS_AUTO=0`
  disables; `tests/conftest.py` opts unit tests out for determinism; builtin RESP client still
  removes the redis-py requirement.
- **hnswlib offline install**: vendored upstream `hnswlib-0.8.0-cp313-cp313-win_amd64.whl`
  under `vendor/wheels/`, plus `scripts/install_hnswlib.py` / `.ps1` (vendored wheel ->
  source build -> pure-Python fallback message); wheel presence tested.
- **Erasure attribution contract**: `provenance.subject_id` carries an OpenAPI description as
  the attribution link; test asserts unlinked rows are never erased by a subject cascade.
- **MCP HTTP early rejections drain the request body** (403 origin / 406 Accept / 404 path) so
  Windows clients read the error response instead of hitting a connection-reset race.
- Version 0.4.9.
- **Full suite (Docker + Redis 7): 2109 passed, 0 skipped, 0 failed** in 441.79 s; mypy
  strict 0 issues (121 files); ruff clean.

## [0.4.8] - 2026-12-20

### Residual audit-v4 partials closed

- **TaskRelevance/UserAffinity real cosines**: `SessionEmbeddingStore` (running session-embedding
  means, SQLite-persisted) + `MemoryOrchestrator._persist_query_terms` store the raw
  adapter-calibrated cosine (OAQ-5, never RRF rank) and session-affinity cosine on assembled
  items via repository `update_score_terms`; rotation scoring and `score:explain` consume the
  persisted terms.
- **NumPy SoA**: float32 cache matrix is column-major (`order="F"`), each coordinate contiguous
  across vectors; layout asserted in tests.
- **Budget assertions**: HLD 12E median budgets asserted in tests (vector search < 20 ms at
  n=1000; lexical assemble < 150 ms).
- **MCP idempotency default path**: derived next to `DASHANAN_SHAPE_A_DB` when no explicit file
  env is set; replay across restarts tested.
- **Read rate limiting**: `DASHANAN_READ_RATE_CAPACITY` / `..._REFILL_PER_SECOND` (600 / 20)
  on `context:read` routes returning 429 + Retry-After; write bucket unchanged.
- **OWASP API Top 10**: one explicit test per category in `tests/test_owasp_api_top10.py` plus
  `SecurityHeadersMiddleware` (nosniff, DENY, no-referrer, no-store).
- **Erasure attribution**: `entity_refs` subject roles (including offline Zone 3/5 writes) and
  MCP `memory_remember.subject_id` feed the offline erasure cascade.
- Version 0.4.8.
- **Full suite (Docker + Redis 7): 2105 passed, 0 skipped, 0 failed** in 419.12 s; mypy
  strict 0 issues (121 files); ruff clean.

## [0.4.7] - 2026-12-20

### Elite audit v4 fixes

- **Offline Shape A DPDP erasure cascade (AC-013)**: `DELETE /tenants/{tenant}/subjects/{subject}`
  works without Postgres via `ShapeASubjectErasureService`; erases subject-linked working,
  episodic, procedural, semantic edges/facts, entity attributes, Zone 6 index, Zone 8 manifest
  rows/blobs, archive key (crypto-shred) and Zone 8 subject index, and the subject mapping;
  provenance chain stays intact. `provenance.subject_id` on writes feeds a persistent (SQLite
  when `DASHANAN_SHAPE_A_DB` is set) subject->item index. New repo delete methods: semantic
  facts by scope, manifest rows, procedural by hash, object store blob, Zone 8 subject index
  removal.
- **MCP Streamable HTTP compliance**: loopback-only `Origin` (403 otherwise), `Accept`
  validation (406), issued `Mcp-Session-Id` required for non-initialize requests (400 missing,
  404 unknown), `DELETE /mcp` session termination, JSON-RPC batch arrays (empty batch 400).
- **Standalone metrics sharing**: `build_app_context` creates the `MetricsRegistry`; `create_app`
  reuses it so MCP servers and the API share counters.
- **Docs sync**: README status and HLD implementation-status line updated to v0.4.7; audit v4
  (`docs/elite/elite-audit-v4.md`) records the findings, fixes and residual partials.
- Version 0.4.7.
- **Full suite (Docker + Redis 7): 2081 passed, 0 skipped, 0 failed** in 469.66 s; mypy
  strict 0 issues (120 files); ruff clean.

## [0.4.6] - 2026-12-20

### Residual notes closed

- **Adaptive f_cap (HLD OAQ-20)**: runtime resolves explicit > operator zone-config
  (`f_cap_configured`) > telemetry (>= 30 observed episodes with at least one read,
  `max(1, ceil(p95))`, 30 s cache) > default 100, and reports the source via
  `f_cap_resolution`.
- **Redis L2 without redis-py**: builtin zero-dependency RESP2 client fallback (GET/SET PX/
  SCAN/PING, AUTH/SELECT) and local Redis auto-detection (opt-in `DASHANAN_REDIS_AUTO=1`,
  `redis://127.0.0.1:6379/0`, override `DASHANAN_REDIS_AUTO_URL`) with in-process fallback;
  verified against Redis 7 with both clients.
- **Upstream hnswlib 0.8.0**: built from source with MSVC 2019 Build Tools; provider is now
  `hnswlib` 0.8.0 (compiled `.pyd`), `[hnsw]` extra pinned to `hnswlib>=0.8.0`, chroma fork
  removed; pure-Python HNSW fallback retained.
- Version 0.4.6; audit v3 follow-up + production readiness updated.
- **Full suite (Docker + Redis 7): 2071 passed, 0 skipped, 0 failed** in 395.86 s; mypy
  strict 0 issues (118 files); ruff clean.

## [0.4.5] - 2026-12-20

### Elite audit v3 fixes

- `/readyz` now probes all 8 zone adapters live (working, procedural, entity, episodic, semantic,
  retrieval-index, provenance, consolidation), returns 503 + `down` on a failing probe.
- Real `/metrics`: Prometheus HTTP request counters + latency histogram buckets, MCP tool call
  counters, postgres gauge (MetricsMiddleware + MetricsRegistry).
- MCP `memory_recall` returns `token_count` and a minimized provenance block (source_type,
  confidence, write_timestamp, change), `include_provenance` default true; `getItem` serves the
  stored six-term score values instead of a mirror.
- Embedding dimension validation: provider `expected_dimension`
  (`DASHANAN_EMBEDDING_DIMENSION`) and per-tenant vector-index dimension enforcement; batch write
  embeds/indexes every item (test added).
- Adapter-calibrated cosine per model_id: provider resolves `(cos_min, cos_max)` from an argument,
  JSON file (`DASHANAN_EMBEDDING_CALIBRATION_FILE` written by `scripts/calibrate_embeddings.py`)
  or env pair; live measurement against intel-arc all-minilm-l6-v2: 190 pairs, cos_min -0.0755,
  cos_max 0.4468; Shape A scoring inputs use the calibration.
- Explicit `DASHANAN_SHAPE=A` offline mode; default vector backend now `auto` (flat below 10,000
  vectors per tenant, HNSW at/above); SQLite explicit secondary indexes; lifecycle worker
  single-writer run lock; default threshold-ordering invariant test.
- NumPy cache moved to float32 with measured footprint (10k x 384: cache 15,078 KB; p50 2.589 ms,
  p99 4.628 ms, 225x reference); bench script prints cache/raw memory columns.
- E2E demo drives the real stdio `python -m dashanan.mcp` subprocess; live run answered via
  qwen-2.5-coder-3b: "The launch code is cobalt." (2.88 s).
- Docs/versions updated; audit v3 written (`docs/elite/elite-audit-v3.md`). Version 0.4.5.
- **Full suite (Docker + Redis 7): 2065 passed, 0 skipped, 0 failed** in 357.74 s; mypy strict 0
  issues (118 files); ruff clean.

## [0.4.4] - 2026-12-20

### Honest design notes addressed

- **f_cap (HLD OAQ-20) calibration tooling**: `domain/f_cap_calibration.py`
  (`suggested_f_cap = max(1, ceil(p95))`), `access_count_sample` on the episodic repository
  (persisted SQLite `episode_access` rows), zone defaults per HLD starting values (Working 20,
  Episodic 100), and `scripts/calibrate_f_cap.py --db <sqlite>` printing the measured
  distribution plus apply hint. Measured on the local synthetic load: 85 episodes, p50 1, p95 4,
  max 4, mean 1.32 -> suggested f_cap 4. Production telemetry still needed to lock the default.
- **Shape B Redis L2 cache**: `RedisAssembledContextCache` (redis-py, JSON serialized
  AssemblyResult, tenant-prefixed keys, 5 s TTL +/- 10% jitter, graceful miss on Redis errors),
  selected by `DASHANAN_REDIS_URL` with in-process fallback; new `[redis]` extra; verified
  against a real Redis 7 container plus fake-client unit tests (6 new tests).
- **hnswlib provenance pinned**: `hnsw_backend_info()` reports provider `chroma-hnswlib` 0.7.6,
  compiled module `hnswlib.cp313-win_amd64.pyd` and API presence; `[hnsw]` extra pinned to
  `chroma-hnswlib==0.7.6`; tests assert the compiled provider when available.
- Version 0.4.4; docs (production readiness, audit v2, README) updated.
- **Full suite (Docker + Redis 7): 2047 passed, 0 skipped, 0 failed** in 319.88 s; mypy
  strict 0 issues (117 files); ruff clean.

## [0.4.3] - 2026-12-20

### Remaining notes closed

- **Working Memory durable in Shape A**: `SqliteWorkingMemoryRepository` writes the Zone 1 LRU
  sessions through to the shared SQLite file (`working_items` table); a restart restores items
  and LRU order, evictions and deletes persist.
- **L2 assembled-context cache (HLD 12E)**: tenant-prefixed SHA-256 keys over the request
  fields, TTL 5 s with +-10% jitter, LRU 1024, only non-degraded assemblies cached; wired into
  `POST /context/assemble`.
- **Write-path rotation scheduling**: shared `ShapeARotationRuntime` on the AppContext; API
  episodic writes and MCP `memory_remember` schedule the engine deadline immediately after the
  provenance record is written; the lifecycle sweep re-schedules live items and runs the wheel.
- **Operator configuration**: zone config gains `f_cap` (GET/PUT `/zones/{zone}/config`); the
  runtime reads per-tenant `compress_threshold`, `max_age_seconds`, `f_cap`; write-time
  MemoryScore and `score:explain` use the tenant's ScoringConfigStore weights (AC-017).
- **Flaky MCP HTTP 413 fixed**: oversized declared bodies are drained in chunks before the 413
  response, removing the Windows connection-reset race that intermittently failed the test.
- **Full suite (Docker up)**: 2034 passed, 0 skipped, 0 failed in 311.74 s; mypy strict 0
  issues (115 files); ruff clean. Version 0.4.3.

## [0.4.2] - 2026-12-20

### Final gap closure

- **hnswlib C++ backend live**: installed `chroma-hnswlib` 0.7.6 (same `hnswlib` module; upstream
  has no cp313 Windows wheel), so `hnsw_backend() == "hnswlib"` and the recall test runs against
  the C++ graph; pure-Python HNSW fallback stays for machines without it. Added `[hnsw]` optional
  dependency extra.
- **L1 query-embedding cache (HLD 12E)**: `ArcEmbeddingProvider` caches by tenant_id + sha256 of
  normalized text (TTL 300 s, LRU 1024). Embeddings concurrency load test assemble p99 dropped
  from 177 ms to 82.7 ms, inside the 150 ms Profile C SLO.
- **RotationEngine timer wheel wired**: `ShapeAEpisodicCandidatePort` /
  `ShapeAEpisodicTransitionPort` (`application/shape_a_rotation.py`); the sweep schedules
  deadlines from each episode's write instant, pops overdue items on the engine wheel, re-scores
  at sweep time and publishes `memory.compressed` with generation/token metadata.
- **Access counts + generations persisted** in SQLite Shape A (`episode_access`,
  `episode_compression` tables) across restarts.
- **Real `score:explain`**: write path computes the six AC-020 terms via the domain math
  (`_score_terms_for_write`) and stores the composite `MemoryScore.value`; explain serves the
  stored per-term values.
- **API audit middleware**: every HTTP route appends a hashed-actor audit entry
  (`DASHANAN_AUDIT_LOG`).
- **Load test rerun**: lexical-only 16w x 25 (1200 req, 0 errors, 217.3 req/s, assemble p99
  92.7 ms, write p99 160.6 ms); embeddings 8w x 10 (240 req, 0 errors, 148.4 req/s, assemble p99
  82.7 ms, write p99 138.1 ms).
- **Full suite (Docker up)**: 2023 passed, 0 skipped, 0 failed in 397.37 s; mypy strict 0 issues
  (114 files); ruff clean across src/tests/scripts. Version 0.4.2.

## [0.4.1] - 2026-12-20

### Follow-up: remaining gaps closed

- **AC-018 promotion-before-eviction**: `make_working_promotion_job` (hld PromoteThreshold 0.70)
  commits the Zone 2 episode write, publishes `memory.promoted`, then evicts from Zone 1 in that
  order; promotion reads items without the expiry sweep so an item eligible for both is promoted
  first. Worker registers `working_promotion` before `evict_expired_working`.
- **AC-019 regulated identifier tokenization**: `domain/identifier_tokenizer.py` detects Aadhaar
  (Verhoeff checksum), PAN and Luhn-valid card numbers, replacing them with deterministic
  `[REGULATED:<kind>:<hash12>]` tokens before any persistence in `POST /memory/write` and MCP
  `memory_remember`; surrounding text persists unredacted. API episodic/working writes now also
  create a provenance record (AC-007/AC-010).
- **AC-020 evidence**: `score:explain` terms bounded in [0,1], weights sum to 1 (test added;
  per-term placeholder mirror remains documented).
- **SRS AC definitions**: all 23 AC rows parsed from `SRS.md` into the generated evidence matrix
  (previously the definitions were missed because SRS.md lives at the repo root).
- **HNSW without hnswlib**: pure-Python HNSW graph fallback (M=16, efC=200, efS=64, diversity
  heuristic; recall 1.0 dim=4 / 0.96 dim=12 on clustered test data) + `SwitchingVectorIndex`
  (flat below 10,000 vectors per tenant, HNSW at/above; `DASHANAN_VECTOR_BACKEND=auto`).
- **Load test**: `scripts/load_test_api.py` (16 workers x 25 iterations = 1200 requests, 0 errors,
  193.6 req/s; lexical-only assemble p99 91 ms / write p99 173 ms; with intel-arc embeddings
  8 workers: assemble p99 177 ms, write p99 156 ms). Recorded p99 exceedance of the 150 ms
  Profile C SLO under real embeddings concurrency.
- **Access counts + tuning**: `InMemoryEpisodicRepository.record_access/access_count`,
  orchestrator reads increment them, rotation sweep uses the count; `DASHANAN_EPISODIC_F_CAP`
  env override.
- **Tooling**: ruff clean across `src`, `tests` and `scripts` (218 findings auto-fixed, 13 manual);
  mypy strict clean (113 files); stray `infra` file removed; version 0.4.1 aligned.
- **Full suite (Docker up)**: 2010 passed, 0 skipped, 0 failed in 396 s.

## [0.4.0] - 2026-12-20

### Elite completion follow-up (verified against `docs/elite/elite-completion-prompt.md`)

- **Layering + property tests**: AST fitness test (`tests/test_layering_fitness.py`) enforcing
  domain never imports infrastructure/api/mcp; Hypothesis property tests
  (`tests/test_properties_elite.py`) for score range, cosine bounds/symmetry, rotation invariants
  and tenant isolation. `shape_a_lifecycle` no longer imports `api.composition` at runtime.
- **SQLite Shape A persistence** (`src/dashanan/infrastructure/sqlite_shape_a.py`): WAL mode,
  idempotent migrations, write-through subclasses for episodic/semantic/provenance/manifest,
  enabled by `DASHANAN_SHAPE_A_DB`; restart persistence, parity, isolation and migration tests
  (`tests/test_sqlite_shape_a.py`, 6).
- **MCP completion**: `memory_forget` (destructive), resource `dashanan://zones`
  (resources/list + resources/read), bounded Streamable HTTP transport (`dashanan.mcp.http_transport`,
  POST /mcp, 202 for notifications, 405 on GET), strict initialize-before-anything gate (-32002),
  hashed-actor audit log (`application/audit_log.py`, JSONL via `DASHANAN_AUDIT_LOG`), persisted
  idempotency outcomes via `DASHANAN_MCP_IDEMPOTENCY_FILE`; tests in
  `tests/test_dashanan_mcp_elite.py` (8) and `tests/test_dashanan_mcp_http.py` (5).
- **Lifecycle completion**: OAQ-12 fast-track archive (<64 tokens and aged), provenance outbox
  relay (`application/provenance_outbox.py`, retries until Zone 7 recovers), Zone 6 index
  maintenance job (re-embed on embedding-model change, drop archived/missing entries); worker now
  registers 6 jobs (`tests/test_lifecycle_elite.py`, 6).
- **Embedding resilience**: `ArcEmbeddingProvider` retries transport/shape failures with bounded
  backoff, opens/closes a circuit breaker, and enforces the residency gate before every call
  (`embedding_residency` keyword; gate moved to `domain/residency_gate.py`); tests in
  `tests/test_arc_embedding_provider_resilience.py` (7).
- **Retrieval**: AC-023 tie-break implemented in vector, lexical and hybrid paths (newest
  `updated_at`, then lowest `item_id`; `tests/test_retrieval_tiebreak_ac023.py`, 4); optional
  hnswlib adapter with `DASHANAN_VECTOR_BACKEND` = flat|auto|hnsw
  (`infrastructure/hnsw_vector_index.py`, skipped parity test while hnswlib is not installed);
  pytest-benchmark harness (`tests/test_bench_retrieval.py`).
- **Hardening**: API write rate limiter (429 + `Retry-After`, per-tenant token bucket wired into
  `_do_write`; `DASHANAN_WRITE_RATE_CAPACITY`/`..._REFILL_PER_SECOND`), deep-JSON RecursionError
  guard returning 400, BOLA/BOPLA/429/deep-JSON tests (`tests/test_api_security_elite.py`, 5).
- **Full suite (Docker up, v0.4.0): 1995 passed, 1 skipped (hnswlib optional parity test), 0 failed.**
- **Evidence + tooling**: `tests/acceptance/test_acceptance_matrix.py` (5 executable acceptance
  tests incl. AC coverage gate), live e2e LLM answer script `scripts/e2e_offline_demo.py`
  (verified: recall context -> qwen-2.5-coder-3b answered "The launch code is cobalt."),
  `docs/elite/production-readiness.md`, `docs/elite/elite-audit-v2.md`, mypy strict clean (112
  files), ruff clean for `src/dashanan`, version aligned to 0.4.0 across VERSION/pyproject/__init__.


### Added
- **README quick start for the offline local AI stack (Shape A)**: start intel-arc, run
  `python -m dashanan.mcp`, attach to Claude Code via `.mcp.json`, optional HTTP API with
  lifecycle workers, plus an at-a-glance measured evidence list.
- **Full suite green with Docker Desktop running**: `python -m pytest tests -q` ->
  **1939 passed, 0 skipped** (255.8 s); `tests/integration` = 171 passed. The 34 tests that
  previously skipped while the Docker daemon was down now execute and pass.
- **Score-driven episodic rotation sweep (Shape A).** `make_episodic_rotation_sweep_job`
  computes `MemoryScore` via `MemoryScoreEngine` (Recency from `occurred_at` / 172800 s half-life,
  Frequency with f_cap 100 per HLD OAQ-20 [ASSUMED], Importance default 0.5, ProvenanceConfidence
  from the latest provenance record or 0.5) and applies the locked
  `guarded_transition(ACTIVE -> COMPRESSED)` below threshold 0.35; registered in the lifecycle
  worker between `evict_expired_working` and `episodic_backstop`.
- **HTTP API benchmark** (`scripts/bench_api.py`, loopback uvicorn + urllib, 40 iterations).
  With intel-arc `all-minilm-l6-v2`: GET /readyz p50 1.046 ms (p99 2.264), POST /memory/write
  p50 9.963 ms (p99 29.277), POST /context/assemble p50 9.362 ms (p99 33.281). Lexical-only:
  write p50 2.675 ms, assemble p50 2.481 ms.
- **DPDP residency gate for outbound embedding calls (fail-closed).**
  `dashanan.application.residency_gate.embedding_allowed`: local (`is_local is True`) providers
  always pass; any other provider (including one missing `is_local`) is allowed only for tenants
  whose recorded `embedding_residency == "global"`. Wired into `POST /context/assemble`,
  `_index_written_item` and both MCP tools. Tests: `tests/test_residency_gate.py` (8, including
  HTTP write path denied for unregistered/in-region and allowed after PATCH to global).
- **AC evidence matrix.** `scripts/generate_ac_evidence.py` produces
  `docs/elite/ac-evidence-matrix.md` from citations actually present in `tests/**/*.py`, plus
  phase 1-5 evidence table and an honest gaps list (Docker down, no AC title catalogue, etc.).

### Fixed
- **Second episodic write in the same session returned 503 duplicate primary key.**
  `_do_write` now derives the next `seq` from `episodic_repository.fetch_page(..., 1)` instead of
  hard-coding `seq=0`. Red-first test: `tests/test_shape_a_episodic_sequential_writes.py`.
- **Hardening: 413 body-size cap.** Pure-ASGI `BodySizeLimitMiddleware`
  (`dashanan.api.middleware`) rejects requests whose declared `Content-Length` or streamed
  chunked body exceeds `DASHANAN_MAX_BODY_BYTES` (default 1 MiB) with the standard
  `PAYLOAD_TOO_LARGE` ErrorResponse envelope; invalid env values fail closed at app build.
  Note: 429 per-tenant write rate limiting already existed in `ProvenanceWriteGate`
  (`tests/test_write_rate_limiter.py`). Tests: `tests/test_api_body_size_limit.py` (9).
- **Perf: numpy fast path in `InMemoryVectorIndex.search`.** Per-tenant cached float64 matrix
  + row norms invalidated by a generation counter on upsert/delete; zero vectors and zero
  queries map to 0.0, ties break by item_id; falls back to the pure-Python reference path
  when numpy is missing, `DASHANAN_DISABLE_NUMPY=1`, or vectors are malformed. Measured on
  this machine (dim=384, top_k=10, 20 queries; `scripts/bench_vector_index.py`):
  n=1000 p50 0.187 ms vs 35.988 ms reference (193x); n=5000 1.068 vs 181.239 ms (170x);
  n=10000 2.240 ms (p99 4.139) vs 382.324 ms (p99 410.059) (171x). Tests:
  `tests/test_in_memory_vector_index_numpy.py` (8 parity/invalidation/isolation tests).
- **Shape A in-process lifecycle worker.** `LifecycleWorker` (daemon thread, fixed interval,
  per-job failure isolation, `run_once()` / `start()` / `stop()` / `status()`) plus two jobs in
  `dashanan.application.shape_a_lifecycle`: `evict_expired_working` (idle-TTL sweep across every
  known session) and `episodic_backstop` (OAQ-4 forced archive by per-tenant capacity and/or max
  age, removes archived items from the Zone 6 index, idempotent). Wired into `create_app` via a
  lifespan guarded by `DASHANAN_LIFECYCLE_INTERVAL` (default off). Support methods:
  `WorkingMemoryLRURepository.sessions()`, `InMemoryEpisodicRepository.tenants()` /
  `all_episodes()` / `replace_episode()`. Docs: `docs/lifecycle-workers.md`; tests:
  `tests/test_lifecycle_worker.py` (7), `tests/test_shape_a_lifecycle_jobs.py` (10).
- **MCP server (`dashanan.mcp`, `python -m dashanan.mcp`).** JSON-RPC 2.0 stdio server exposing
  `memory_remember` (episodic default or working, provenance record, Zone 6 indexing when an
  embedding provider is bound, idempotency-key replay), `memory_recall` (budget-fitted
  `context.assemble`) and `memory_stats` (zone counts + shape + embedding model). Tool descriptors
  carry per-property descriptions and ToolAnnotations; protocol violations answer -32601/-32602,
  business failures answer `isError: true`. Docs: `docs/mcp-server.md`; tests:
  `tests/test_dashanan_mcp.py` (11). Candidate dedupe added in `ContextAssemblyBuilder` so an item
  returned by both its owning zone and the Zone 6 projection appears once (higher score wins).
- **Shape A offline adapters (HLD Section 2, NFR-005).** `infrastructure/in_memory_shape_a_repositories.py`:
  in-process `InMemoryEpisodicRepository` (fetch/fetch_page keyset cursor/locate/append),
  `InMemorySemanticRepository` (edges + facts, with the Zone 3 `ZoneRepository.fetch`),
  `InMemoryProvenanceRepository` (append + both reads + Zone 7 `fetch`),
  `InMemoryManifestRepository` (atomic insert_batch + `list_by_tenant`) and
  `InMemoryConsolidationZoneRepository` (manifest + object-store range read + Zone 8 `fetch`).
  `api/composition.py` binds these when Postgres is not configured (dependency factories and the
  orchestrator's `zone_repositories`), so `/readyz` reports all eight zones healthy offline and
  `/context/assemble` answers with `degraded=false`, `zones_unavailable=[]`. New tests:
  `tests/test_in_memory_shape_a_repositories.py`, `tests/test_shape_a_wire_e2e.py`.
- **Embedding provider (ADR-015) + Zone 6 auto-index.** `domain/embedding_provider.py` port and
  `infrastructure/arc_embedding_provider.py` (`ArcEmbeddingProvider`: `POST /v1/embeddings` over the
  intel-arc runner, default model `all-minilm-l6-v2`, 384-d vectors, typed
  `EmbeddingProviderError`, `is_local` residency signal). The `/memory/write` path embeds indexable
  zones (2/3/4/5/8, never Zone 1 or 7) into `HybridRetrievalIndexRepository`; `/context/assemble`
  embeds the `task` when `query_embedding` is absent; a provider failure degrades to lexical-only
  retrieval and never fails the write. Tests: `tests/test_arc_embedding_provider.py`,
  `tests/test_shape_a_embedding_wiring.py`. Known follow-up: `_do_write` hard-codes `seq=0` for the
  episodic write path, so a second episodic write in the same session answers 503 (pre-existing).
- Sprint 5 planning bundle for the two remaining disclosed gaps behind this project's ~25-30%
  shortfall against its SRS v1 target-state — **docs only, no code changed, nothing implemented.**
  Two new stories (DASH-STORY-027 for AC-013's full DPDP crypto-shredding erasure cascade;
  DASH-STORY-028 for AR1-S3-G3's API-host connection pooling), each with a technical design doc
  (`docs/phase-1.5-design/`), an HLD update (new ADR-020 for connection pooling; a DPDP-2/DPDP-3
  implementation-status note — OAQ-10 itself is unchanged), and a full Phase 6/7/8 routing bundle
  (backlog, AR.0-AR.5, IR.1) mirroring Sprints 1-4's own convention. The bundle's own AR.5/IR.1
  files honestly flag that this planning pass was a same-session self-check, not a genuinely
  dispatched multi-agent review — a real Phase C gate and at least one independent design-doc
  review round are recommended before Phase B (implementation) is authorized. **Twelve rounds** of
  genuinely dispatched, independent `solution-architect` review followed the same day, ending in a
  clean **APPROVE** for both stories (round 12) — see the note at the end of this bullet on why an
  exact round count is deliberately not used as this entry's own source of truth going forward.
  Rounds 1-5
  found and fixed progressively smaller issues: an over-scoped compliance-role privilege claim
  (Zones 1/2/3 claimed, only Zone 2 actually needed) repeated across 4 files; a missing
  `subject_item_index` cleanup step; an undisclosed ADR-020/HLD-Section-6 circuit-breaker
  exception; a stale Definition-of-Done table; a `ZoneRepository`-vs-real-`Zone2EvictionPort`
  naming error; an under-sized context budget; a design-doc internal contradiction about Zone 4/5
  scope; and the review process's own audit trail falling behind. **Round 6 found something
  bigger**: the DPDP design doc's entire "what ships today" baseline was false. It claimed
  `DELETE /tenants/{tenant_id}/subjects/{subject_id}` was contract-only with no handler and that
  no mechanism touched Zones 1/3/4/5/8 — both false. The endpoint is already live and wired to a
  real, tested Zone-8-only crypto-shredding service, and a separate, more complete orchestrator
  (`UnifiedSubjectErasureOrchestrator`, already built in a prior sprint) fans out to Zones
  2/3/5/6/8 but isn't wired into that endpoint yet. DASH-STORY-027 was re-scoped from "build the
  full cascade from scratch" to "wire and extend what already exists" — 13 SP → 8 SP, sprint
  total 21 → 16 SP. Rounds 7-8 independently re-verified round 6's core technical claims via fresh
  direct code reads (confirmed correct) and then hunted down — and fixed — every place the v1→v2.0
  version bump, the corrected SP total, and the corrected "what ships today" story had not yet
  propagated: the design doc's own Change Log, `sprint5_sprint_plan.json`'s stale 21-SP total,
  `sprint5_ar0_routing_index.json`'s pre-round-6 framing (flagged superseded rather than rewritten),
  and — most notably — **HLD.md itself**, the project's own top-level architecture document, which
  had repeated the exact same disproven "never calling zone8_crypto_shredding.py" claim in its own
  Section 10 until round 8 caught and corrected it. Rounds 9-11 swept the bundle repeatedly for
  remaining stale "v1 DRAFT"/round-count references in free-text decision fields and this very
  changelog — a self-referential class of drift each fixing round's own write necessarily leaves
  one round further behind, per round 12's own explicit diagnosis — confirming throughout that the
  technical substance (story points 8+8=16, AC count 16, Zone scoping, the DASH-STORY-025
  dependency — independently corroborated against real git history in round 10, and re-confirmed
  clean on 4 separate independent passes: rounds 6, 7, 10, 12) has been stable and unchanged since
  round 6. Round 12 gave a final, clean **APPROVE** for the bundle and explicitly recommended
  against further review rounds chasing the self-referential round-count string — a one-time,
  out-of-loop fix (this note) is the correct remedy, not another dispatched round. DASH-STORY-028
  (connection pooling) received a clean **APPROVE** as early as round 4 and needed no further
  changes through round 12. See `docs/phase-8-alignment/sprint5_ir1_agent_flags.json`'s
  `resolution_note_2026_09_22` for the fullest available round-by-round account (itself subject to
  the same one-round-behind citation lag by nature, not by omission). A user-requested final
  round-13 solution-architect confirmation pass then gave a genuine final sign-off (both stories
  APPROVE), backed by fresh direct reads of `app.py`, `unified_subject_erasure_orchestrator.py`,
  `composition_root.py`, and a `psycopg_pool` grep confirming nothing had been silently
  implemented ahead of this docs-only convention. **Separately, a 4-round `consensus-agent` review
  — a different lens (failure modes, retry policies, rollback scope, escalation paths) than
  solution-architect's architecture-conformance rounds — then REJECTED DASH-STORY-027 in its own
  round 1**, finding 6 real gaps none of the 13 architecture rounds were scoped to catch: no retry
  policy for a partially-failed DPDP erasure cascade; a non-atomic Zone 8 key-destroy vs. Zone 7
  audit-record write (a crash between them could destroy data with no audit trail); a uniform
  retry policy that couldn't distinguish engineering-remediable failures from OAQ-10-adjacent
  legal-judgment failures; an AR.0/AR.1 assignment-threshold inconsistency; a blocking-semantics
  contradiction on DASH-STORY-028's review gate; and 4 open user decisions missing an owner/
  due_date. Rounds 2-4 fixed each in turn: the DPDP design doc (now v2.2) gained a concrete
  write-ahead-marker + atomic-finalize + bounded-retry + terminal-FAILED-escalation design for
  the Zone 8/Zone 7 durability gap, with a two-branch recovery sweep (confirmed vs. unconfirmed
  destruction) resolving an idempotency contradiction caught in round 2; the execution plan's
  `retry_policy` now distinguishes engineering-remediable from compliance/legal-judgment REJECTED
  verdicts; new `AC-027-DEV-4`/`AC-027-QA-3` cover the durability mechanism, which — being real
  added scope, not documentation — pushed DASH-STORY-027 back to **13 SP** (sprint total 21 SP),
  a coincidental match to the pre-round-6 number for an unrelated reason (round 6's "wire, don't
  rebuild" re-scoping finding remains valid; this is new scope added on top of it). Round 4 gave a
  final clean **APPROVE**, no blockers, for both stories. See `docs/phase-8-alignment/
  sprint5_ir1_agent_flags.json`'s `execution_readiness` block for the current, up-to-date
  blocker list (six open user decisions plus a still-missing real Phase C gate — no remaining
  DPDP-design-quality blocker from either review loop).
- FR-013 predicate/subject_scope/retrieval_context_hash wire schema (GitHub #23) — designed,
  7 independently-reviewed revisions, v7 at 9.8/10, IMPLEMENTATION-READY
  (`docs/phase-1.5-api/fr013-predicate-schema-design.md`) — is now wired into the real write path:
  `POST /memory/write` normalizes `zone_hint` via `_WIRE_TO_DOMAIN_ZONE` and `_do_write` routes
  the new fields into Zone 3/5's conflict-detection sweep. Sprint 4 planning (AR.0-AR.5/IR.1
  bundle + Jira tickets) is complete and this bundle's implementation has landed.
- `jira_list_comments` and `jira_delete_comment` tools added to the `mcp-jira-api` MCP server
  (separate repo) to close a real duplicate-comment incident found during Sprint 3 review.

### Fixed
- `dashanan_zone8_role` and `dashanan_semantic_role` were never granted to the app login role
  (GitHub #22, #24) — every real Zone 8/Zone 3 write failed with `InsufficientPrivilege` against a
  live Postgres deployment. Fixed with a real docker-compose regression test.
- `SqlEpisodicRepository.append()` crashed and never committed against real Postgres — found and
  fixed during the first real API+Postgres end-to-end test round.
- `SqlProvenanceRepository` and `SqlSemanticRepository` crashed and never committed against real
  Postgres — found and fixed alongside the `SqlEpisodicRepository` issue above.
- `zone_hint` comparisons in `_do_write` used non-canonical bare strings that didn't match the
  `ZoneId` wire enum (GitHub #25) — normalized via `_WIRE_TO_DOMAIN_ZONE`.

### Known gaps (disclosed, not silently carried)
- `AR1-S3-G3`: the API host shares one `psycopg.Connection` across zones; not safe for concurrent
  writes without real connection pooling (FR-015 follow-up, not started).

## [0.3.0] - 2026-09-21

### Added
- Real FastAPI/HTTP wire host (`src/dashanan/api/`) implementing `openapi.yaml`'s contract: JWT
  bearer auth, tenant-scope enforcement, 32 endpoints (FR-014, closes the DSHN-60 composition-root
  gap).
- Shape B deployment infrastructure: Postgres/Redis/Qdrant/OpenSearch/S3 via `docker-compose.yml`,
  env-sourced settings, a real migration runner with per-zone least-privilege DB roles (FR-015).
- FR-013 Zone 3/5 conflict-detection sweep wired into the real write path
  (`conflict_aware_zone_writes.py`), closing DSHN-53's disclosed gap for the application layer
  (API-layer reachability remained open — see GitHub #23 above).
- FR-011 cross-zone storage-adapter substitutability verification across all 8 shipped zone
  adapters.
- First real end-to-end integration suite wiring the live API host to a real, live Postgres
  connection (`tests/integration/test_api_real_postgres_e2e_dash3.py`) — proved real concurrency
  behavior (documented AR1-S3-G3), real Zone 8 archival, real erasure cascade reach.
- 4 advisory security reviews (crypto, API, cloud) on top of the already-approved Sprint 3 stories,
  finding and fixing 9 real, independently-confirmed defects.

### Fixed
- HMAC attestation forgery (Critical, F.6 security audit) closed by the new JWT bearer auth layer
  and the wired FR-013 conflict-detection sweep — both re-verified as genuinely mitigated.
- A real DSHN-55 privilege-bypass regression, a hallucinated fact-check failure, and multiple
  crypto/API/infra findings from the advisory review round.

## [0.2.0] - 2026-09-20

### Added
- Semantic Memory (Zone 3), Procedural Memory (Zone 4), and Entity Memory (Zone 5) core stores
  with ownership/classification gates (`EntityOwnershipSpecification`, FR-003/FR-004/FR-005).
- Consolidation Memory (Zone 8): object-store archival, hot-manifest index, Compressed-to-Archived
  rotation closure (FR-008).
- DPDP erasure-cascade reach extended toward Zone 8 (crypto-shredding, India residency).
- Cross-zone adversarial test round; found and fixed 2 real defects (subject-index registration
  gap, unprovisioned-tenant gap in Zone 8 stores).

## [0.1.0] - 2026-09-19

### Added
- Initial Dashanan dynamic memory orchestration engine: Memory Orchestrator core facade, Working
  Memory (Zone 1), Episodic Memory (Zone 2), Retrieval-Index (Zone 6), Provenance/Audit (Zone 7).
- Memory Score six-term computation engine and Active-to-Compressed rotation state machine
  (FR-012).
- Cross-cutting provenance write-path enforcement (WAL/outbox gate, FR-009/FR-010).
- Full Phase 0-8 planning artifact set (HLD, SRS — 12 FRs/11 NFRs/17 ACs, Sprint 1 Jira backlog,
  AR.0-AR.5/IR.1-IR.5 routing/alignment pipeline) preceding all implementation.
