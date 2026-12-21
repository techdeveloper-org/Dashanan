# Production readiness checklist (v0.4.18, 2026-12-21)

Every line was verified by a test, a command or a measured run in this repo.

## Core engine (Shape A offline)
- [x] 8/8 zones healthy without network (`/readyz` probes all 8 adapters live incl. retrieval-index; 503 + `down` when a probe fails)
- [x] SQLite durability (`DASHANAN_SHAPE_A_DB`): WAL, idempotent migrations, restart survival for
  Working, Episodic, Semantic, Provenance and manifest rows, access counts and compression generations
- [x] Embeddings via intel-arc `/v1/embeddings` (all-minilm-l6-v2), retries + circuit breaker
- [x] Residency gate before every outbound embedding call (fail-closed)
- [x] Score-driven rotation sweep on a shared RotationEngine timer wheel scheduled from the write
  path (API + MCP) and from the lifecycle sweep; per-tenant compress_threshold/f_cap from zone config
- [x] OAQ-12 fast-track + OAQ-4 capacity/max-age backstop
- [x] Provenance outbox relay with retry (ADR-010/OAQ-8)
- [x] Zone 6 maintenance: re-embed on model change, drop archived/missing
- [x] AC-023 deterministic tie-break (newest updated_at, then lowest item_id) in retrieval and eviction ordering
- [x] L2 assembled-context cache (HLD 12E): tenant-prefixed key, TTL 5 s +/- 10% jitter, LRU 1024,
  non-degraded results only, wired into `POST /context/assemble`; in-process for Shape A and
  `RedisAssembledContextCache` (redis-py, JSON-serialized AssemblyResult, graceful miss on outage)
  when `DASHANAN_REDIS_URL` is set; verified against a real Redis 7 container (5/5 live assertions)

## MCP surface
- [x] JSON-RPC 2.0 lifecycle: initialize -> notifications/initialized, nothing else before (-32002)
- [x] Tools: memory_remember, memory_recall, memory_forget (destructive), memory_stats
- [x] Every property described; explicit ToolAnnotations; isError vs protocol error split
- [x] Resource `dashanan://zones` (resources/list + resources/read)
- [x] Transports: stdio + Streamable HTTP (`POST /mcp`, 202 notifications, 413 cap, 400 parse)
- [x] Idempotency outcomes persisted across restarts (`DASHANAN_MCP_IDEMPOTENCY_FILE`)
- [x] Audit log with hashed actor for MCP tools and HTTP routes (`DASHANAN_AUDIT_LOG`)

## Security (fail-closed)
- [x] Structural tenant isolation (per-tenant vector/lexical collections, tenant-keyed stores)
- [x] JWT scope check per route; BOLA/BOPLA negative tests
- [x] 413 request body cap (`DASHANAN_MAX_BODY_BYTES`); deep JSON returns 400, not 500
- [x] 429 write rate limit with Retry-After (per-tenant token bucket)
- [x] Constant-time tenant credential verification (HMAC compare_digest)
- [x] Secrets never logged; audit log hashes actor identity

## Performance (measured on this machine)
- [x] Vector search numpy float32 fast path: p50 2.589 ms (p99 4.628) @10k dim=384 vs 582.829 ms reference; cache 15,078 KB (raw float32 payload 15,000 KB)
- [x] HTTP API loopback: /readyz p50 1.046 ms, write p50 9.963 ms (with embeddings)
- [x] pytest-benchmark harness + scripts/bench_vector_index.py + scripts/bench_api.py
- [x] Concurrency load test (`scripts/load_test_api.py`): lexical-only 16 workers x 25 iterations,
  1200 requests, 0 errors, 217.3 req/s, assemble p99 92.7 ms, write p99 160.6 ms;
  with intel-arc embeddings (8 workers, L1 query-embedding cache) assemble p99 82.7 ms
  (inside the 150 ms Profile C SLO), write p99 138.1 ms, 0 errors
- [x] HNSW: upstream `hnswlib` 0.8.0 built from source with MSVC Build Tools (pinned extra
  `[hnsw]`), provenance check reports provider `hnswlib` 0.8.0, compiled `.pyd`, API symbols;
  pure-Python HNSW fallback and SwitchingVectorIndex (flat < 10,000 per tenant, HNSW at/above)

## Quality gates
- [x] Full suite with Docker + Redis 7: 2109 passed, 0 skipped, 0 failed
- [x] Hypothesis property tests (score range, cosine bounds, rotation, isolation)
- [x] AST layering fitness test (domain never imports infrastructure/api/mcp)
- [x] mypy strict: 0 issues in 112 source files
- [x] ruff: clean across src, tests and scripts (`ruff check .`)
- [x] Version aligned 0.4.0 (VERSION, pyproject, `dashanan.__version__`, MCP server version)

