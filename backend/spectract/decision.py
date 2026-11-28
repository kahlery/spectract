"""The transparent rule set that turns evidence + a strictness profile into JUDGE or TRUST."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

from .models import (
    DECIDED_ARTIFACTS,
    SEVERITY_ORDER,
    Analysis,
    ArtifactType,
    ArtifactVerdict,
    CheckReport,
    Evidence,
    EvidenceKind,
)

A = ArtifactType

# Reproducible evidence each artifact needs before it can be trusted: (check, artifact the evidence is about).
TRUST_REQUIREMENTS: dict[ArtifactType, list[tuple[str, ArtifactType]]] = {
    A.SPECIFICATION: [("spec_structure", A.SPECIFICATION)],
    A.PLAN: [("traceability", A.PLAN)],
    A.TASKS: [("traceability", A.TASKS)],
    A.TESTS: [("test_rerun", A.TEST_RESULTS), ("mutation", A.TESTS), ("ac_tested", A.TESTS), ("antipatterns", A.TESTS)],
    A.CODE: [("test_rerun", A.TEST_RESULTS), ("coverage", A.CODE), ("antipatterns", A.CODE), ("ruff", A.CODE),
             ("mypy", A.CODE)],
    A.TEST_RESULTS: [("test_rerun", A.TEST_RESULTS)],
    A.DOCUMENTATION: [("doc_consistency", A.DOCUMENTATION)],
}
# Without running the merge request's code only static evidence exists: traceability, AST checks, ruff and mypy.
# Test results cannot be confirmed at all then, so they always go to a human.
STATIC_TRUST_REQUIREMENTS: dict[ArtifactType, list[tuple[str, ArtifactType]]] = {
    **TRUST_REQUIREMENTS,
    A.TESTS: [("ac_tested", A.TESTS), ("antipatterns", A.TESTS)],
    A.CODE: [("antipatterns", A.CODE), ("ruff", A.CODE), ("mypy", A.CODE), ("complexity", A.CODE)],
}

# Artifacts whose correctness is a matter of meaning and therefore depends on the semantic (LLM) checks.
SEMANTIC_ARTIFACTS = {A.SPECIFICATION, A.CODE, A.TESTS, A.DOCUMENTATION}


@lru_cache
def load_profiles() -> dict[str, dict]:
    return yaml.safe_load((Path(__file__).parent / "profiles.yaml").read_text())


def _evidence(report: CheckReport, check: str, artifact: ArtifactType) -> Evidence | None:
    for e in report.evidence:
        if e.check == check and e.artifact == artifact:
            return e
    return None


def _requirement_met(e: Evidence, profile: dict) -> tuple[bool, str]:
    if e.kind != EvidenceKind.REPRODUCIBLE:
        return False, f"{e.check} is not reproducible evidence"
    if e.check == "mutation":
        score = float(e.metrics.get("score", 0))
        ok = score >= profile["min_mutation_score"]
        return ok, f"mutation score {score:.0%} {'≥' if ok else '<'} {profile['min_mutation_score']:.0%} required"
    if e.check == "coverage":
        cov = float(e.metrics.get("changed_line_coverage", 0))
        ok = cov >= profile["min_changed_line_coverage"]
        return ok, f"changed-line coverage {cov:.0%} {'≥' if ok else '<'} {profile['min_changed_line_coverage']:.0%} required"
    return e.passed, e.summary


def decide(report: CheckReport, profile_name: str = "balanced") -> Analysis:
    profiles = load_profiles()
    if profile_name not in profiles:
        raise KeyError(f"Unknown profile {profile_name!r}; choose one of {', '.join(profiles)}")
    profile = profiles[profile_name]
    threshold = SEVERITY_ORDER[profile["judge_severity"]]
    verdicts: dict[ArtifactType, ArtifactVerdict] = {}

    order = [A.SPECIFICATION, A.PLAN, A.TASKS, A.TESTS, A.CODE, A.TEST_RESULTS, A.DOCUMENTATION]
    for artifact in order:
        reasons: list[str] = []
        basis: list[str] = []
        findings = [f for f in report.findings if f.artifact == artifact]
        evidence = [e for e in report.evidence if e.artifact == artifact]
        not_checked = [n for n in report.not_checked if n.artifact == artifact]

        if artifact.value in profile.get("always_judge", []):
            reasons.append(f"The {profile['label']} profile always requires human judgment for the {artifact.value}.")

        for f in sorted(findings, key=lambda f: -SEVERITY_ORDER[f.severity]):
            if SEVERITY_ORDER[f.severity] >= threshold:
                src = {"llm": "AI check", "heuristic": "heuristic", "reproducible": "verified"}[f.kind.value]
                reasons.append(f"[{f.severity}, {src}] {f.message}")

        requirements = TRUST_REQUIREMENTS if report.code_executed else STATIC_TRUST_REQUIREMENTS
        for check, about in requirements[artifact]:
            e = _evidence(report, check, about)
            if e is None:
                skipped = next((n for n in report.not_checked if n.check == check), None)
                if skipped and check in ("coverage", "mutation") and "No changed" in skipped.reason:
                    continue  # nothing to measure is not a gap
                reasons.append(f"No reproducible evidence from '{check}'"
                               + (f": {skipped.reason}" if skipped else "."))
                continue
            ok, text = _requirement_met(e, profile)
            (basis if ok else reasons).append(text if ok or e.check in ("mutation", "coverage") else f"{check}: {e.summary}")

        if artifact == A.CODE and report.code_executed:
            e = _evidence(report, "regression", A.CODE)
            if e is not None:
                (basis if e.passed else reasons).append(e.summary)
            elif profile["require_regression"]:
                reasons.append("Earlier requirements were not re-verified (no regression tests registered).")
            imp = _evidence(report, "impact_radius", A.CODE)
            if imp is not None and imp.kind == EvidenceKind.REPRODUCIBLE and imp.passed:
                basis.append(imp.summary)
            imp = _evidence(report, "impact_radius", A.CODE)
            if imp is not None and imp.kind == EvidenceKind.REPRODUCIBLE and imp.passed:
                basis.append(imp.summary)

        if artifact == A.CODE and verdicts.get(A.TESTS) and verdicts[A.TESTS].decision == "JUDGE":
            reasons.append("The tests are not trustworthy, so passing tests cannot vouch for the code.")

        if profile["require_llm_checks"] and artifact in SEMANTIC_ARTIFACTS and not report.llm_checks_ran:
            reasons.append("Semantic (LLM) checks did not run; this profile requires them before trusting.")

        decision = "JUDGE" if reasons else "TRUST"
        verdicts[artifact] = ArtifactVerdict(
            artifact=artifact, decision=decision, reasons=_dedupe(reasons), trust_basis=_dedupe(basis),
            findings=findings, evidence=evidence, not_checked=not_checked,
        )

    ordered = [verdicts[a] for a in DECIDED_ARTIFACTS]
    merge = "JUDGE" if any(v.decision == "JUDGE" for v in ordered) else "TRUST"
    return Analysis(
        mr_id=report.mr_id, title=report.title, profile=profile_name, verdicts=ordered,
        merge_recommendation=merge, summary_markdown=summarize(report, ordered, profile), report=report,
    )


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for i in items:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def summarize(report: CheckReport, verdicts: list[ArtifactVerdict], profile: dict) -> str:
    judge = [v for v in verdicts if v.decision == "JUDGE"]
    trust = [v for v in verdicts if v.decision == "TRUST"]
    lines = [f"## Merge decision summary ({profile['label']} profile)", ""]
    lines.append(f"**{len(judge)} artifact(s) to judge, {len(trust)} trusted on reproducible evidence.**")
    lines.append("")
    if judge:
        lines.append("### Judge")
        for v in judge:
            lines.append(f"- **{v.artifact.value}**: " + "; ".join(v.reasons[:3])
                         + (f" (+{len(v.reasons) - 3} more)" if len(v.reasons) > 3 else ""))
        lines.append("")
    if trust:
        lines.append("### Trust")
        for v in trust:
            lines.append(f"- **{v.artifact.value}**: " + "; ".join(v.trust_basis[:4]))
        lines.append("")
    nc = report.not_checked
    if nc:
        lines.append("### Not checked")
        for n in nc:
            lines.append(f"- {n.artifact.value} / {n.check}: {n.reason}")
        lines.append("")
    if report.llm_summary:
        lines += ["### AI summary (informational, not evidence)", report.llm_summary, ""]
    lines.append("_A human makes the final merge decision._")
    return "\n".join(lines)
