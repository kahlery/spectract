"""Docker execution backend for SWE-bench bundles: log parsers, directives, docker command, the checks with a mocked
container, coverage mapping, textual mutants, and the static-analysis diff against base. No Docker, no network."""



import pytest

from spectract.bundle import Bundle
from spectract.checks import swebench_exec as sx
from spectract.checks.context import CheckContext
from spectract.checks.mutation import generate_text_mutants
from spectract.checks.static import StaticIssue, introduced, normalise_message

# ---------------------------------------------------------------------------------------------- parsers
PYTEST_LOG = """\
============================= test session starts ==============================
collected 4 items

testing/test_a.py ..F.s                                                  [100%]
=========================== short test summary info ============================
PASSED testing/test_a.py::test_one
PASSED testing/test_a.py::TestX::test_two[1-2]
\x1b[31mFAILED\x1b[0m testing/test_a.py::test_three - AssertionError: assert 1 == 2
SKIPPED [1] testing/test_a.py:30: needs network
ERROR testing/test_b.py - ImportError: cannot import name 'x'
"""


def test_parse_pytest():
    out = sx.parse_pytest(PYTEST_LOG)
    assert out["testing/test_a.py::test_one"] == "PASSED"
    assert out["testing/test_a.py::TestX::test_two[1-2]"] == "PASSED"
    assert out["testing/test_a.py::test_three"] == "FAILED"
    assert out["testing/test_b.py"] == "ERROR"


DJANGO_LOG = """\
Testing against Django installed in '/testbed/django'
Importing application queries
test_basic (queries.tests.Queries1Tests) ... ok
test_fail (queries.tests.Queries1Tests) ... FAIL
test_err (queries.tests.Queries1Tests) ... ERROR
test_skip (queries.tests.Queries1Tests) ... skipped 'Database has feature(s) allows_x'
test_doc (queries.tests.Queries2Tests)
A docstring describes this test. ... ok
test_slow (queries.tests.Queries2Tests) ... Some output
ok

======================================================================
FAIL: test_fail (queries.tests.Queries1Tests)
----------------------------------------------------------------------
"""


def test_parse_django():
    out = sx.parse_django(DJANGO_LOG)
    assert out["test_basic (queries.tests.Queries1Tests)"] == "PASSED"
    assert out["test_fail (queries.tests.Queries1Tests)"] == "FAILED"
    assert out["test_err (queries.tests.Queries1Tests)"] == "ERROR"
    assert out["test_skip (queries.tests.Queries1Tests)"] == "SKIPPED"
    assert out["A docstring describes this test."] == "PASSED"
    assert out["test_slow (queries.tests.Queries2Tests)"] == "PASSED"


SYMPY_LOG = """\
============================= test process starts ==============================
executable:         /opt/miniconda3/envs/testbed/bin/python  (3.9.19-final-0) [CPython]
sympy/core/tests/test_basic.py[3]
test_structure ok
test_equality F
test_broken E
sympy/core/tests/test_expr.py[1]
test_free ok

________________________________ sympy/core/tests/test_basic.py:test_equality _________________________________
"""


def test_parse_sympy_and_files():
    out = sx.parse_sympy(SYMPY_LOG)
    assert out["test_structure"] == "PASSED" and out["test_free"] == "PASSED"
    assert out["test_equality"] == "FAILED" and out["test_broken"] == "ERROR"
    files = sx.sympy_files(SYMPY_LOG)
    assert files["test_equality"] == "sympy/core/tests/test_basic.py"
    assert files["test_free"] == "sympy/core/tests/test_expr.py"


def test_to_test_run_maps_files():
    files = {"tests/queries/tests.py": "", "tests/queries/__init__.py": ""}
    run = sx.to_test_run(sx.parse_django(DJANGO_LOG), "django/django", files, DJANGO_LOG, ok=True, returncode=1)
    by_id = {c.nodeid: c for c in run.cases}
    assert by_id["test_basic (queries.tests.Queries1Tests)"].file == "tests/queries/tests.py"
    assert by_id["test_fail (queries.tests.Queries1Tests)"].outcome == "failed"
    assert run.ok