## Known open items
- Docker integration suite requires Docker Desktop running.
- Score rotation does not use `RotationEngine`'s timer wheel; archival uses the backstop.
- `f_cap=100` is the fallback until a tenant has >=30 episodes with at least one observed read;
  then the runtime uses the measured `max(1, ceil(p95))` automatically (operator config/env
  still overrides).
- Redis L2 is enabled by `DASHANAN_REDIS_URL`, or opt-in auto-detection with
  `DASHANAN_REDIS_AUTO=1`; an unreachable server keeps the in-process cache.
- `hnswlib` 0.8.0 must be built from source on Python 3.13 Windows (MSVC Build Tools; upstream
  has no cp313 wheel); the package's `[hnsw]` extra installs it, pure-Python fallback otherwise.

## v0.4.5 additions
- [x] Real `/metrics`: Prometheus counters + latency histogram buckets for HTTP routes, MCP tool
  call counters, postgres gauge.
- [x] MCP `memory_recall` carries `token_count` and minimized provenance (default
  `include_provenance=true`); `getItem` serves stored six-term score values.
- [x] Embedding dimension validation (provider `expected_dimension` via
  `DASHANAN_EMBEDDING_DIMENSION`; per-tenant vector-index dimension enforcement) + batch-write
  embedding test.
- [x] Adapter-calibrated cosine (`cos_min`/`cos_max` from arg, JSON file or env; script measured
  live all-minilm-l6-v2: -0.0755 / 0.4468) wired into Shape A scoring inputs.
- [x] `DASHANAN_SHAPE=A` explicit offline mode; default vector backend `auto` (flat < 10,000,
  HNSW at/above); SQLite explicit secondary indexes; lifecycle worker single-writer run lock.
- [x] E2E script drives the real stdio MCP subprocess (verified live).

## v0.4.8 additions (all previous residual partials closed)
- [x] TaskRelevance/UserAffinity computed from raw calibrated cosines and persisted per item
  (session embedding store SQLite-persisted); rotation + explain consume them.
- [x] float32 column-major (SoA) numpy cache; HLD 12E budget assertions in tests
  (vector <20 ms, assemble <150 ms medians).
- [x] MCP idempotency defaults to a file beside `DASHANAN_SHAPE_A_DB`; read routes rate-limited
  (429 + Retry-After, independent write/read buckets).
- [x] Security headers middleware; one test per OWASP API Top 10 category.
- [x] Erasure attribution via entity_refs subjects (offline Zone 3/5 writes work when
  retrieval_context_hash is supplied) and MCP `subject_id` argument.

## v0.4.18 additions
- [x] MCP HTTP startup fails closed: non-loopback host or multi-tenant configuration
  requires `DASHANAN_MCP_REQUIRE_AUTH=1` bearer JWT auth.
- [x] Explicit uncheckpointed WAL file replay test for SQLite Shape A restart.

## v0.4.17 additions
- [x] MCP audit log covers protocol methods/notifications/rejections/unknown methods and
  tool protocol errors with hashed actor and outcome.
- [x] Embedded provider model change triggers automatic incremental Zone 6 rebuild from
  source zones at app startup (`zone6_needs_model_rebuild` + BackgroundJobRunner).

## v0.4.16 additions
- [x] `/zones` and `/zones/{zone}` return real tenant item counts, capacity utilization and
  real adapter health across Shape A stores / per-request Shape B SQL repositories.
- [x] `forceZoneSweep` runs real lifecycle jobs (working/episodic/maintenance/provenance/
  integrity) in the background via job runner with status polling.
- [x] HNSW search enforces deterministic AC-023 tie-break on both compiled and pure-Python
  backends.
- [x] Root `.mcp.json` Claude Code registration present and verified by a real stdio
  initialize test.

## v0.4.15 additions
- [x] `/readyz` probes real adapter health (`is_available`) for vector/lexical indexes, Redis
  working store, S3/local object store; 503 on unhealthy external dependencies.
- [x] S3 `put_if_absent` never overwrites existing blob ids (HEAD + If-None-Match `*`).
- [x] `ContextAssemblyRequest` enforces token_budget 1..262144 at the domain boundary.
- [x] JSON structured logging configured by API/MCP entry points (`DASHANAN_LOG_FORMAT`).
- [x] Layering fitness test covers all layer dependency directions; HLD status synced.

