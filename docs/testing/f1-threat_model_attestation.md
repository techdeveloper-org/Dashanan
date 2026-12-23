# F.1 Threat-model attestation

| Field | Value |
|---|---|
| Framework | STRIDE + LINDDUN overlay for PII flows |
| Analyst | `threat-modeling-specialist` (executed 2026-12-22) |
| Date | 2026-12-22 |
| Trust boundaries modelled | 12 (network→API, API→Postgres, API→Redis L2, API→Qdrant/OpenSearch, API→S3, MCP stdio, MCP HTTP multi-tenant, Zone-8 crypto keys, host-AI↔memory, write/provenance path, idempotency binding, error surface) |
| Threats enumerated | 16 (CRITICAL 0 · HIGH 4 · MEDIUM 8 · LOW 4 · INFO 0) |
| Open threats (not mitigated/accepted) | **0** |
| Verdict | **APPROVED** |

Every HIGH/MEDIUM threat carries a mitigation AND the executed test that proves it
(see `f1-threat-model.json` → `threats[].evidence`). No live probing was performed from
this agent — scope is the local repository + local compose stack.

## Blocking-threat table

| Threat | Description | Severity | CVSS v4.0 base | Status | Evidence |
|--------|-------------|----------|----------------|--------|----------|
| TH-01 | Stolen or forged bearer token | HIGH | 9.3 | mitigated | tests/test_f3_active_security_probes.py |
| TH-03 | Tenant A reads tenant B item (BOLA) | HIGH | 7.1 | mitigated | tests/test_f3_active_security_probes.py |
| TH-10 | Non-loopback Origin or unknown tenant on the HTTP transport | HIGH | 8.6 | mitigated | tests/test_mcp_http_multi_tenant.py, tests/test_audit_v13_fixes.py |
| TH-11 | Ciphertext recoverable after subject erasure | HIGH | 5.7 | mitigated | tests/test_d15_independent_oracles.py, tests/integration/test_zone8_crypto_shredding_adversarial.py |

No threat is unmitigated, so the blocking set is empty (`blocking_threats: []`).
