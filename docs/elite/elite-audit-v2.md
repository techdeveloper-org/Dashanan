# Elite prompt audit v2 (2026-12-20)

Line-by-line verification of `docs/elite/elite-completion-prompt.md` against the
repository. Every status below was checked by reading the code/tests or running
a command; nothing is assumed.

Legend: DONE = verified, PARTIAL = partially met, MISSING = not present.

## Section 1 - standing rules

| # | Requirement | Status | Evidence |
|:--|:--|:--|:--|
| 1 | AST layering test: domain/ never imports infrastructure/ | MISSING | no test parses imports with `ast`; grep found no fitness test |
| 2 | Red-first + positive/negative/edge + hypothesis property tests | PARTIAL | red-first tests exist; hypothesis installed but 0 tests use it |
| 3 | Honest measured numbers | DONE | benchmark scripts + measured rows in `ac-evidence-matrix.md` |
| 4 | Fail-closed security: structural tenant isolation, JWT scope, 413, 429 + Retry-After, constant-time compare, audit log | PARTIAL | isolation/JWT/413/constant-time done; API writes are NOT rate limited (`ProvenanceWriteGate` is never called by `api/app.py`); audit log missing |
| 5 | DPDP: minimization, erasure, residency gate before every outbound embedding call, default local | PARTIAL | gate wired in app assemble + index + MCP; `ArcEmbeddingProvider` itself has no gate/retry/breaker |
| 6 | MCP protocol: lifecycle exact, capabilities match, tools + annotations, isError vs protocol error, persisted idempotency, stdio + Streamable HTTP, resources `dashanan://zones`, audit log | PARTIAL | tools + annotations + isError split + stdio done; `memory_forget` MISSING; resources MISSING; Streamable HTTP MISSING; requests before `initialize` not rejected; idempotency store in-memory only; audit log MISSING |
| 7 | Retrieval: budget cap 262144, provenance travels, RRF k=60, adapter-calibrated cosine, model_id per vector, flat<1e4/HNSW>=1e4, BM25 k1=1.5 b=0.75, candidate_k=100, AC-023 tie-break newest updated_at then item_id | PARTIAL | cap, RRF, BM25 params, candidate_k=100, model_id done; HNSW switch MISSING; AC-023 `updated_at` tie-break MISSING; cosine calibration not implemented in Shape A score path (engines exist) |
| 8 | Language/perf: Python core, numpy fast path + parity, reference path, native only if measured, Shape A SQLite (WAL, idempotent migrations), no GPU code in Dashanan | PARTIAL | numpy fast path + parity done (float64 row-major, not float32 SoA); SQLite Shape A MISSING (in-memory only); no native code needed (measured 2.24 ms p50 @10k) |
| 9 | Observability: structured logs, /metrics, /healthz, /readyz, measure assemble/search/write p99 under load | PARTIAL | endpoints + structured logs + bench scripts p50/p99 done; load-test p99 not done |

## Section 2 - gap register

| Gap | Status | Notes |
|:--|:--|:--|
| G1 Shape A offline adapters + SQLite persistence | PARTIAL | in-memory adapters + /readyz healthy done; SQLite persistence across restart MISSING |
| G2 EmbeddingProvider + Zone 6 auto-index | PARTIAL | ArcEmbeddingProvider + wiring done; retry/circuit-breaker + model-change rebuild MISSING |
| G3 MCP server | PARTIAL | stdio tools done; missing items listed in row 6 |
| G4 Lifecycle workers | PARTIAL | TTL sweep + score rotation + capacity/max-age backstop done; OAQ-12 fast-track (<64 tokens), outbox relay, index maintenance MISSING |
| G5 Hardening | PARTIAL | 413 + residency gate done; API 429 wiring, audit log, BOLA/deep-JSON tests missing |
| G6 Performance | PARTIAL | numpy fast path + benchmarks done; HNSW switch, pytest-benchmark harness, load p99 missing |
| G7 Evidence/docs | PARTIAL | AC matrix + Docker-green suite done; AC ids are citation-based (no title catalogue), acceptance tests dir missing, version mismatch (`__init__.py` 0.1.0 vs pyproject/VERSION 0.3.0) |

## Section 3 - phases

| Phase | Status | Remaining |
|:--|:--|:--|
| 1 Shape A | PARTIAL | SQLite adapter + restart persistence tests + parity tests |
| 2 Embeddings | PARTIAL | provider retry/breaker, model-change rebuild, dimension-mismatch + residency + batch write tests |
| 3 MCP | PARTIAL | forget tool, resources, Streamable HTTP, init-order gate, audit log, HTTP smoke |
| 4 Lifecycle | PARTIAL | fast-track 64-token archive, outbox relay, index maintenance, restart-safe tests |
| 5 Hardening + perf | PARTIAL | API 429 + Retry-After, BOLA/deep JSON tests, HNSW, pytest-benchmark |
| 6 Acceptance/docs | PARTIAL | tests/acceptance matrix, LLM-answer e2e, readiness checklist, version bump, mypy/ruff |

