from pathlib import Path

import pytest

from spectract.bundle import expand_ranges, load_bundle, numbers_in_text, parse_requirements
from spectract.checks.mutation import generate_mutants
from spectract.checks.spec import number_comparisons
from spectract.decision import decide
from spectract.models import (
    ArtifactType,
    CheckReport,
    Evidence,
    EvidenceKind,
    Finding,
    Question,
)

DATASET = Path(__file__).resolve().parents[2] / "dataset" / "generated"


def test_parse_requirements_links_acs_to_frs_and_brs():
    reqs = parse_requirements(
        "- **FR-1** (BR-1, BR-2): The system MUST do X.\n  - **AC-1**: Given a, then b.\n- BR-3: Something.", "spec.md"
    )
    by_id = {r.id: r for r in reqs}
    assert by_id["FR-1"].refs == ["BR-1", "BR-2"]
    assert by_id["AC-1"].parent == "FR-1"
    assert by_id["BR-3"].kind == "BR"


def test_expand_ranges():
    assert expand_ranges("covers FR-1 .. FR-3 and AC-2–4") == "covers FR-1 FR-2 FR-3 and AC-2 AC-3 AC-4"


def test_numbers_and_percentages():
    assert {10.0, 0.1, 20.0} <= numbers_in_text("10 % off, capped at 20.00 EUR (BR-5)")
    assert 5.0 not in numbers_in_text("see BR-5")


def test_number_comparisons_bind_to_nearest_phrase():
    found = number_comparisons("at least 30.00 EUR; at most one coupon; more than 5 items")
    assert found[30.0] == ">=" and found[5.0] == ">"


def test_mutants_only_on_changed_lines():
    src = "def f(x):\n    return x + 1\n\ndef g(y):\n    return y * 2\n"
    mutants = generate_mutants("m.py", src, {2})
    assert mutants and all(m.line == 2 for m in mutants)
    assert any("Sub" in m.description for m in mutants)


def _report(findings=(), evidence=(), llm=True) -> CheckReport:
    return CheckReport(mr_id="x", title="x", requirements=[], trace=[], findings=list(findings), evidence=list(evidence),
                       not_checked=[], changed_files=[], llm_provider="test", llm_checks_ran=llm)


def _ev(check, artifact, passed=True, kind=EvidenceKind.REPRODUCIBLE, **metrics):
    return Evidence(check=check, artifact=artifact, question=Question.TECHNICAL, kind=kind, passed=passed,
                    summary=check, metrics=metrics)


def test_trust_needs_reproducible_evidence():
    # No evidence at all: nothing may be trusted from level 20 up.
    for level in (20, 40, 60, 80, 100):
        analysis = decide(_report(), level)
        assert all(v.decision == "JUDGE" for v in analysis.verdicts)


def test_level_zero_judges_only_proven_failures():
    # Missing evidence alone is accepted at level 0 ...
    assert all(v.decision == "TRUST" for v in decide(_report(), 0).verdicts)
    # ... and so are AI/heuristic findings and failed quality checks, which are no proof of a defect ...
    llm = Finding(check="llm_code_review", artifact=ArtifactType.CODE, question=Question.BUSINESS_FIT,
                  kind=EvidenceKind.LLM, severity="high", message="looks wrong", quote="x")
    lint = _ev("ruff", ArtifactType.CODE, passed=False)
    code = lambda a: next(v for v in a.verdicts if v.artifact == ArtifactType.CODE)  # noqa: E731
    assert code(decide(_report([llm], [lint]), 0)).decision == "TRUST"
    # ... but failing tests, broken earlier requirements and high-severity reproducible findings are not.
    rerun = decide(_report(evidence=[_ev("test_rerun", ArtifactType.TEST_RESULTS, passed=False)]), 0)
    assert next(v for v in rerun.verdicts if v.artifact == ArtifactType.TEST_RESULTS).decision == "JUDGE"
    assert code(decide(_report(evidence=[_ev("regression", ArtifactType.CODE, passed=False)]), 0)).decision == "JUDGE"
    proven = Finding(check="regression", artifact=ArtifactType.CODE, question=Question.TECHNICAL,
                     kind=EvidenceKind.REPRODUCIBLE, severity="high", message="earlier requirement broken")
    assert code(decide(_report([proven]), 0)).decision == "JUDGE"


