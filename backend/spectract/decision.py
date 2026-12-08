"""The transparent rule set that turns evidence + a strictness level (0-100) into JUDGE or TRUST."""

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


# Checks whose failure is a proven defect on its own: the merge request's tests fail, or tests of earlier
# requirements (SWE-bench PASS_TO_PASS) broke. Level 0 judges on these and on high-severity reproducible findings.
PROOF_CHECKS = {"test_rerun", "regression"}

LEVELS = (0, 20, 40, 60, 80, 100)
DEFAULT_LEVEL = 60


@lru_cache
def _config() -> dict:
    return yaml.safe_load((Path(__file__).parent / "profiles.yaml").read_text())


def load_levels() -> dict[int, dict]:
    """The strictness levels 0..100, each with its rules, label and description."""
    return {int(k): {**v, "level": int(k), "label": f"{int(k)} · {v['name']}"} for k, v in _config()["levels"].items()}


def load_profiles() -> dict[str, dict]:
    """The levels keyed by their string value ("0" ... "100"), the form used in JSON and evaluation results."""
    return {str(k): v for k, v in load_levels().items()}


def level_aliases() -> dict[str, int]:
    """Former named profiles: lean, balanced, strict."""
    return dict(_config().get("aliases") or {})


def resolve_level(value: int | str | None, default: int = DEFAULT_LEVEL) -> int:
    """A level from 0, 20, ..., 100, its string form, or a former profile name (lean 20, balanced 60, strict 100)."""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise KeyError(f"Unknown strictness level {value!r}")
    if isinstance(value, str):
        v = value.strip().lower()
        aliases = level_aliases()
        if v in aliases:
            return int(aliases[v])
        if v.startswith("level"):
            v = v[5:].strip(" -_")
        try:
            value = int(v)
        except ValueError:
            raise KeyError(f"Unknown strictness level {value!r}; choose one of {', '.join(map(str, LEVELS))} "
                           f"or {', '.join(level_aliases())}") from None
    if value not in load_levels():
        raise KeyError(f"Unknown strictness level {value!r}; choose one of {', '.join(map(str, LEVELS))}")
    return int(value)


def _evidence(report: CheckReport, check: str, artifact: ArtifactType) -> Evidence | None:
    matches = [e for e in report.evidence if e.check == check and e.artifact == artifact]
    # reproducible evidence first: an AI or heuristic result next to it must not hide it (nor stand in for it)
    return next((e for e in matches if e.kind == EvidenceKind.REPRODUCIBLE), matches[0] if matches else None)


def _requirement_met(e: Evidence, rules: dict) -> tuple[bool, str]:
    if e.kind != EvidenceKind.REPRODUCIBLE:
        return False, f"{e.check} is not reproducible evidence"
    if e.check == "mutation":
        score = float(e.metrics.get("score", 0))
        ok = score >= rules["min_mutation_score"]
        return ok, f"mutation score {score:.0%} {'≥' if ok else '<'} {rules['min_mutation_score']:.0%} required"
    if e.check == "coverage":
        cov = float(e.metrics.get("changed_line_coverage", 0))
        ok = cov >= rules["min_changed_line_coverage"]
        return ok, f"changed-line coverage {cov:.0%} {'≥' if ok else '<'} {rules['min_changed_line_coverage']:.0%} required"
    return e.passed, e.summary


def _severity_threshold(rules: dict, kind: EvidenceKind) -> int:
    """Lowest severity of a finding of this kind that forces JUDGE; above 'high' means such findings are ignored."""
    cut = rules["judge_severity_reproducible"] if kind == EvidenceKind.REPRODUCIBLE else rules["judge_severity"]
    return SEVERITY_ORDER[cut] if cut else SEVERITY_ORDER["high"] + 1