# ---------------------------------------------------------------------------------------------- directives
def test_directives_per_repo():
    files = ["tests/queries/tests.py", "tests/queries/models.py", "reproduce_test.py", "tests/data.json"]
    assert sx.test_directives("django/django", files) == ["queries.tests", "queries.models"]
    assert sx.test_directives("sympy/sympy", ["sympy/core/tests/test_basic.py"]) == ["sympy/core/tests/test_basic.py"]
    assert sx.test_directives("pytest-dev/pytest", ["testing/test_a.py", "testing/test_a.py"]) == ["testing/test_a.py"]


# ---------------------------------------------------------------------------------------------- docker command
def test_docker_command_has_limits_and_no_network():
    limits = sx.DockerLimits(cpus="2", memory="3g", pids=512)
    cmd = sx.docker_command(limits, "swebench/sweb.eval.x86_64.a_1776_b-1:latest", "/tmp/x", "spectract-swe-1")
    joined = " ".join(cmd)
    assert cmd[:3] == ["docker", "run", "--rm"]
    for part in ("--network none", "--cpus 2", "--memory 3g", "--memory-swap 3g", "--pids-limit 512",
                 "--pull never", "-v /tmp/x:/spectract", "--name spectract-swe-1"):
        assert part in joined, part
    assert cmd[-2:] == ["swebench/sweb.eval.x86_64.a_1776_b-1:latest", "/spectract/run.sh"]


def test_limits_from_env(monkeypatch):
    monkeypatch.setenv("SPECTRACT_DOCKER_MEMORY", "2g")
    monkeypatch.setenv("SPECTRACT_DOCKER_MUTATION", "0")
    monkeypatch.setenv("SPECTRACT_MUTATION_MAX_DOCKER", "7")
    limits = sx.DockerLimits.from_env()
    assert limits.memory == "2g" and not limits.mutation and limits.mutation_max == 7
    assert limits.cache_key().startswith("docker:mut0")


HARNESS = {
    "instance_id": "acme__calc-1", "repo": "acme/calc", "docker_image": "swebench/sweb.eval.x86_64.acme_1776_calc-1:latest",
    "repo_dir_in_image": "/testbed", "conda_env": "testbed", "test_cmd": "pytest -rA",
    "pass_to_pass": ["tests/test_core.py::test_mul", "tests/test_core.py::test_div"],
    "pass_to_pass_files": ["tests/test_core.py"],
}


def test_script_applies_patch_only_for_head_and_never_uses_gold_material():
    head = sx.build_script(HARNESS, apply_patch=True, runs=[("head", ["tests/test_core.py"])],
                           coverage_targets=["calc/core.py"])
    base = sx.build_script(HARNESS, apply_patch=False, runs=[("base", ["tests/test_core.py"])])
    assert "conda activate testbed" in head and "cd /testbed" in head
    assert "git apply" in head and "/spectract/agent.patch" in head
    assert "git apply" not in base and "agent.patch" not in base
    assert """bash -c 'pytest -rA "$@"' _ 'tests/test_core.py' > /spectract/out/head.log""" in head
    assert "SPECTRACT_COV_TARGETS='/testbed/calc/core.py'" in head
    for script in (head, base):
        assert "eval.sh" not in script and "test_patch" not in script and "FAIL_TO_PASS" not in script


def test_script_mutation_loop_restores_files():
    script = sx.build_script(HARNESS, apply_patch=True, runs=[("mut", ["tests/test_core.py"])],
                             mutants=[(0, "calc/core.py"), (1, "calc/core.py")], test_timeout=60)
    assert script.count("cp /spectract/mutants/") == 2
    assert script.count("cp /tmp/spectract-orig/'calc/core.py' 'calc/core.py'") == 2
    assert "/spectract/out/mut-m0.log" in script and "/spectract/out/mut-m1.log" in script
    assert "timeout -k 10 60" in script


# ---------------------------------------------------------------------------------------------- checks (mocked)
BASE_SRC = "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n"
HEAD_SRC = "def add(a, b):\n    if a is None:\n        return b\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n"
TESTS = "from calc.core import add, mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"