## Section 4 - definition of done

| Item | Status |
|:--|:--|
| 8/8 zones healthy offline | DONE (`/readyz` verified live) |
| MCP installable + registered in Claude Code | PARTIAL (docs + stdio work; HTTP transport missing) |
| Every AC executable test + property + adversarial + concurrency + restart suites | PARTIAL (no property tests, no restart tests, no acceptance dir) |
| Security review pass (BOLA/BOPLA, JWT, body/rate, residency, audit logs) | PARTIAL |
| Measured benchmarks committed | DONE (scripts: bench_vector_index, bench_api) |
| Docs synced + version bumped | PARTIAL (version mismatch; CHANGELOG unreleased only) |
| mypy strict + ruff clean | MISSING (mypy: 32 errors in 6 files; ruff: 105 findings) |

## Fix order (tracked)

1. AST layering test + hypothesis property tests
2. Version sync/bump + mypy/ruff clean
3. MCP: forget, resources, Streamable HTTP, init-order gate, audit log
4. Lifecycle: OAQ-12 fast-track, outbox relay, index maintenance
5. Embedding provider retry/breaker + model-change rebuild
6. Vector AC-023 tie-break + optional hnswlib switch + pytest-benchmark
7. API 429 + Retry-After, BOLA/deep JSON tests
8. SQLite Shape A persistence
9. tests/acceptance + LLM-answer e2e + production-readiness checklist


## Resolution log (2026-12-20, v0.4.0)

All fix-order items were implemented and verified (see CHANGELOG [0.4.0]):

1. AST layering test `tests/test_layering_fitness.py`; hypothesis properties `tests/test_properties_elite.py`.
2. Version aligned to 0.4.0; mypy strict clean (112 files); ruff check clean (tests/scripts excluded; pre-existing test style findings remain).
3. MCP: memory_forget, resource dashanan://zones, Streamable HTTP transport, strict initialize-first gate, audit log, persisted idempotency (tests: test_dashanan_mcp_elite.py, test_dashanan_mcp_http.py).
4. Lifecycle: OAQ-12 fast-track, provenance outbox relay, index maintenance (test_lifecycle_elite.py).
5. Embedding provider retry/circuit breaker/residency gate; gate moved to domain/residency_gate.py.
6. AC-023 tie-break in vector/lexical/hybrid; optional hnswlib adapter (hnswlib not installed: parity test skipped); pytest-benchmark harness.
7. API 429 + Retry-After; deep-JSON 400 guard; BOLA/BOPLA tests (test_api_security_elite.py).
8. SQLite Shape A persistence (DASHANAN_SHAPE_A_DB, WAL, idempotent migrations; test_sqlite_shape_a.py).
9. tests/acceptance/test_acceptance_matrix.py; scripts/e2e_offline_demo.py verified live with intel-arc; docs/elite/production-readiness.md.

Remaining honest gaps after v0.4.0: AC-018/019/020 undefined in repo; hnswlib not installed; load-test p99 at concurrency not run; ruff on tests/ has 202 pre-existing findings; score rotation does not use the timer wheel (backstop handles archival).


## Follow-up round 2 (2026-12-20, post-v0.4.0)

The remaining gaps listed above were closed after finding the AC definitions in `SRS.md`
(repo root, not under `docs/`):

- AC-018 implemented: `make_working_promotion_job` commits the Zone 2 write, publishes
  `memory.promoted`, then evicts from Zone 1 in that order; promotion reads without the
  expiry sweep so a promoted item is never TTL-evicted first. Tests:
  `tests/test_ac018_ac019_ac020.py`.
- AC-019 implemented: `domain/identifier_tokenizer.py` tokenizes Aadhaar (Verhoeff), PAN and
  Luhn-valid card numbers with `[REGULATED:<kind>:<hash12>]` tokens before any persistence in
  `POST /memory/write` and MCP `memory_remember`; surrounding text stays unredacted. API
  episodic/working writes now also record a provenance record.
- AC-020 test: `score:explain` returns terms in [0,1] and weights summing to 1 (per-term
  contributions remain a pre-existing placeholder).
- HNSW: pure-Python HNSW fallback (`_PyHnswGraph`) plus `SwitchingVectorIndex` (flat below
  10,000 vectors/tenant, HNSW at/above); hnswlib remains optional.
- Load test: `scripts/load_test_api.py` measured 16 workers x 25 iterations (1200 requests,
  0 errors, 193.6 req/s; lexical-only assemble p99 91 ms; embeddings 8-worker assemble p99
  177 ms vs 150 ms SLO).
