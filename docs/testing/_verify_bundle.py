"""Re-verify every agent block in the bundle: deliverables exist, skills exist, task keywords met."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIB = Path(r"C:\Users\techd\Documents\workspace-spring-tool-suite-4-4.27.0-new\claude-global-library")
BUNDLE = sorted((ROOT / "docs" / "orchestration" / "bundle").glob("*.md"))

TASK_KEYWORDS: dict[str, list[str]] = {
    "reverse-engineering-analyst": ["d0-structural-inventory.json", "re-assessment-report.md", "re-assessment.json"],
    "static-analysis-engineer": ["d0-code-quality-report.json", "d0-enforcement-coverage-matrix.md"],
    "code-duplication-analyst": ["d0-duplication-report.json"],
    "architecture-conformance-auditor": ["d0-architecture-conformance-report.json"],
    "test-management-agent": ["d1-master-test-plan.md", "d1-risk-matrix.json"],
    "unit-testing-specialist": ["d2-unit-report.json"],
    "integration-testing-engineer": ["d2-integration-report.json"],
    "api-testing-engineer": ["d3-api-report.json"],
    "e2e-testing-engineer": ["d3-e2e-report.json"],
    "performance-testing-engineer": ["d3-performance-report.json"],
    "security-testing-engineer": ["d3-security-testing-report.json"],
    "acceptance-testing-bdd-engineer": ["d3-acceptance-matrix.json", "d3-acceptance-matrix.md"],
    "chaos-engineering-specialist": ["d4-chaos-report.json"],
    "python-backend-engineer": [],
    "hallucination-detector": ["phase-c-hallucination-report.json"],
    "context-faithfulness-engineer": ["phase-c-faithfulness-scorecard.json"],
    "reliability-auditor": ["rs-reliability-report.json"],
    "harness-evaluation-engineer": ["h-harness-eval-report.json"],
    "production-readiness-reviewer": ["ops1-prr-verdict.json"],
    "threat-modeling-specialist": ["f1-threat-model.json", "f1-threat_model_attestation.md"],
    "sast-engineer": ["f2-sast-report.json"],
    "secrets-detection-specialist": ["f2-secrets-report.json"],
    "dependency-vulnerability-analyst": ["f2-dep-vulnerabilities.json", "f2-sbom.cdx.json"],
    "api-security-auditor": ["f3-api-security-findings.json"],
    "auth-security-specialist": ["f3-auth-security-findings.json"],
    "crypto-security-specialist": ["f4-crypto-findings.json"],
    "security-compliance-mapper": ["f5-compliance-mapping.json"],
    "security-lead-auditor": ["f6-security_verdict.json"],
}


def main() -> None:
    """Print a per-agent verification table."""
    testing = ROOT / "docs" / "testing"
    existing = {p.name for p in testing.iterdir()}
    rows = []
    for part in BUNDLE:
        text = part.read_text(encoding="utf-8")
        starts = [m.start() for m in re.finditer(r"^AGENT: ", text, re.M)]
        for i, st in enumerate(starts):
            en = starts[i + 1] if i + 1 < len(starts) else len(text)
            block = text[st:en]
            name = re.search(r"^AGENT: (\S+)", block).group(1)
            skills_match = re.search(r"^skills: \[(.*?)\]$", block, re.M | re.S)
            skills = [s.strip() for s in skills_match.group(1).split(",")] if skills_match else []
            missing_skills = [
                s for s in skills
                if not (LIB / "skills" / s / "SKILL.md").is_file()
            ]
            agent_md_ok = (LIB / "agents" / name / "agent.md").is_file()
            deliverables = re.findall(r"(docs/testing/[\w\-]+\.(?:json|md|ndjson|sarif))", block)
            missing_deliverables = sorted({d.split("/")[-1] for d in deliverables if d.split("/")[-1] not in existing})
            task_req = TASK_KEYWORDS.get(name, [])
            missing_task = [t for t in task_req if t not in existing]
            rows.append(
                {
                    "agent": name,
                    "part": part.name,
                    "skills": len(skills),
                    "missing_skills": missing_skills,
                    "agent_md": agent_md_ok,
                    "missing_deliverables": missing_deliverables,
                    "missing_task_artifacts": missing_task,
                }
            )
    (ROOT / "docs" / "testing" / "_verify_bundle.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    for r in rows:
        flags = []
        if r["missing_skills"]:
            flags.append(f"SKILLS MISSING {r['missing_skills']}")
        if not r["agent_md"]:
            flags.append("agent.md MISSING")
        if r["missing_deliverables"]:
            flags.append(f"DELIVERABLES MISSING {r['missing_deliverables']}")
        if r["missing_task_artifacts"]:
            flags.append(f"TASK ARTIFACTS MISSING {r['missing_task_artifacts']}")
        print(f"{r['agent']:34s} skills={r['skills']:2d}  {'OK' if not flags else ' | '.join(flags)}")


if __name__ == "__main__":
    main()