def _bundle(tmp_path, harness=HARNESS, head_tests=TESTS) -> Bundle:
    base = {"calc/__init__.py": "", "calc/core.py": BASE_SRC, "tests/test_core.py": TESTS}
    head = {**base, "calc/core.py": HEAD_SRC, "tests/test_core.py": head_tests}
    return Bundle(root=tmp_path, meta={"src_dir": "calc", "tests_dir": "tests"}, texts={}, repo_files=head,
                  base_files=base, regression_files={}, harness=dict(harness))


def _result(name, log, cov=None):
    files = {f"{name}.log": log, f"{name}.exit": "0"}
    if cov:
        files["cov-1.json"] = cov
    return sx.ContainerResult(returncode=0, stdout="SPECTRACT_READY", files=files)


def _fake_runs(monkeypatch, head_log, base_log, cov=None):
    calls = []

    def fake(harness, script, limits, patch=None, mutant_sources=None, timeout=None):
        calls.append({"script": script, "patch": patch, "mutants": mutant_sources})
        if "/spectract/out/head.log" in script:
            return _result("head", head_log, cov)
        return _result("base", base_log)

    monkeypatch.setattr(sx, "run_container", fake)
    return calls


def _evidence(ctx, check):
    return next(e for e in ctx.evidence if e.check == check)


def test_regression_gate_scores_only_pass_to_pass(tmp_path, monkeypatch):
    base_log = ("PASSED tests/test_core.py::test_mul\nPASSED tests/test_core.py::test_div\n"
                "PASSED tests/test_core.py::test_other\n")
    head_log = ("PASSED tests/test_core.py::test_mul\nFAILED tests/test_core.py::test_div - boom\n"
                "FAILED tests/test_core.py::test_other - not a P2P test\n")
    cov = '{"/testbed/calc/core.py": [1, 2, 4]}'
    calls = _fake_runs(monkeypatch, head_log, base_log, cov)
    ctx = CheckContext(bundle=_bundle(tmp_path))
    sx.run_tests_docker(ctx)
    reg = _evidence(ctx, "regression")
    assert not reg.passed and reg.metrics["broken"] == 1 and reg.metrics["total"] == 2
    assert any("test_div" in f.message for f in ctx.findings if f.check == "regression")
    assert not any("test_other" in f.message for f in ctx.findings if f.check == "regression")
    # the agent patch reaches only the head container
    assert calls[0]["patch"] and "agent.patch" in calls[0]["script"]
    assert calls[1]["patch"] is None and "git apply" not in calls[1]["script"]
    # coverage: lines 2 and 4 executed, 3 (return b) not
    cov_e = _evidence(ctx, "coverage")
    assert cov_e.metrics["changed_line_coverage"] == pytest.approx(2 / 3, abs=1e-3)


def test_rerun_ignores_failures_that_already_failed_at_base(tmp_path, monkeypatch):
    base_log = "PASSED tests/test_core.py::test_mul\nFAILED tests/test_core.py::test_env - no locale\n"
    head_log = "PASSED tests/test_core.py::test_mul\nFAILED tests/test_core.py::test_env - no locale\n"
    _fake_runs(monkeypatch, head_log, base_log, '{"/testbed/calc/core.py": [2, 3, 4]}')
    ctx = CheckContext(bundle=_bundle(tmp_path, harness={**HARNESS, "pass_to_pass": ["tests/test_core.py::test_mul"]}))
    sx.run_tests_docker(ctx)
    rerun = _evidence(ctx, "test_rerun")
    assert rerun.passed and rerun.metrics["n_pre_existing_failures"] == 1
    assert _evidence(ctx, "regression").passed
    assert _evidence(ctx, "coverage").passed