- Access counts: `InMemoryEpisodicRepository.record_access/access_count`, incremented by
  orchestrator reads and used by the rotation sweep; `DASHANAN_EPISODIC_F_CAP` env override.
- ruff clean across `src`, `tests`, `scripts`; the `infra` stray file was removed.

Remaining honest gaps: hnswlib C++ path untested here; assemble p99 with real embeddings under
8-way concurrency exceeds the 150 ms SLO; access_count not persisted; rotation sweep has no
timer wheel; `score:explain` per-term values are a placeholder mirror.


## Follow-up round 3 (2026-12-20, v0.4.2)

- hnswlib C++ path is now installed (via `chroma-hnswlib` 0.7.6, module `hnswlib`) and exercised
  by the tests (`hnsw_backend() == "hnswlib"`); pure-Python fallback retained.
- L1 tenant-prefixed query-embedding cache in `ArcEmbeddingProvider` (TTL 300 s, LRU 1024 per
  HLD 12E); embeddings load test assemble p99 dropped from 177 ms to 82.7 ms (inside the
  150 ms SLO).
- Rotation sweep now runs on `RotationEngine` + `RotationTimerWheel` through
  `ShapeAEpisodicCandidatePort` / `ShapeAEpisodicTransitionPort`; deadlines are scheduled from
  the episode's write instant, overdue items pop on the same sweep, `memory.compressed` is
  published with generation/original/compressed tokens.
- SQLite Shape A persists access counts and compression generations across restarts.
- `score:explain` serves real per-term values computed at write time through
  `_score_terms_for_write` (recency, frequency, importance, user affinity, task relevance,
  provenance confidence) and the write score is the composite `MemoryScore.value`.
- API audit middleware logs every HTTP route (timestamp, route, hashed actor, outcome) via
  `DASHANAN_AUDIT_LOG`.


## Follow-up round 4 (2026-12-20, v0.4.3)

- **Working Memory is durable in Shape A too**: `SqliteWorkingMemoryRepository` persists the
  in-memory LRU sessions to the shared SQLite file (`working_items` table); restart restores
  items and LRU order, deletes/evictions persist.
- **L2 assembled-context cache (HLD 12E)**: `AssembledContextCache` (tenant-prefixed key,
  TTL 5 s with +-10% jitter, LRU 1024, non-degraded results only) wired into
  `POST /context/assemble`.
- **Write-path rotation scheduling**: shared `ShapeARotationRuntime` lives on the AppContext;
  `POST /memory/write` and MCP `memory_remember` schedule the deadline immediately after the
  provenance record is written, so the engine wheel holds it before the next sweep.
- **Operator configuration**: `ZoneConfigEntry` / `ZoneConfigModel` gain `f_cap` (GET/PUT
  `/zones/{zone}/config`); the rotation runtime reads per-tenant `compress_threshold`,
  `max_age_seconds` and `f_cap` from the ZoneConfigStore; the write-time MemoryScore and
  `score:explain` use the tenant's ScoringConfigStore weights (AC-017).
- **MCP HTTP 413 race fixed**: the server drains an oversized declared body in chunks before
  answering 413, eliminating the connection-reset race (15/15 repeated runs).


## Follow-up round 5 (2026-12-20, v0.4.4)

- **f_cap (HLD OAQ-20) evidence path**: `domain/f_cap_calibration.py` turns observed access counts
  into `suggested_f_cap = max(1, ceil(p95))`; `AccessCountSample` comes from the persisted
  `episode_access` rows; `scripts/calibrate_f_cap.py --db <sqlite>` prints the report and apply
  hint; zone defaults expose HLD starting values (Working 20, Episodic 100). Measured on the
  local load test (synthetic workload): 85 episodes, min 1, p50 1, p95 4, max 4, mean 1.32 ->
  suggested f_cap 4. Production telemetry is still required to lock the default; the operator
  applies the suggestion via PUT zone config or `DASHANAN_EPISODIC_F_CAP`.
- **Shape B Redis L2 cache implemented**: `RedisAssembledContextCache` (redis-py, JSON
  serialization of AssemblyResult, tenant-prefixed keys, 5 s TTL +/- 10% jitter, graceful cache
  miss/skip on Redis errors) selected when `DASHANAN_REDIS_URL` is set, fallback to the
  in-process cache otherwise; tested against a real Redis 7 container on port 6380 plus a fake
  client unit suite (6 tests).
- **hnswlib provenance verified and pinned**: `hnsw_backend_info()` reports provider
  `chroma-hnswlib` 0.7.6, compiled module `hnswlib.cp313-win_amd64.pyd`, and required API
  presence; the `[hnsw]` extra is pinned to `chroma-hnswlib==0.7.6`; tests assert the compiled
  provider when hnswlib is importable and keep the pure-Python fallback path.
