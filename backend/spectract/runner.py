"""Running a repository's tests in an isolated copy. Spectract never trusts test results reported by the agent."""

from __future__ import annotations

import json
import os
import platform
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from .config import settings


@dataclass
class TestCase:
    nodeid: str
    file: str
    name: str
    outcome: str  # passed | failed | error | skipped
    message: str = ""


@dataclass
class TestRun:
    ok: bool  # process ran and produced a report
    returncode: int
    cases: list[TestCase] = field(default_factory=list)
    output: str = ""
    coverage: dict | None = None
    line_contexts: dict[str, dict[int, list[str]]] = field(default_factory=dict)
    timed_out: bool = False

    @property
    def counts(self) -> dict[str, int]:
        out = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
        for c in self.cases:
            out[c.outcome] = out.get(c.outcome, 0) + 1
        out["total"] = len(self.cases)
        return out

    @property
    def all_passed(self) -> bool:
        c = self.counts
        return self.ok and c["total"] > 0 and c["failed"] == 0 and c["error"] == 0


def make_workspace(files: dict[str, str], extra: dict[str, str] | None = None) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="spectract-"))
    for rel, text in {**files, **(extra or {})}.items():
        target = tmp / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return tmp


def remove_workspace(path: Path) -> None:
    def _onerror(func, p, _exc_info):
        try:
            os.chmod(p, stat.S_IRWXU)
            func(p)
        except OSError:
            pass

    shutil.rmtree(path, onerror=_onerror)


# The code under test comes from the merge request, i.e. it is untrusted. It gets a minimal environment:
# no API keys, no GitHub token, no database URL, nothing from the server's own configuration.
_SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TZ", "SYSTEMROOT", "TMPDIR", "TEMP", "TMP")


_COV_CTX_PLUGIN_NAME = "_spectract_covctx"
_COV_CTX_PLUGIN_SRC = '''"""Internal pytest plugin to record per-test coverage contexts (nodeid|phase)."""

import coverage


def _switch(label: str) -> None:
    cov = coverage.Coverage.current()
    if cov is not None:
        cov.switch_context(label)


def pytest_runtest_setup(item):
    _switch(f"{item.nodeid}|setup")


def pytest_runtest_call(item):
    _switch(f"{item.nodeid}|run")


def pytest_runtest_teardown(item):
    _switch(f"{item.nodeid}|teardown")


def pytest_runtest_logfinish(nodeid, location):
    _switch("")
'''


def _env(workdir: Path, src_dir: str, per_test_coverage: bool = False) -> dict[str, str]:
    env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
    env["HOME"] = str(workdir)
    env["PYTHONPATH"] = os.pathsep.join([str(workdir / src_dir), str(workdir)])
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    if per_test_coverage:
        # Python 3.12+ sys.monitoring (sysmon) disables per-line probes after first hit and drops dynamic contexts.
        env["COVERAGE_CORE"] = "ctrace"
    return env


def _read_line_contexts(cov_file: Path, workdir: Path) -> dict[str, dict[int, list[str]]]:
    """Read per-line test contexts from a coverage.py SQLite data file."""
    try:
        from coverage import CoverageData
    except ImportError:  # pragma: no cover
        return {}
    if not cov_file.exists():
        return {}
    data = CoverageData(basename=str(cov_file))
    try:
        data.read()
    except Exception:
        return {}
    out: dict[str, dict[int, list[str]]] = {}
    wd_resolved = workdir.resolve()
    for raw_file in data.measured_files():
        try:
            rel = Path(raw_file).resolve().relative_to(wd_resolved).as_posix()
        except ValueError:
            continue
        by_line = data.contexts_by_lineno(raw_file)
        cleaned = {ln: sorted(c for c in ctxs if c) for ln, ctxs in by_line.items()}
        cleaned = {ln: ctxs for ln, ctxs in cleaned.items() if ctxs}
        if cleaned:
            out[rel] = cleaned
    return out


def _parse_junit(path: Path) -> list[TestCase]:
    if not path.exists():
        return []
    cases: list[TestCase] = []
    root = ET.parse(path).getroot()
    for tc in root.iter("testcase"):
        classname = tc.get("classname", "")
        name = tc.get("name", "")
        file = tc.get("file") or classname.replace(".", "/") + ".py"
        outcome, message = "passed", ""
        for child in tc:
            if child.tag in ("failure", "error", "skipped"):
                outcome = {"failure": "failed", "error": "error", "skipped": "skipped"}[child.tag]
                message = (child.get("message") or child.text or "")[:500]
                break
        cases.append(TestCase(nodeid=f"{classname}::{name}", file=file, name=name, outcome=outcome, message=message))
    return cases