def test_agent_tests_are_the_rerun_scope(tmp_path, monkeypatch):
    agent_tests = TESTS + "\n\ndef test_add_none():\n    assert add(None, 2) == 2\n"
    harness = {**HARNESS, "pass_to_pass_files": ["tests/test_other.py"], "pass_to_pass": ["tests/test_other.py::test_x"]}
    bundle = _bundle(tmp_path, harness=harness, head_tests=agent_tests)
    bundle.base_files["tests/test_other.py"] = "def test_x():\n    pass\n"
    bundle.repo_files["tests/test_other.py"] = "def test_x():\n    pass\n"
    head_log = ("PASSED tests/test_core.py::test_mul\nFAILED tests/test_core.py::test_add_none - x\n"
                "PASSED tests/test_other.py::test_x\n")
    base_log = "PASSED tests/test_core.py::test_mul\nPASSED tests/test_other.py::test_x\n"
    calls = _fake_runs(monkeypatch, head_log, base_log)
    ctx = CheckContext(bundle=bundle)
    sx.run_tests_docker(ctx)
    assert "_ 'tests/test_core.py' 'tests/test_other.py' >" in calls[0]["script"]
    rerun = _evidence(ctx, "test_rerun")
    assert not rerun.passed and rerun.metrics["n_total"] == 2 and rerun.metrics["n_newly_failing"] == 1
    assert _evidence(ctx, "regression").passed


def test_missing_image_is_a_skip_not_a_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(sx, "run_container", lambda *a, **k: sx.ContainerResult(
        returncode=125, stdout="Unable to find image", error="Docker image x is not available on this host"))
    ctx = CheckContext(bundle=_bundle(tmp_path))
    sx.run_tests_docker(ctx)
    assert not ctx.evidence
    assert {n.check for n in ctx.not_checked} == {"test_rerun", "coverage", "regression"}


def test_mutation_in_docker_counts_kills_against_passing_head_tests(tmp_path, monkeypatch):
    head_log = "PASSED tests/test_core.py::test_mul\nPASSED tests/test_core.py::test_add\n"
    _fake_runs(monkeypatch, head_log, head_log, '{"/testbed/calc/core.py": [2, 3, 4]}')
    ctx = CheckContext(bundle=_bundle(tmp_path))
    sx.run_tests_docker(ctx)

    seen = {}

    def fake_mut(harness, script, limits, patch=None, mutant_sources=None, timeout=None):
        seen["n"] = len(mutant_sources)
        seen["patch"] = patch
        files = {}
        for i in mutant_sources:
            killed = i % 2 == 0
            files[f"mut-m{i}.log"] = head_log.replace("PASSED tests/test_core.py::test_add",
                                                      "FAILED tests/test_core.py::test_add") if killed else head_log
            files[f"mut-m{i}.exit"] = "1" if killed else "0"
        return sx.ContainerResult(returncode=0, stdout="SPECTRACT_READY", files=files)

    monkeypatch.setattr(sx, "run_container", fake_mut)
    monkeypatch.setenv("SPECTRACT_MUTATION_MAX_DOCKER", "4")
    sx.run_mutation_docker(ctx)
    mut = _evidence(ctx, "mutation")
    assert seen["n"] == 4 and seen["patch"]
    assert mut.metrics["killed"] == 2 and mut.metrics["total"] == 4


def test_mutation_can_be_switched_off(tmp_path, monkeypatch):
    monkeypatch.setenv("SPECTRACT_DOCKER_MUTATION", "0")
    ctx = CheckContext(bundle=_bundle(tmp_path))
    sx.run_mutation_docker(ctx)
    assert ctx.not_checked[0].check == "mutation" and "switched off" in ctx.not_checked[0].reason


def test_rebuilt_patch_applies_with_git(tmp_path):
    import subprocess

    b = _bundle(tmp_path)
    repo = tmp_path / "work"
    for rel, text in b.base_files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    (tmp_path / "p.diff").write_text(sx.agent_patch(b))
    proc = subprocess.run(["git", "apply", str(tmp_path / "p.diff")], check=False, cwd=repo, capture_output=True, text=True,
                          env={"GIT_CEILING_DIRECTORIES": str(tmp_path), "PATH": "/usr/bin:/bin:/usr/local/bin"})
    assert proc.returncode == 0, proc.stderr
    assert (repo / "calc/core.py").read_text() == HEAD_SRC


