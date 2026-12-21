# Elite prompt audit v4 (2026-12-20, v0.4.6 -> v0.4.7)

Third full pass over `docs/elite/elite-completion-prompt.md` against the code. Items marked FIXED
were missing or partial in v0.4.6 and were closed in this round.

## Findings fixed in v0.4.7

| Area | Finding (v0.4.6) | Fix |
|:--|:--|:--|
| DPDP erasure (AC-013, Phase 1/5) | `DELETE /tenants/{t}/subjects/{s}` returned 503 `SERVICE_DEGRADED` without Postgres; Zone 1 and Zone 4 were unreachable even with Postgres | New offline `ShapeASubjectErasureService`: erases subject-linked working, episodic, procedural, semantic (edges + facts), entity, Zone 6 index, Zone 8 manifest rows/blobs + subject key (`destroy_key`) + Zone 8 subject index, and the subject index mapping; provenance chain kept intact. `provenance.subject_id` on writes now feeds a persistent (SQLite when enabled) subject->item index |
| MCP Streamable HTTP (rule 6) | Transport ignored `Origin`, `Accept`, never validated `Mcp-Session-Id`, had no `DELETE` session end, no JSON-RPC batch | Origin must be loopback (403 otherwise); Accept must allow JSON/event-stream (406 otherwise); non-initialize requests require the issued session id (400 missing / 404 unknown) and `DELETE /mcp` ends the session; JSON-RPC batches return arrays; empty batch 400 |
| Observability (rule 9) | Standalone `build_app_context` (e.g. `python -m dashanan.mcp`) had `metrics_registry=None`, so MCP tool calls were not counted; `create_app` replaced any injected registry | `build_app_context` creates the registry; `create_app` reuses it so API and MCP share counters |
| Docs sync (Phase 6) | README status still said v0.3.0 (2026-09-21); HLD carried no implementation status | README status updated to v0.4.7 and HLD header carries an implementation-status line pointing at the audit trail |

## Verified done (no change needed)

- AST layering fitness, hypothesis property tests (score bounds, rotation machine, tenant
  isolation, threshold ordering), red-first coverage across new tests.
- Security: structural tenant isolation, JWT scopes per route, BOLA/BOPLA tests, 413 body cap,
  429 + Retry-After write limiter, constant-time HMAC credential check, hashed-actor audit log
  (HTTP + MCP), deep-JSON 400 guard.
- MCP: strict initialize-first lifecycle (-32002), tools with described properties and explicit
  annotations, isError vs protocol error split, `memory_forget`, `dashanan://zones` resource,
  minimized provenance in recall, persisted idempotency outcomes (file), audit log.
- Retrieval: greedy value-density assembly with 262144 cap, provenance travels by default, RRF
  k=60, BM25 k1=1.5/b=0.75, candidate_k=100, AC-023 tie-break in retrieval and eviction
  ordering, adapter-calibrated cosine metadata, model_id recorded with rebuild on model change,
  flat exact below 10,000 and HNSW at/above (upstream hnswlib 0.8.0 built from source).
- Lifecycle: single-writer worker lock, TTL eviction, promotion-before-eviction (AC-018),
  RotationEngine timer wheel with write-path scheduling, OAQ-12 fast-track, OAQ-4 backstop,
  provenance outbox relay, Zone 6 maintenance.
- Hardening/perf: 413/429/400-depth, residency gate fail-closed at provider, numpy float32 fast
  path with measured p50/p99 and cache memory, Redis L2 with builtin RESP fallback + opt-in
  auto-detect, SQLite WAL + idempotent migrations + indexes + working/episodic/semantic/
  provenance/manifest/access/subject persistence.
- Evidence: AC-001..AC-023 all cited with executable tests, SRS definitions in the matrix, real
  stdio MCP e2e with intel-arc chat answer, Docker integration suite green.

## Residual partials (as of v0.4.7 -- all closed in v0.4.8, see below)

1. `TaskRelevance` / `UserAffinity` cosine inputs are `None` in the Shape A write/rotation
   scoring path (no query/session embeddings are persisted per item yet), so those two terms
   evaluate at their cold-start defaults; the adapter calibration plumbing is in place and used
   when cosines are supplied.
2. The NumPy fast path stores a contiguous float32 row-major matrix (not literal
   structure-of-arrays); measured p50 2.589 ms at 10k x 384 with cache memory reported.