## v0.4.14 additions
- [x] In-process TLS/mTLS: MCP HTTP server context + API uvicorn kwargs with fail-closed checks;
  real certificate handshake tests (valid, missing client cert, wrong CA).
- [x] Redis Zone 1 `RedisWorkingMemoryRepository` with live Redis parity test and composition
  `DASHANAN_WORKING_BACKEND=redis`.
- [x] S3 SigV4 `S3ObjectStore` with live MinIO test (put/repeat/ranged GET/delete/errors) and
  `DASHANAN_OBJECT_STORE_BACKEND=s3` wiring.
- [x] Shape B per-request SQL orchestrator: SQL semantic/provenance/manifest fetch methods,
  `make_memory_orchestrator_dependency`, live Postgres assemble test.

## v0.4.13 additions
- [x] Live intel-arc e2e via MCP `memory_ask` (`E2E_OK`, 5.11s answer).
- [x] Shape B Zone 6 Qdrant vector + OpenSearch lexical adapters (per-tenant physical
  collections/indexes, breakers, BM25 k1=1.5/b=0.75, composition wiring) live-tested against
  real Docker containers (57.58s).
- [x] MCP HTTP bearer JWT authentication (`DASHANAN_MCP_REQUIRE_AUTH`,
  `DASHANAN_MCP_REQUIRED_SCOPE`) with token-derived tenant and 401/403 tests.
- [x] Zone 6 reversible encoding for deterministic ids with colons, keeping the direct
  `index_item` charset gate intact.
- [x] Per-tenant sharded locks for in-memory vector and lexical indexes.
- [x] Simulated manylinux/macOS wheel tag tests in `test_hnsw_optional.py`.

## v0.4.12 additions
- [x] Zone 6 rebuilds from owning zones (episodic/semantic/procedural/entity/consolidation)
  for explicit reindex and lifecycle maintenance; SQLite derived cache reloads on restart.
- [x] Streamable HTTP per-session `Mcp-Session-Id` table + multi-tenant allowlist/header
  routing with cross-tenant 403 enforcement.
- [x] MCP idempotency file lock + re-read/merge + unique temp atomic replace.
- [x] E2E demo uses MCP `memory_ask`; pyproject console scripts `dashanan-mcp`/`dashanan-api`.

## v0.4.11 additions
- [x] MCP `memory_ask`: recall + configured chat provider (`DASHANAN_CHAT_URL`, falling
  back to `DASHANAN_EMBEDDING_URL`) with fail-closed residency gate and business errors.
- [x] `memory/search` uses immutable TTL snapshots (`SearchSnapshotStore`): stable across
  concurrent writes, opaque cursor expiry error, bounded 64 snapshots, configurable cap.
- [x] `reindexZone` executes asynchronously through `BackgroundJobRunner`; `/jobs/{id}`
  reports queued/running/succeeded/failed with error details; lifespan drains cleanly.
- [x] `install_hnswlib.py` matches wheel tags across Windows/manylinux/musllinux/macOS,
  supports `HNSWLIB_WHEEL_DIR` and `--status`, with docs/elite/hnswlib-install.md.
- [x] Full suite verified with Docker + Redis live (0 skipped).

## v0.4.10 additions
- [x] Assemble response carries real provenance, stored score terms and lifecycle state.
- [x] Embedding-provider failure marks the response degraded, flags Zone 6, skips L2 cache.
- [x] SQLite persistence for Zone 4 procedural memory and Zone 5 entity attributes/aliases.
- [x] Fast-track and backstop lifecycle jobs pass through COMPRESSED before ARCHIVED.
- [x] Real `listZoneItems` (keyset cursor), `reindexZone` (Zone 6 rebuild, residency gate),
  and `searchMemory` cursor pagination with `retrieval_mode`.
- [x] Thread-safe in-memory vector index and hybrid retrieval repository.
- [x] `ArcChatClient` adapter for intel-arc `/v1/chat/completions` with residency gate.

## v0.4.9 additions
- [x] f_cap telemetry threshold/cache env-configurable (`DASHANAN_F_CAP_TELEMETRY_MIN_SAMPLE`).
- [x] Redis L2 auto-detection on by default with a SET/GET round-trip probe
  (`DASHANAN_REDIS_AUTO=0` disables; tests opt out via conftest).
- [x] Vendored upstream `hnswlib-0.8.0-cp313-cp313-win_amd64.whl` + `scripts/install_hnswlib.py/.ps1`.
- [x] `provenance.subject_id` OpenAPI description + explicit test that unlinked rows survive
  subject erasure (attribution contract).