# ---------------------------------------------------------------------------------------------- coverage hook
def test_coverage_hook_records_target_lines(tmp_path):
    import json
    import os
    import subprocess
    import sys

    target = tmp_path / "mod.py"
    target.write_text("def f(x):\n    if x:\n        return 1\n    return 2\n")
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(sx.COVERAGE_HOOK)
    out = tmp_path / "out"
    out.mkdir()
    env = {**os.environ, "PYTHONPATH": f"{hook}{os.pathsep}{tmp_path}", "SPECTRACT_COV_TARGETS": str(target),
           "SPECTRACT_COV_OUT": str(out)}
    subprocess.run([sys.executable, "-c", "import mod; mod.f(1)"], cwd=tmp_path, env=env, check=True)
    files = list(out.glob("cov-*.json"))
    assert files
    hits = set(json.loads(files[0].read_text())[str(target)])
    assert {1, 2, 3} <= hits and 4 not in hits


def test_statement_lines_maps_to_statement_heads():
    src = "@dec\ndef f(a,\n      b):\n    '''doc'''\n    x = (a +\n         b)\n    return x\n"
    m = sx.statement_lines(src)
    assert m[6][0] == 5  # continuation line -> its statement
    assert m[3][0] == 2 and 1 in m[3][1]  # decorated def header accepts the decorator line
    assert 4 not in m  # docstring


# ---------------------------------------------------------------------------------------------- mutants
def test_text_mutants_keep_the_rest_of_the_file():
    src = "x = f'{1}'  # keep\n\n\ndef g(a):\n    return a + 1  # comment\n"
    mutants = generate_text_mutants("m.py", src, {5})
    assert mutants
    for m in mutants:
        assert m.source.startswith("x = f'{1}'  # keep\n")
        assert "# comment" in m.source or "return None" in m.source
    assert any("(a - 1)" in m.source for m in mutants)


# ---------------------------------------------------------------------------------------------- static diff
def test_static_findings_are_diffed_against_base():
    head = [StaticIssue("ruff", "F401", "a.py", 3, "`os` imported but unused"),
            StaticIssue("ruff", "F841", "a.py", 40, "Local variable `x` is assigned to but never used"),
            StaticIssue("ruff", "F841", "a.py", 52, "Local variable `x` is assigned to but never used"),
            StaticIssue("mypy", "arg-type", "a.py", 60, 'Argument 1 to "f" has incompatible type "int"; expected "str"')]
    base = [StaticIssue("ruff", "F401", "a.py", 1, "`os` imported but unused"),
            StaticIssue("ruff", "F841", "a.py", 35, "Local variable `x` is assigned to but never used")]
    new, ignored = introduced(head, base, {"a.py": {52, 60}})
    assert ignored == 2
    assert [(i.code, i.line) for i in new] == [("F841", 52), ("arg-type", 60)]  # the one on a changed line


def test_normalised_message_ignores_numbers():
    assert normalise_message("Name 'x' already defined on line 12") == normalise_message("Name 'x' already defined on line 99")


def test_pipeline_dispatches_swebench_bundles_to_docker(tmp_path, monkeypatch):
    """A bundle with swebench.yaml runs its tests through the Docker backend, not the host pytest runner."""
    from spectract import pipeline

    called = []
    monkeypatch.setattr(pipeline, "run_tests_docker", lambda ctx: called.append("docker"))
    monkeypatch.setattr(pipeline, "run_tests", lambda ctx: called.append("host"))
    ctx = CheckContext(bundle=_bundle(tmp_path))
    ctx.results["execute_code"] = True
    pipeline._tests({"ctx": ctx})
    monkeypatch.setenv("SPECTRACT_DOCKER", "0")
    pipeline._tests({"ctx": ctx})
    assert called == ["docker", "host"]


def test_no_spec_means_ac_tested_not_applicable(tmp_path):
    from spectract.checks.business import run_business_checks
    from spectract.decision import decide
    from spectract.models import CheckReport

    ctx = CheckContext(bundle=_bundle(tmp_path))
    run_business_checks(ctx)
    skip = next(n for n in ctx.not_checked if n.check == "ac_tested")
    assert skip.reason.startswith("Not applicable")
    report = CheckReport(mr_id="x", title="x", requirements=[], trace=[], findings=[], evidence=[],
                         not_checked=ctx.not_checked, changed_files=[], llm_provider="none", llm_checks_ran=False,
                         code_executed=True, timings={})
    tests = next(v for v in decide(report, 20).verdicts if v.artifact.value == "tests")
    assert not any("ac_tested" in r for r in tests.reasons)