3. `pytest-benchmark` harness records timings but does not encode before/after comparisons or
   hard budget assertions; budget evidence lives in the bench scripts/docs tables.
4. MCP idempotency outcomes persist to disk only when `DASHANAN_MCP_IDEMPOTENCY_FILE` is set
   (in-process dict otherwise).
5. Rate limiting applies to write routes (`POST /memory/write`, `/memory/write:batch`); reads are
   not rate-limited.
6. OWASP API Top 10 is covered by targeted tests (BOLA, BOPLA, body cap, deep JSON, limit,
   residency) rather than a full ten-category penetration test.
7. Offline erasure attributes data via `provenance.subject_id`, entity/semantic subject keys and
   manifest `subject_id`; rows written without any subject link cannot be attributed.


## Follow-up round 6 (v0.4.8): residual partials closed

1. **TaskRelevance / UserAffinity real cosines**: `SessionEmbeddingStore` keeps running
   per-(tenant, session, model) query-embedding means (SQLite-persisted when Shape A DB is set).
   After assembly, `MemoryOrchestrator._persist_query_terms` computes the raw calibrated cosine
   between query embedding and each item's stored vector (never the RRF rank) plus the session
   affinity cosine against the mean of other sessions, and persists them via
   `update_score_terms` on episodic/working/semantic/procedural stores. Rotation scoring honours
   the persisted terms and `score:explain` merges them for episodic items.
2. **NumPy layout**: float32 matrix is column-major (`order="F"`), i.e. each coordinate is
   contiguous across vectors (structure-of-arrays); asserted in tests.
3. **Budget assertions**: `tests/test_remaining_partials.py` measures median latencies and
   asserts HLD 12E budgets (vector search < 20 ms at n=1000, lexical assemble < 150 ms).
4. **MCP idempotency persistence**: `idempotency_path_from_env()` defaults the idempotency file
   to `<DASHANAN_SHAPE_A_DB>.mcp-idempotency.json` when the Shape A DB is configured (explicit
   `DASHANAN_MCP_IDEMPOTENCY_FILE` still wins); replay across server instances tested.
5. **Read rate limiting**: `DASHANAN_READ_RATE_CAPACITY` / `..._REFILL_PER_SECOND`
   (defaults 600 / 20 per second) applied to `context:read` routes with 429 + Retry-After while
   write limits stay independent.
6. **OWASP API Top 10**: explicit one-per-category tests in `tests/test_owasp_api_top10.py`
   (BOLA, broken auth, BOPLA, resource consumption, BFLA, mass assignment, SSRF/residency,
   misconfiguration + security headers middleware, inventory protection, unsafe upstream
   consumption).
7. **Erasure attribution**: writes also attribute items via `entity_refs` subject roles
   (including offline Zone 3/5 writes) and MCP `memory_remember` accepts an optional
   `subject_id`; both tested through the offline erasure cascade.


## Follow-up round 7 (v0.4.9): platform/dependency constraints eased

- **f_cap telemetry threshold is operator-configurable**:
  `DASHANAN_F_CAP_TELEMETRY_MIN_SAMPLE` (default 30, >= 1) and
  `DASHANAN_F_CAP_TELEMETRY_CACHE_SECONDS` (default 30) control when telemetry drives f_cap;
  a small read sample can drive it when configured (test with threshold 1 -> f_cap 3).
- **Redis L2 auto-detection is on by default**: the reachability probe now performs a real
  SET/GET round-trip (a plain PING can succeed on a password-protected server whose commands
  then fail with NOAUTH); `DASHANAN_REDIS_AUTO=0` disables it, `DASHANAN_REDIS_AUTO_URL`/
  `DASHANAN_REDIS_URL` override the target. Unit tests opt out via `tests/conftest.py` so they
  stay deterministic; live Redis tests cover both default-on and disabled paths.
- **hnswlib install without a compiler**: upstream `hnswlib-0.8.0-cp313-cp313-win_amd64.whl`
  is vendored under `vendor/wheels/`; `scripts/install_hnswlib.py` (and `.ps1`) installs the
  matching wheel first, falls back to a source build, and otherwise reports the pure-Python
  HNSW fallback. Verified wheel presence in tests.
- **Erasure attribution contract documented and tested**: `provenance.subject_id` now carries an
  OpenAPI description explaining it is the erasure-attribution link; a write with no subject
  link is explicitly asserted to survive subject erasure (never guessed).
