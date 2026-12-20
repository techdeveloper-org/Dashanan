# Production readiness checklist (v0.4.0, 2026-12-20)

Every line was verified by a test, a command or a measured run in this repo.

## Core engine (Shape A offline)
- [x] 8/8 zones healthy without network (`/readyz` returns ready=true, all adapters healthy)
- [x] SQLite durability (`DASHANAN_SHAPE_A_DB`): WAL, idempotent migrations, restart survival
- [x] Embeddings via intel-arc `/v1/embeddings` (all-minilm-l6-v2), retries + circuit breaker
- [x] Residency gate before every outbound embedding call (fail-closed)
- [x] Score-driven rotation sweep + OAQ-12 fast-track + OAQ-4 capacity/max-age backstop
- [x] Provenance outbox relay with retry (ADR-010/OAQ-8)
- [x] Zone 6 maintenance: re-embed on model change, drop archived/missing
- [x] AC-023 deterministic tie-break (newest updated_at, then lowest item_id)

## MCP surface
- [x] JSON-RPC 2.0 lifecycle: initialize -> notifications/initialized, nothing else before (-32002)
- [x] Tools: memory_remember, memory_recall, memory_forget (destructive), memory_stats
- [x] Every property described; explicit ToolAnnotations; isError vs protocol error split
- [x] Resource `dashanan://zones` (resources/list + resources/read)
- [x] Transports: stdio + Streamable HTTP (`POST /mcp`, 202 notifications, 413 cap, 400 parse)
- [x] Idempotency outcomes persisted across restarts (`DASHANAN_MCP_IDEMPOTENCY_FILE`)
- [x] Audit log with hashed actor (`DASHANAN_AUDIT_LOG`)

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
- [ ] Load-test p99 at sustained concurrency (not yet run)
- [ ] hnswlib optional backend exercised (package not installed here; flat path measured sufficient)

## Quality gates
- [x] Full suite with Docker: 1995 passed, 1 skipped (optional hnswlib parity test), 0 failed in 364 s
- [x] Hypothesis property tests (score range, cosine bounds, rotation, isolation)
- [x] AST layering fitness test (domain never imports infrastructure/api/mcp)
- [x] mypy strict: 0 issues in 112 source files
- [x] ruff: clean for src/dashanan (tests excluded; pre-existing test style findings remain)
- [x] Version aligned 0.4.0 (VERSION, pyproject, `dashanan.__version__`, MCP server version)

## Known open items
- AC-018, AC-019, AC-020 have no definition or citation anywhere in the repository (documented
  gap; the other 20 AC-001..AC-023 ids are cited in tests).
- Docker integration suite requires Docker Desktop running.
- Score rotation does not use `RotationEngine`'s timer wheel; archival uses the backstop.
- Shape A `access_count` fixed at 1; `f_cap=100` is HLD OAQ-20 [ASSUMED].