def test_generated_test_command_quotes_survive_bash(tmp_path):
    """The harness test command (with an env assignment, as for SymPy) and directives with spaces reach the program
    intact. Runs only the generated `timeout ... bash -c` line, with `printf` standing in for the test runner."""
    import shutil
    import subprocess

    if not shutil.which("timeout") or not shutil.which("bash"):
        pytest.skip("coreutils timeout not available")
    harness = {"repo": "sympy/sympy", "test_cmd": "PYTHONWARNINGS='ignore::UserWarning' printf '%s|'"}
    script = sx.build_script(harness, apply_patch=False, runs=[("base", ["a b.py", "it's.py"])])
    line = next(ln for ln in script.splitlines() if ln.startswith("timeout "))
    line = line.replace("/spectract/out", str(tmp_path))
    subprocess.run(["bash", "-c", line], check=True, timeout=30)
    assert (tmp_path / "base.log").read_text() == "a b.py|it's.py|"
    assert (tmp_path / "base.exit").read_text().strip() == "0"


def test_coverage_is_a_separate_traced_run_and_mutation_has_a_budget():
    script = sx.build_script(HARNESS, apply_patch=True, runs=[("head", ["tests/test_core.py"])],
                             coverage_targets=["calc/core.py"], coverage_timeout=120)
    head_at = script.index("/spectract/out/head.log")
    cov_at = script.index("/spectract/out/cov.log")
    assert script.index("SPECTRACT_COV_TARGETS") > head_at  # outcomes never come from the traced run
    assert cov_at > script.index("SPECTRACT_COV_TARGETS")
    assert "timeout -k 10 120 " in script and "head.secs" in script
    mut = sx.build_script(HARNESS, apply_patch=True, runs=[("mut", ["t.py"])], mutants=[(0, "calc/core.py")], budget=300)
    assert "LOOP=$SECONDS" in mut and "if [ $((SECONDS - LOOP)) -lt 300 ]; then" in mut


def test_head_timeout_does_not_count_unrun_tests_as_broken(tmp_path, monkeypatch):
    base_log = "PASSED tests/test_core.py::test_mul\nPASSED tests/test_core.py::test_div\n"
    head_log = "PASSED tests/test_core.py::test_mul\n"  # killed by timeout before test_div ran

    def fake(harness, script, limits, patch=None, mutant_sources=None, timeout=None):
        if "/spectract/out/head.log" in script:
            return sx.ContainerResult(returncode=0, stdout="SPECTRACT_READY",
                                      files={"head.log": head_log, "head.exit": "124"})
        return _result("base", base_log)

    monkeypatch.setattr(sx, "run_container", fake)
    ctx = CheckContext(bundle=_bundle(tmp_path))
    sx.run_tests_docker(ctx)
    reg = _evidence(ctx, "regression")
    assert reg.metrics["broken"] == 0 and not reg.passed  # not broken, but not verified either
    assert not _evidence(ctx, "test_rerun").passed


def test_huge_integer_literals_do_not_crash_numeric_value():
    import ast

    from spectract.checks.pyutil import numeric_value, numbers_in_code

    tree = ast.parse("x = -" + "9" * 400 + "\ny = 2.5\n")
    assert numeric_value(tree.body[0].value) is None
    assert [u.value for u in numbers_in_code(tree)] == [2.5]


def test_in_package_tests_layout_keeps_sources_as_sources(tmp_path):
    from spectract.swebench import REPO_LAYOUT

    for repo in ("sympy/sympy", "astropy/astropy", "scikit-learn/scikit-learn", "matplotlib/matplotlib"):
        src, tests = REPO_LAYOUT[repo]
        assert tests != src
    src, tests = REPO_LAYOUT["sympy/sympy"]
    b = Bundle(root=tmp_path, meta={"src_dir": src, "tests_dir": tests}, texts={}, repo_files={}, base_files={},
               regression_files={})
    assert b.is_source_file("sympy/matrices/common.py")
    assert b.is_test_file("sympy/matrices/tests/test_commonmatrix.py")
    assert not b.is_source_file("sympy/matrices/tests/test_commonmatrix.py")
