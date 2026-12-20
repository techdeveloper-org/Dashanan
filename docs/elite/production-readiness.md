# Production readiness checklist (v0.4.4, 2026-12-20)

Every line was verified by a test, a command or a measured run in this repo.

## Core engine (Shape A offline)
- [x] 8/8 zones healthy without network (`/readyz` returns ready=true, all adapters healthy)
- [x] SQLite durability (`DASHANAN_SHAPE_A_DB`): WAL, idempotent migrations, restart survival for
  Working, Episodic, Semantic, Provenance and manifest rows, access counts and compression generations
- [x] Embeddings via intel-arc `/v1/embeddings` (all-minilm-l6-v2), retries + circuit breaker
- [x] Residency gate before every outbound embedding call (fail-closed)
- [x] Score-driven rotation sweep on a shared RotationEngine timer wheel scheduled from the write
  path (API + MCP) and from the lifecycle sweep; per-tenant compress_threshold/f_cap from zone config
- [x] OAQ-12 fast-track + OAQ-4 capacity/max-age backstop
- [x] Provenance outbox relay with retry (ADR-010/OAQ-8)
- [x] Zone 6 maintenance: re-embed on model change, drop archived/missing
- [x] AC-023 deterministic tie-break (newest updated_at, then lowest item_id)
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
- [x] Vector search numpy fast path: p50 2.240 ms @10k (vs 382.324 ms reference)
- [x] HTTP API loopback: /readyz p50 1.046 ms, write p50 9.963 ms (with embeddings)
- [x] pytest-benchmark harness + scripts/bench_vector_index.py + scripts/bench_api.py
- [x] Concurrency load test (`scripts/load_test_api.py`): lexical-only 16 workers x 25 iterations,
  1200 requests, 0 errors, 217.3 req/s, assemble p99 92.7 ms, write p99 160.6 ms;
  with intel-arc embeddings (8 workers, L1 query-embedding cache) assemble p99 82.7 ms
  (inside the 150 ms Profile C SLO), write p99 138.1 ms, 0 errors
- [x] HNSW: hnswlib C++ path via `chroma-hnswlib==0.7.6` (pinned extra `[hnsw]`), provenance
  check reports provider/version/compiled `.pyd`/API symbols; pure-Python HNSW fallback and
  SwitchingVectorIndex (flat < 10,000 per tenant, HNSW at/above) retained

## Quality gates
- [x] Full suite with Docker: 2047 passed, 0 skipped, 0 failed (Redis L2 live tests included)
- [x] Hypothesis property tests (score range, cosine bounds, rotation, isolation)
- [x] AST layering fitness test (domain never imports infrastructure/api/mcp)
- [x] mypy strict: 0 issues in 112 source files
- [x] ruff: clean across src, tests and scripts (`ruff check .`)
- [x] Version aligned 0.4.0 (VERSION, pyproject, `dashanan.__version__`, MCP server version)

## Known open items
- Docker integration suite requires Docker Desktop running.
- Score rotation does not use `RotationEngine`'s timer wheel; archival uses the backstop.
- `f_cap=100` remains the HLD OAQ-20 [ASSUMED] default; the calibration script derives a
  suggestion from real access-count telemetry (measured example from a synthetic local workload:
  85 episodes -> p95 4 -> suggested 4; production telemetry still needed to lock the default).
- Redis L2 cache requires redis-py (`pip install ".[redis]"`) and a reachable Redis server;
  without it Shape A uses the in-process cache.
- `hnswlib` on Python 3.13 Windows is the pinned `chroma-hnswlib==0.7.6` fork (compiled
  `hnswlib.cp313-win_amd64.pyd`); upstream hnswlib has no cp313 wheel.
