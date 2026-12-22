# Production-readiness artefacts (Ops.2–Ops.5) — Dashanan

Status: **RATIFIED v1.0 (2026-12-22)** — the machine-readable mirror of this document is
`docs/operations/slo.json` (validated by `tests/test_operations_slo_ratified.py`).
Tier 1 (embeddable library + local service); no production deployment exists yet, so the
deployer ratifies and may TIGHTEN a target (loosening one needs a new version of the JSON).
The set was absent at the start of the 2026-12-22 verification run (gap **G-09**).

## 1. Service-level objectives (to be ratified by the deployer)

| SLI | Definition (measured at the caller) | Proposed SLO | Error budget (30 d) |
|---|---|---|---|
| Availability | `1 − (5xx responses / total responses)` on `POST /context/assemble` + `POST /memory/write` | 99.9 % | 43.2 min |
| Latency | proportion of `/context/assemble` requests ≤ 500 ms (p95), `/memory/write` ≤ 300 ms (p95) | 99 % of requests within the target | 7.2 h of breach time |
| Durability | `POST /memory/write` receipts later readable via `GET /writes/{id}` | 100 % of `202` receipts | zero tolerance |
| Erasure | DPDP subject-erasure cascade completes within the job's own SLA once accepted (`202`) | 100 % of accepted jobs complete | zero tolerance |
| Degraded-mode correctness | when a dependency is down the response still carries `degraded` / `degraded_zones` (AC-022) | 100 % | zero tolerance |

Measured local baseline (2026-12-22, laptop, in-process): `/context/assemble` p50 21 ms,
p95 45 ms; 16-worker loopback load test: p95 160 ms (Redis L2 down) / 228 ms (Redis L2 up),
0 errors — recorded in `docs/testing/perf-baseline.json`.

## 2. Alerting (multi-window, multi-burn-rate)

| Alert | Condition | Page / ticket |
|---|---|---|
| Fast burn | 2 % of the 30-day budget consumed in 1 h (burn rate > 14.4) | page |
| Slow burn | 5 % consumed in 6 h (burn rate > 6) | page |
| Ticket burn | 10 % consumed in 3 days (burn rate > 1) | ticket |
| Dependency breaker open | `dashanan_postgres_available == 0` for 2 min, or a vector/lexical adapter breaker open | ticket; page if > 10 min |
| Ready probe failing | `/readyz` returns 503 for 2 consecutive probes | page |
| Write rejection spike | `503 WRITE_REJECTED_NOT_DURABLE` rate > 0.1 % over 5 min | page |
| Readiness debt | any `docs/testing/` gate still FAIL as a release approaches | ticket |

Metrics already exposed: `GET /metrics` (Prometheus text — `dashanan_postgres_available`,
`dashanan_reindex_items`, plus the registry's own series).

## 3. Runbook (condensed)

1. **Deploy**: build from a tagged commit; run migrations through
   `dashanan.infrastructure.migration_runner` (applies the 8 zone schemas + the per-zone
   least-privilege DB roles); confirm `/readyz` = 200 and `/metrics` shows Postgres up.
2. **Rollback**: redeploy the previous image; `migration_runner` migrations are additive —
   the current schema is safe for the previous image; never drop a zone schema in a rollback.
3. **Incident triage order**: `/readyz` per-zone adapter map → breaker state in logs →
   Postgres pool (`POOL_EXHAUSTED` / `POSTGRES_UNAVAILABLE` codes) → Redis L2 (cache is
   optional; a miss is never an outage) → Qdrant/OpenSearch (degrade to empty, never 500).
4. **DPDP erasure incident**: revoke the subject key (Zone 8 crypto-shredding) first, then
   verify the provenance chain hashes still validate (AC-013), then notify — CERT-In within
   6 h of noticing and the DPDP Board within 72 h (independent clocks).
5. **Secret exposure**: revoke → rotate → history rewrite → investigate access logs →
   document. Never rewrite history before revoking.
6. **Degraded mode**: verify the response carries `degraded: true` + `degraded_zones`
   (AC-022) and that added latency stays within the 500 ms budget over the non-degraded p99.

## 4. Disaster recovery (proposed)

| Data | Backup | RPO | RTO | DR tier |
|---|---|---|---|---|
| Postgres (zones 2/3/5/7 + manifests) | nightly `pg_dump` + WAL archiving | ≤ 15 min | ≤ 4 h | warm standby |
| S3/MinIO object store (Zone 8 blobs) | bucket versioning + cross-region replication | ≤ 1 h | ≤ 4 h | backup/restore |
| Redis (Zone 1 / assembled-context L2) | **no backup** — cache only; a cold start is correct | n/a | n/a | none |
| Qdrant / OpenSearch (Zone 6 projections) | rebuildable from source via `POST /zones/6-retrieval-index/reindex` | n/a | ≤ 2 h | rebuild-on-restore |

WAL durability is already tested (`test_sqlite_wal_replays_when_restarting_from_uncheckpointed_copies`)
and the object-store write path is exercised by the Shape-B integration suite.

## 5. On-call and escalation (to be staffed)

- **Tier 1 (page)**: availability / latency burn alerts, ready-probe failure, write-rejection spike.
- **Tier 2**: zone adapter down for > 10 min, Postgres pool exhaustion, breaker stuck open.
- **Tier 3 (vendor/owner)**: crypto-shredding / erasure correctness, DPDP or CERT-In reporting decisions.
- Escalation path for an automated gate that fails 3 times (ADR-9): the pipeline stops and
  pages the human owner with the RCA, never looping a 4th time.

## 6. Readiness-debt register (open items carried out of the 2026-12-22 run)

| id | Debt | Owner | Reclassifies to blocking when |
|---|---|---|---|
| R-1 | ~~ADR-004 / ADR-019 gRPC transport deferred~~ **CLOSED** — ratified amendment `docs/adr/ADR-004-019-rest-gateway-only-amendment.md`; ADR drift now 0/21 | architecture | revisit when a non-Python host or a p95 bandwidth bottleneck appears |
| R-2 | ~~external chat-runner leg unproven~~ **CLOSED** — `tests/test_e2e_offline_demo_stub_runner.py` runs `scripts/e2e_offline_demo.py` end to end (MCP stdio → remember → recall → memory_ask) against a deterministic local stub of `/v1/embeddings` + `/v1/chat/completions` | engineering | re-run against the real intel-arc runner when one is available |
| R-3 | ~~SLO set was a proposal~~ **CLOSED** — ratified `docs/operations/slo.json` v1.0 (SLIs, error budgets, multi-window burn-rate alerts, DR table, on-call ladder) enforced by `tests/test_operations_slo_ratified.py` | deployer | tighten when real traffic exists |
| R-4 | ~~CERT-In 180-day retention only documented~~ **CLOSED** — CI uploads test/SAST/secret-scan/SBOM evidence with `retention-days: 180` | deployer | first production deploy |

Closed since the 2026-12-22 verification run: G-01 coverage (95.12 %), G-02 API contract (114/114),
G-03 AC matrix, G-04 SAST/secret-scan CI jobs, G-05 dev pygments, G-06 perf gate, G-07 chaos suite,
G-08 MCP stdio leg, G-09 ops artefacts, G-10 spec-drift guard, G-11 RS (0.9876), G-12 D.1.5 oracles,
G-13 active F.3 probes, G-14 idempotency 409, G-15 arch metrics + clone density, G-16 mutation (97 %).
