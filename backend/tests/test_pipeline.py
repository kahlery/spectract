"""End-to-end: run the real pipeline (tests, mutation, static analysis) on planted-defect bundles."""

from pathlib import Path

import pytest

from spectract.decision import decide
from spectract.pipeline import analyze

DATASET = Path(__file__).resolve().parents[2] / "dataset" / "generated"
pytestmark = pytest.mark.skipif(not DATASET.exists(), reason="run dataset/build_dataset.py first")


def _decisions(name: str, profile: str) -> dict[str, str]:
    report = analyze(DATASET / name, llm_provider="none")
    return {v.artifact.value: v.decision for v in decide(report, profile).verdicts}


def test_correct_version_is_trusted_by_lean():
    assert set(_decisions("T1-loyalty-discount__correct", "lean").values()) == {"TRUST"}


def test_broken_earlier_requirement_is_caught_in_every_profile():
    for profile in ("strict", "balanced", "lean"):
        assert _decisions("T1-loyalty-discount__regression", profile)["code"] == "JUDGE"


def test_false_agent_report_is_not_believed():
    d = _decisions("T3-stock-reservation__false_report", "lean")
    assert d["test_results"] == "JUDGE" and d["code"] == "JUDGE"


def test_ambiguous_spec_is_flagged():
    assert _decisions("T2-coupon-codes__ambiguous_spec", "lean")["specification"] == "JUDGE"


def test_without_code_execution_only_static_evidence():
    report = analyze(DATASET / "T1-loyalty-discount__correct", llm_provider="none", execute_code=False)
    assert report.code_executed is False
    checks = {e.check for e in report.evidence}
    assert not checks & {"test_rerun", "mutation", "coverage", "regression"}  # nothing was run
    d = {v.artifact.value: v.decision for v in decide(report, "lean").verdicts}
    assert d["test_results"] == "JUDGE"  # cannot be confirmed without running the tests
    assert d["code"] == "TRUST" and d["tests"] == "TRUST"  # static evidence is enough for a clean change
    swallowed = analyze(DATASET / "T1-loyalty-discount__anti_pattern", llm_provider="none", execute_code=False)
    assert {v.artifact.value: v.decision for v in decide(swallowed, "lean").verdicts}["code"] == "JUDGE"
