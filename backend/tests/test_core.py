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
    # No evidence at all: nothing may be trusted, in any profile.
    for profile in ("strict", "balanced", "lean"):
        analysis = decide(_report(), profile)
        assert all(v.decision == "JUDGE" for v in analysis.verdicts)


def test_llm_evidence_never_creates_trust():
    report = _report(evidence=[_ev("doc_consistency", ArtifactType.DOCUMENTATION, kind=EvidenceKind.LLM)])
    doc = next(v for v in decide(report, "lean").verdicts if v.artifact == ArtifactType.DOCUMENTATION)
    assert doc.decision == "JUDGE"


def test_llm_finding_forces_judge_and_profiles_differ():
    evidence = [_ev("doc_consistency", ArtifactType.DOCUMENTATION)]
    finding = Finding(check="llm_doc_review", artifact=ArtifactType.DOCUMENTATION, question=Question.BUSINESS_FIT,
                      kind=EvidenceKind.LLM, severity="medium", message="contradiction", quote="x")
    doc = lambda a: next(v for v in a.verdicts if v.artifact == ArtifactType.DOCUMENTATION)  # noqa: E731
    assert doc(decide(_report(evidence=evidence), "lean")).decision == "TRUST"
    assert doc(decide(_report([finding], evidence), "balanced")).decision == "JUDGE"
    assert doc(decide(_report([finding], evidence), "lean")).decision == "TRUST"  # medium is below lean's threshold


def test_mutation_threshold_depends_on_profile():
    evidence = [_ev("test_rerun", ArtifactType.TEST_RESULTS), _ev("mutation", ArtifactType.TESTS, passed=False, score=0.7),
                _ev("ac_tested", ArtifactType.TESTS), _ev("antipatterns", ArtifactType.TESTS)]
    tests = lambda a: next(v for v in a.verdicts if v.artifact == ArtifactType.TESTS)  # noqa: E731
    assert tests(decide(_report(evidence=evidence), "lean")).decision == "TRUST"
    assert tests(decide(_report(evidence=evidence), "balanced")).decision == "JUDGE"


@pytest.mark.skipif(not DATASET.exists(), reason="run dataset/build_dataset.py first")
def test_bundle_diff_and_scope():
    b = load_bundle(DATASET / "T1-loyalty-discount__scope_creep")
    assert "src/shopcore/models.py" in b.changed_files()
    assert not b.in_scope("src/shopcore/models.py")
    assert b.in_scope("src/shopcore/pricing.py")
