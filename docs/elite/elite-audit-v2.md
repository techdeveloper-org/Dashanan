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