def decide(report: CheckReport, level: int | str = DEFAULT_LEVEL) -> Analysis:
    level = resolve_level(level)
    rules = load_levels()[level]
    verdicts: dict[ArtifactType, ArtifactVerdict] = {}

    order = [A.SPECIFICATION, A.PLAN, A.TASKS, A.TESTS, A.CODE, A.TEST_RESULTS, A.DOCUMENTATION]
    for artifact in order:
        reasons: list[str] = []
        basis: list[str] = []
        findings = [f for f in report.findings if f.artifact == artifact]
        evidence = [e for e in report.evidence if e.artifact == artifact]
        not_checked = [n for n in report.not_checked if n.artifact == artifact]

        if artifact.value in rules.get("always_judge", []):
            reasons.append(f"Strictness {level} always requires human judgment for the {artifact.value}.")

        for f in sorted(findings, key=lambda f: -SEVERITY_ORDER[f.severity]):
            if SEVERITY_ORDER[f.severity] >= _severity_threshold(rules, f.kind):
                src = {"llm": "AI check", "heuristic": "heuristic", "reproducible": "verified"}[f.kind.value]
                reasons.append(f"[{f.severity}, {src}] {f.message}")

        requirements = TRUST_REQUIREMENTS if report.code_executed else STATIC_TRUST_REQUIREMENTS
        for check, about in requirements[artifact]:
            e = _evidence(report, check, about)
            if e is None or e.kind != EvidenceKind.REPRODUCIBLE:
                if not rules["missing_evidence"]:
                    continue  # level 0: only proven failures count
                if e is not None:
                    reasons.append(f"{check} is not reproducible evidence")
                    continue
                skipped = next((n for n in report.not_checked if n.check == check), None)
                if skipped and check in ("coverage", "mutation") and "No changed" in skipped.reason:
                    continue  # nothing to measure is not a gap
                if skipped and skipped.reason.startswith("Not applicable"):
                    continue  # the input of the check does not exist in this kind of merge request
                reasons.append(f"No reproducible evidence from '{check}'"
                               + (f": {skipped.reason}" if skipped else "."))
                continue
            ok, text = _requirement_met(e, rules)
            if not ok and rules["failing_evidence"] == "proof" and check not in PROOF_CHECKS:
                continue  # a failed quality check is not a proven defect at this level
            (basis if ok else reasons).append(text if ok or e.check in ("mutation", "coverage") else f"{check}: {e.summary}")

        if artifact == A.CODE and report.code_executed:
            e = _evidence(report, "regression", A.CODE)
            if e is not None and e.kind == EvidenceKind.REPRODUCIBLE:
                (basis if e.passed else reasons).append(e.summary)
            elif rules["require_regression"]:
                reasons.append("Earlier requirements were not re-verified (no regression tests registered).")
            imp = _evidence(report, "impact_radius", A.CODE)
            if imp is not None and imp.kind == EvidenceKind.REPRODUCIBLE and imp.passed:
                basis.append(imp.summary)

        if (rules["distrust_code_if_tests_judged"] and artifact == A.CODE
                and verdicts.get(A.TESTS) and verdicts[A.TESTS].decision == "JUDGE"):
            reasons.append("The tests are not trustworthy, so passing tests cannot vouch for the code.")

        if artifact.value in rules.get("require_llm_checks", []) and not report.llm_checks_ran:
            reasons.append(f"Semantic (LLM) checks did not run; strictness {level} requires them before trusting.")

        if not reasons and not basis and not rules["missing_evidence"]:
            basis.append(f"No proven failure (strictness {level} does not require evidence).")

        decision = "JUDGE" if reasons else "TRUST"
        verdicts[artifact] = ArtifactVerdict(
            artifact=artifact, decision=decision, reasons=_dedupe(reasons), trust_basis=_dedupe(basis),
            findings=findings, evidence=evidence, not_checked=not_checked,
        )

    ordered = [verdicts[a] for a in DECIDED_ARTIFACTS]
    merge = "JUDGE" if any(v.decision == "JUDGE" for v in ordered) else "TRUST"
    return Analysis(
        mr_id=report.mr_id, title=report.title, profile=str(level), level=level, verdicts=ordered,
        merge_recommendation=merge, summary_markdown=summarize(report, ordered, rules), report=report,
    )


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for i in items:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def summarize(report: CheckReport, verdicts: list[ArtifactVerdict], rules: dict) -> str:
    judge = [v for v in verdicts if v.decision == "JUDGE"]
    trust = [v for v in verdicts if v.decision == "TRUST"]
    lines = [f"## Merge decision summary (strictness {rules['level']}, {rules['name']})", ""]
    lines.append(f"**{len(judge)} artifact(s) to judge, {len(trust)} trusted"
                 + (" on reproducible evidence.**" if rules["missing_evidence"] else " (no proven failure).**"))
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