def test_level_names_and_aliases():
    from spectract.decision import LEVELS, load_profiles, resolve_level

    assert list(load_profiles()) == [str(level) for level in LEVELS] == ["0", "20", "40", "60", "80", "100"]
    assert [resolve_level(x) for x in ("lean", "Balanced", "strict", "40", 80, "level-0")] == [20, 60, 100, 40, 80, 0]
    for bad in ("50", 10, "max", 120):
        with pytest.raises(KeyError):
            resolve_level(bad)
    for name, level in (("lean", 20), ("balanced", 60), ("strict", 100)):
        report = _report(evidence=[_ev("doc_consistency", ArtifactType.DOCUMENTATION)])
        old, new = decide(report, name), decide(report, level)
        assert old.level == new.level == level and old.profile == str(level)
        assert [v.decision for v in old.verdicts] == [v.decision for v in new.verdicts]


def test_ai_and_heuristic_results_never_grant_trust_at_any_level():
    """Adding AI or heuristic evidence that 'passes' never turns a Judge into a Trust."""
    from spectract.decision import LEVELS, TRUST_REQUIREMENTS

    checks = {(c, a) for reqs in TRUST_REQUIREMENTS.values() for c, a in reqs} | {("regression", ArtifactType.CODE)}
    for level in LEVELS:
        for kind in (EvidenceKind.LLM, EvidenceKind.HEURISTIC):
            fake = [_ev(c, a, kind=kind, score=1.0, changed_line_coverage=1.0) for c, a in sorted(checks, key=str)]
            for base in (_report(llm=False), _report(evidence=[_ev("ruff", ArtifactType.CODE, passed=False)])):
                before = {v.artifact: v.decision for v in decide(base, level).verdicts}
                after = {v.artifact: v.decision for v in decide(base.model_copy(update={"evidence": base.evidence + fake}),
                                                             level).verdicts}
                assert all(after[a] == "JUDGE" for a, d in before.items() if d == "JUDGE"), (level, kind)


def test_llm_evidence_never_creates_trust():
    report = _report(evidence=[_ev("doc_consistency", ArtifactType.DOCUMENTATION, kind=EvidenceKind.LLM)])
    doc = next(v for v in decide(report, 20).verdicts if v.artifact == ArtifactType.DOCUMENTATION)
    assert doc.decision == "JUDGE"


def test_llm_finding_forces_judge_and_levels_differ():
    evidence = [_ev("doc_consistency", ArtifactType.DOCUMENTATION)]
    finding = Finding(check="llm_doc_review", artifact=ArtifactType.DOCUMENTATION, question=Question.BUSINESS_FIT,
                      kind=EvidenceKind.LLM, severity="medium", message="contradiction", quote="x")
    doc = lambda a: next(v for v in a.verdicts if v.artifact == ArtifactType.DOCUMENTATION)  # noqa: E731
    assert doc(decide(_report(evidence=evidence), 20)).decision == "TRUST"
    assert doc(decide(_report([finding], evidence), 60)).decision == "JUDGE"
    assert doc(decide(_report([finding], evidence), 40)).decision == "TRUST"  # AI findings count from medium at 60
    assert doc(decide(_report([finding], evidence), 20)).decision == "TRUST"  # medium is below level 20's threshold
    assert doc(decide(_report([finding], evidence), 0)).decision == "TRUST"  # an AI finding is no proven failure


def test_mutation_threshold_depends_on_level():
    evidence = [_ev("test_rerun", ArtifactType.TEST_RESULTS), _ev("mutation", ArtifactType.TESTS, passed=False, score=0.7),
                _ev("ac_tested", ArtifactType.TESTS), _ev("antipatterns", ArtifactType.TESTS)]
    tests = lambda a: next(v for v in a.verdicts if v.artifact == ArtifactType.TESTS)  # noqa: E731
    assert [tests(decide(_report(evidence=evidence), level)).decision for level in (0, 20, 40, 60, 80, 100)] == \
        ["TRUST", "TRUST", "TRUST", "JUDGE", "JUDGE", "JUDGE"]  # score 70 %: required 0, 60, 70, 75, 85, 90 %


@pytest.mark.skipif(not DATASET.exists(), reason="run dataset/build_dataset.py first")
def test_bundle_diff_and_scope():
    b = load_bundle(DATASET / "T1-loyalty-discount__scope_creep")
    assert "src/shopcore/models.py" in b.changed_files()
    assert not b.in_scope("src/shopcore/models.py")
    assert b.in_scope("src/shopcore/pricing.py")
