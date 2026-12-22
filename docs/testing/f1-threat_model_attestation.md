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
