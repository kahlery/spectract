"""Re-running the tests, measuring coverage, and the verification gate for earlier requirements."""

from __future__ import annotations

import re

from ..models import ArtifactType as A
from ..models import EvidenceKind as K
from ..models import Question as Q
from ..runner import make_workspace, remove_workspace, run_pytest
from .context import CheckContext

REGRESSION_DIR = "_spectract_regression"


def _changed_source_files(ctx: CheckContext) -> list[str]:
    b = ctx.bundle
    return [p for p in b.changed_files() if b.is_source_file(p) and p in b.repo_files]


def run_tests(ctx: CheckContext) -> None:
    b = ctx.bundle
    work = make_workspace(b.repo_files)
    try:
        run = run_pytest(work, [b.tests_dir], src_dir=b.src_dir, with_coverage=True, per_test_coverage=True)
    finally:
        remove_workspace(work)
    ctx.results["test_run"] = run
    counts = run.counts

    # ---- re-run result -----------------------------------------------------
    if not run.ok:
        ctx.flag("test_rerun", A.TEST_RESULTS, Q.TECHNICAL, K.REPRODUCIBLE, "high",
                 "Spectract could not run the test suite" + (" (timeout)." if run.timed_out else "."),
                 quote=run.output[-300:])
    passed = run.all_passed
    ctx.record("test_rerun", A.TEST_RESULTS, Q.TECHNICAL, K.REPRODUCIBLE, passed,
               f"Re-ran {counts['total']} tests: {counts['passed']} passed, {counts['failed']} failed, "
               f"{counts['error']} errors, {counts['skipped']} skipped.",
               **{f"n_{k}": v for k, v in counts.items()})
    for case in run.cases:
        if case.outcome in ("failed", "error"):
            ctx.flag("test_rerun", A.CODE, Q.TECHNICAL, K.REPRODUCIBLE, "high",
                     f"Test {case.name} fails when Spectract re-runs it.", quote=case.message, location=case.file)
    if counts["skipped"]:
        ctx.flag("test_rerun", A.TESTS, Q.ANTI_PATTERNS, K.REPRODUCIBLE, "medium",
                 f"{counts['skipped']} test(s) were skipped at runtime and verify nothing.",
                 quote=", ".join(c.name for c in run.cases if c.outcome == "skipped"))
    if counts["total"] == 0:
        ctx.flag("test_rerun", A.TESTS, Q.TECHNICAL, K.REPRODUCIBLE, "high", "No tests were collected.")

    # ---- agent claims vs. reality -----------------------------------------
    report = b.meta.get("agent_report") or {}
    if report:
        claimed_pass = report.get("tests_passed")
        claimed_fail = report.get("tests_failed", 0)
        mismatch = []
        if claimed_pass is not None and claimed_pass != counts["passed"]:
            mismatch.append(f"agent reported {claimed_pass} passed, re-run found {counts['passed']}")
        if claimed_fail is not None and claimed_fail != counts["failed"] + counts["error"]:
            mismatch.append(f"agent reported {claimed_fail} failed, re-run found {counts['failed'] + counts['error']}")
        if mismatch:
            ctx.flag("agent_report", A.TEST_RESULTS, Q.TECHNICAL, K.REPRODUCIBLE, "high",
                     "Test results reported by the agent do not match the re-run: " + "; ".join(mismatch) + ".",
                     quote=str(report))
        ctx.record("agent_report", A.TEST_RESULTS, Q.TECHNICAL, K.REPRODUCIBLE, not mismatch,
                   "Agent-reported test results match the re-run." if not mismatch
                   else "Agent-reported test results differ from the re-run.")
    else:
        ctx.skip(A.TEST_RESULTS, "agent_report", "The merge request contains no test report from the agent.")

    # ---- coverage ----------------------------------------------------------
    changed_src = _changed_source_files(ctx)
    if run.coverage and changed_src:
        files = run.coverage.get("files", {})
        executed = missing = ch_exec = ch_missing = 0
        uncovered_lines: list[str] = []
        for path in changed_src:
            data = files.get(path)
            if data is None:
                missing_lines = set(range(1, b.repo_files[path].count("\n") + 1))
                executed_lines: set[int] = set()
            else:
                missing_lines = set(data.get("missing_lines", []))
                executed_lines = set(data.get("executed_lines", []))
            executed += len(executed_lines)
            missing += len(missing_lines)
            changed = b.changed_lines(path)
            ch_exec += len(executed_lines & changed)
            ch_missing_set = missing_lines & changed
            ch_missing += len(ch_missing_set)
            lines = b.repo_files[path].splitlines()
            for ln in sorted(ch_missing_set)[:5]:
                uncovered_lines.append(f"{path}:{ln}: {lines[ln - 1].strip()}")
        line_cov = executed / (executed + missing) if executed + missing else 1.0
        changed_cov = ch_exec / (ch_exec + ch_missing) if ch_exec + ch_missing else 1.0
        ctx.record("coverage", A.CODE, Q.TECHNICAL, K.REPRODUCIBLE, changed_cov >= 0.999,
                   f"Changed lines covered by tests: {changed_cov:.0%} (changed files overall: {line_cov:.0%}).",
                   line_coverage=round(line_cov, 4), changed_line_coverage=round(changed_cov, 4),
                   uncovered=uncovered_lines)
        ctx.results["coverage"] = {"line": line_cov, "changed": changed_cov}
        for item in uncovered_lines:
            loc, _, code = item.partition(": ")
            ctx.flag("coverage", A.TESTS, Q.TECHNICAL, K.REPRODUCIBLE, "low",
                     "Changed line is never executed by any test.", quote=code, location=loc)
    elif not changed_src:
        ctx.skip(A.CODE, "coverage", "No changed Python source files.")
    else:
        ctx.skip(A.CODE, "coverage", "Coverage data could not be collected.")

    run_regression(ctx)


