# Elite prompt audit v3 (2026-12-20, v0.4.4 codebase)

Fresh line-by-line verification of `docs/elite/elite-completion-prompt.md` against the current
code. Every row was checked by reading the code or running a command; findings marked MISSING or
PARTIAL were then fixed (status column shows the state after this round's fixes).

Legend: DONE (verified), FIXED (was missing/partial, fixed in this round), PARTIAL (documented
residual).

## Section 1 - standing rules

| Rule | Finding before this round | Fix / evidence | Status |
|:--|:--|:--|:--|
| 1 AST layering | DONE | `tests/test_layering_fitness.py` | DONE |
| 2 property tests incl. Promote>Compress>Archive | PARTIAL: no threshold-order invariant test | added hypothesis/default assertion test in `tests/test_properties_elite.py` | FIXED |
| 3 honesty | DONE | measured numbers only | DONE |
| 4 security | PARTIAL: `/metrics` placeholder; no real metrics | real Prometheus registry + middleware (`api/metrics.py`, `MetricsMiddleware`), request counters/histograms exposed at `/metrics` | FIXED |
| 5 DPDP minimization + residency | PARTIAL: `getItem`/`batchGet` mirrored score terms | `_registered_item_to_model` now serves stored score terms | FIXED |
| 6 MCP protocol | PARTIAL: recall omitted provenance (`include_provenance` default true); recall items lacked token_count | `memory_recall` now returns token_count and a minimized provenance block (source_type, confidence, write_timestamp, change), toggle `include_provenance` default true | FIXED |
| 7 retrieval | PARTIAL: default vector backend was always flat (HLD wants HNSW at/above 1e4); no dimension validation; no adapter-calibrated cosine per model_id | default backend `auto` (flat < 1e4, HNSW >= 1e4); dimension checks in provider and vector/lexical index; `ArcEmbeddingProvider` exposes `cos_min`/`cos_max` calibration (env/file/script) and Shape A scoring inputs use it | FIXED |
| 8 language/perf/storage | PARTIAL: numpy cache float64 row-major (HLD asks float32 layout), no memory-footprint measurement; SQLite had no explicit secondary indexes; explicit `DASHANAN_SHAPE=A` not honoured | float32 cache matrix + `cache_nbytes` measurement in bench script; SQLite `CREATE INDEX IF NOT EXISTS` for hot query columns; `DASHANAN_SHAPE=A` forces Shape A | FIXED |
| 9 observability | PARTIAL: `/readyz` hardcoded 7 adapters (retrieval-index missing, no real probes) | `/readyz` probes all 8 zone adapters against the live stores (fetch probe tenant `_readyz`), reports healthy/degraded/down and `ready` | FIXED |

## Section 3 - phase details

| Phase item | Finding | Fix | Status |
|:--|:--|:--|:--|
| Phase 1: explicit `DASHANAN_SHAPE=A` | MISSING | honoured in `build_app_context` | FIXED |
| Phase 1: `/readyz` all 8 healthy | PARTIAL (7 hardcoded) | real 8-zone probe | FIXED |
| Phase 2: dimension mismatch rejected | MISSING | provider `expected_dimension` + vector/lexical index per-tenant dimension enforcement + tests | FIXED |
| Phase 2: batch write embedding | MISSING (no explicit test) | `/memory/write:batch` embeds and indexes every item; test added | FIXED |
| Phase 2: cosine calibration per model_id | MISSING | provider exposes calibrated `(cos_min, cos_max)` (env `DASHANAN_EMBEDDING_COS_MIN/MAX` or calibration file written by `scripts/calibrate_embeddings.py`), Shape A scoring uses it instead of 0..1 | FIXED |
| Phase 4: single-writer lock | MISSING | `LifecycleWorker.run_once` guarded by a run lock (overlapping sweeps serialised) | FIXED |
| Phase 5: float32 + memory footprint | PARTIAL | float32 numpy cache, `scripts/bench_vector_index.py --memory` reports cache bytes/vector | FIXED |
| Phase 6: e2e through real MCP transport | PARTIAL (in-process handle) | `scripts/e2e_offline_demo.py` can drive the stdio MCP server process (`--stdio`, default) and still calls intel-arc chat | FIXED |
| AC-023 eviction/ordering tie-break | DONE (verified) | retrieval tie-break implemented; Zone 2 backstop `_eviction_rank_key` already orders by (score, written_at, item_id) | DONE |

## Residual notes after v0.4.5

- `f_cap=100` remains the HLD OAQ-20 default until production telemetry is collected (calibration
  tooling measures and suggests a value).
- Redis L2 cache requires `redis-py` and a reachable Redis server (`DASHANAN_REDIS_URL`).
- `hnswlib` on Python 3.13 Windows is the pinned `chroma-hnswlib==0.7.6` fork.


## Verification run (v0.4.5)

- Real MCP stdio e2e (`scripts/e2e_offline_demo.py`): spawned `python -m dashanan.mcp`, initialize ->
  remember (indexed=true) -> recall (degraded=false, provenance present) -> intel-arc
  qwen-2.5-coder-3b answered "The launch code is cobalt." (2.88 s).
- Real embedding calibration measured live (`scripts/calibrate_embeddings.py` against intel-arc
  all-minilm-l6-v2): 20-text corpus, 190 pairs, cos_min -0.0755, cos_max 0.4468.
- Float32 numpy benchmark (`scripts/bench_vector_index.py`): n=10,000 dim=384 p50 2.589 ms
  (p99 4.628 ms, 225x reference), cache footprint 15,078 KB vs 15,000 KB raw float32 payload.
- Full test suite, mypy strict and ruff run at commit time (see CHANGELOG 0.4.5).


## Follow-up round 4 (v0.4.6): the three residual notes closed

- **f_cap (OAQ-20) is now adaptive**: `ShapeARotationRuntime.f_cap_resolution` resolves
  priority explicit > operator zone-config (`f_cap_configured`) > telemetry (>= 30 observed
  episodes with at least one read; `max(1, ceil(p95))`, cached 30 s) > default 100.
  `f_cap_resolution` reports the source (`explicit` / `config` / `telemetry` / `default`).
- **Redis L2 no longer needs redis-py**: a zero-dependency RESP2 client (`_MiniRedisClient`)
  is used when the `redis` package is absent (same GET/SET PX/SCAN/PING, AUTH/SELECT support),
  and composition auto-detects a reachable local Redis (opt-in `DASHANAN_REDIS_AUTO=1`,
  probe `redis://127.0.0.1:6379/0`, override `DASHANAN_REDIS_AUTO_URL`) before falling back to
  the in-process cache. Verified against Redis 7 both with redis-py and the builtin client.
- **Upstream hnswlib 0.8.0 built from source**: using the MSVC 2019 Build Tools found on the
  machine (`vcvars64.bat` + pip build), upstream `hnswlib-0.8.0-cp313-cp313-win_amd64.whl`
  installed; `hnsw_backend_info()` now reports provider `hnswlib` 0.8.0 with compiled
  `hnswlib.cp313-win_amd64.pyd`; the `[hnsw]` extra pins `hnswlib>=0.8.0` (chroma-hnswlib
  removed). Pure-Python fallback remains for machines without a compiler.
