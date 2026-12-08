"""End-to-end: run the real pipeline (tests, mutation, static analysis) on planted-defect bundles."""

from pathlib import Path

import pytest

from spectract.decision import decide
from spectract.pipeline import analyze

DATASET = Path(__file__).resolve().parents[2] / "dataset" / "generated"
pytestmark = pytest.mark.skipif(not DATASET.exists(), reason="run dataset/build_dataset.py first")


def _decisions(name: str, level: int) -> dict[str, str]:
    report = analyze(DATASET / name, llm_provider="none")
    return {v.artifact.value: v.decision for v in decide(report, level).verdicts}


def test_correct_version_is_trusted_by_lean():
    assert set(_decisions("T1-loyalty-discount__correct", 20).values()) == {"TRUST"}


def test_broken_earlier_requirement_is_caught_at_every_level():
    for level in (0, 20, 40, 60, 80, 100):
        assert _decisions("T1-loyalty-discount__regression", level)["code"] == "JUDGE"


def test_false_agent_report_is_not_believed():
    d = _decisions("T3-stock-reservation__false_report", 20)
    assert d["test_results"] == "JUDGE" and d["code"] == "JUDGE"


def test_ambiguous_spec_is_flagged():
    assert _decisions("T2-coupon-codes__ambiguous_spec", 20)["specification"] == "JUDGE"


def test_without_code_execution_only_static_evidence():
    report = analyze(DATASET / "T1-loyalty-discount__correct", llm_provider="none", execute_code=False)
    assert report.code_executed is False
    checks = {e.check for e in report.evidence}
    assert not checks & {"test_rerun", "mutation", "coverage", "regression"}  # nothing was run
    d = {v.artifact.value: v.decision for v in decide(report, 20).verdicts}
    assert d["test_results"] == "JUDGE"  # cannot be confirmed without running the tests
    assert d["code"] == "TRUST" and d["tests"] == "TRUST"  # static evidence is enough for a clean change
    swallowed = analyze(DATASET / "T1-loyalty-discount__anti_pattern", llm_provider="none", execute_code=False)
    assert {v.artifact.value: v.decision for v in decide(swallowed, 20).verdicts}["code"] == "JUDGE"


def _all_reports() -> list:
    reports = [analyze(p, llm_provider="none") for p in sorted(DATASET.iterdir()) if (p / "ground_truth.yaml").exists()]
    # the static-only variant of each kind of report exercises the other set of trust requirements
    reports += [analyze(DATASET / n, llm_provider="none", execute_code=False)
                for n in ("T1-loyalty-discount__correct", "T1-loyalty-discount__anti_pattern")]
    return reports


def test_raising_the_level_never_turns_judge_into_trust():
    """Monotonicity over the whole planted-defect set: a stricter level never trusts what a laxer one judged."""
    from spectract.decision import LEVELS

    for report in _all_reports():
        for with_llm in (False, True):  # with and without semantic checks having run
            r = report.model_copy(update={"llm_checks_ran": with_llm})
            previous = None
            for level in LEVELS:
                d = {v.artifact.value: v.decision for v in decide(r, level).verdicts}
                if previous is not None:
                    flipped = [a for a, v in previous.items() if v == "JUDGE" and d[a] == "TRUST"]
                    assert not flipped, (report.mr_id, level, flipped)
                previous = d


def test_old_profile_names_reproduce_levels_20_60_100():
    for report in _all_reports()[:6]:
        for name, level in (("lean", 20), ("balanced", 60), ("strict", 100)):
            assert decide(report, name).model_dump(exclude={"profile"}) == decide(report, level).model_dump(exclude={"profile"})