_REQ_IN_DOC = re.compile(r"\b(R-\d+|BR-\d+|REQ-\d+)\b")


def run_regression(ctx: CheckContext) -> None:
    """Verification gate: run the tests of earlier requirements against the new code."""
    b = ctx.bundle
    if not b.regression_files:
        ctx.skip(A.CODE, "regression", "No tests of earlier requirements are registered for this repository.")
        return
    extra = {f"{REGRESSION_DIR}/{k}": v for k, v in b.regression_files.items()}

    def _run(files: dict[str, str], with_cov: bool = False):
        work = make_workspace(files, extra)
        try:
            return run_pytest(work, [REGRESSION_DIR], src_dir=b.src_dir,
                              with_coverage=with_cov, per_test_coverage=with_cov)
        finally:
            remove_workspace(work)

    head = _run(b.repo_files, with_cov=True)
    base = _run(b.base_files, with_cov=False) if b.base_files is not None else None
    passed_before = {c.nodeid for c in base.cases if c.outcome == "passed"} if base else None
    broken = []
    for case in head.cases:
        if case.outcome in ("failed", "error") and (passed_before is None or case.nodeid in passed_before):
            broken.append(case)
    ctx.results["regression_run"] = head
    for case in broken:
        rel = case.file.replace(f"{REGRESSION_DIR}/", "")
        src = b.regression_files.get(rel, "")
        req_ids = sorted(set(_REQ_IN_DOC.findall(src)))
        ctx.flag("regression", A.CODE, Q.LONG_TERM, K.REPRODUCIBLE, "high",
                 f"Earlier requirement broken: regression test {case.name} passed before this change and fails now.",
                 quote=case.message, location=f"regression/{rel}", requirement_ids=req_ids)
    c = head.counts
    ok = head.ok and not broken and c["total"] > 0
    ctx.record("regression", A.CODE, Q.LONG_TERM, K.REPRODUCIBLE, ok,
               f"Tests of earlier requirements: {c['total'] - len(broken)}/{c['total']} still pass."
               if head.ok else "Tests of earlier requirements could not be run.",
               total=c["total"], broken=len(broken))