def run_pytest(
    workdir: Path,
    targets: list[str],
    src_dir: str = "src",
    with_coverage: bool = False,
    per_test_coverage: bool = False,
    fail_fast: bool = False,
    timeout: int | None = None,
) -> TestRun:
    junit = workdir / ".spectract-junit.xml"
    junit.unlink(missing_ok=True)
    cov_data = workdir / ".spectract-coverage"
    cov_data.unlink(missing_ok=True)
    pytest_args = ["-q", "-p", "no:cacheprovider", "--no-header", "-o", "addopts=", f"--junitxml={junit}"]
    if fail_fast:
        pytest_args.append("-x")
    use_ctx = with_coverage and per_test_coverage
    if use_ctx:
        (workdir / f"{_COV_CTX_PLUGIN_NAME}.py").write_text(_COV_CTX_PLUGIN_SRC, encoding="utf-8")
        pytest_args += ["-p", _COV_CTX_PLUGIN_NAME]
    if with_coverage:
        cmd = [sys.executable, "-m", "coverage", "run", "--branch", f"--source={src_dir}",
               "--data-file=.spectract-coverage", "-m", "pytest", *pytest_args, *targets]
    else:
        cmd = [sys.executable, "-m", "pytest", *pytest_args, *targets]
    try:
        proc = subprocess.run(
            cmd, cwd=workdir, env=_env(workdir, src_dir, per_test_coverage=use_ctx), capture_output=True, text=True,
            timeout=timeout or settings.test_timeout,
        )
    except subprocess.TimeoutExpired:
        return TestRun(ok=False, returncode=-1, output="timeout", timed_out=True)
    run = TestRun(ok=junit.exists(), returncode=proc.returncode, cases=_parse_junit(junit),
                  output=(proc.stdout + proc.stderr)[-4000:])
    if with_coverage and cov_data.exists():
        cov_json = workdir / ".spectract-coverage.json"
        subprocess.run(
            [sys.executable, "-m", "coverage", "json", "--data-file=.spectract-coverage", "-o", str(cov_json), "-q"],
            cwd=workdir, env=_env(workdir, src_dir), capture_output=True, text=True, timeout=60,
        )
        if cov_json.exists():
            run.coverage = json.loads(cov_json.read_text())
        if use_ctx:
            run.line_contexts = _read_line_contexts(cov_data, workdir)
    return run


def _set_readonly(root: Path) -> None:
    if not root.exists():
        return
    for p in sorted(root.rglob("*"), reverse=True):
        try:
            mode = p.stat().st_mode
            p.chmod(mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH)
        except OSError:
            pass


def run_probe_pytest(
    workdir: Path,
    probe_target: str,
    src_dir: str = "src",
    timeout: int | None = None,
) -> TestRun:
    """Execute a single LLM-generated probe test inside a hardened, read-only-source sandbox."""
    junit = workdir / ".spectract-probe-junit.xml"
    junit.unlink(missing_ok=True)
    _set_readonly(workdir / src_dir)

    spectract_root = str(Path(__file__).resolve().parents[1])
    env = _env(workdir, src_dir)
    env["PYTHONPATH"] = os.pathsep.join([str(workdir / src_dir), str(workdir), spectract_root])
    env["HYPOTHESIS_STORAGE_DIRECTORY"] = str(workdir / ".hypothesis")

    pytest_args = [
        "-q", "-p", "no:cacheprovider", "--no-header", "--tb=short",
        "-o", "addopts=", f"--junitxml={junit}", probe_target,
    ]
    cmd = [sys.executable, "-m", "spectract._probe_exec", *pytest_args]

    mode = settings.sandbox_mode.lower()
    if mode == "bwrap" and platform.system() == "Linux" and shutil.which("bwrap"):
        cmd = [
            "bwrap", "--unshare-net", "--unshare-pid", "--die-with-parent",
            "--ro-bind", "/", "/", "--bind", str(workdir), str(workdir),
            "--chdir", str(workdir), "--", *cmd,
        ]
    elif mode == "seatbelt" and platform.system() == "Darwin" and shutil.which("sandbox-exec"):
        profile = f'(version 1)(allow default)(deny network*)(deny file-write* (subpath "{workdir / src_dir}"))'
        cmd = ["sandbox-exec", "-p", profile, *cmd]

    limit = timeout or settings.probe_timeout
    proc = subprocess.Popen(
        cmd, cwd=workdir, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return TestRun(ok=False, returncode=-1, output="probe timeout", timed_out=True)

    return TestRun(
        ok=junit.exists(),
        returncode=proc.returncode,
        cases=_parse_junit(junit),
        output=(stdout + stderr)[-4000:],
    )
