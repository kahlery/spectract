"""Running a repository's tests in an isolated copy. Spectract never trusts test results reported by the agent."""

from __future__ import annotations

import json
import os
import shutil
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
    shutil.rmtree(path, ignore_errors=True)


# The code under test comes from the merge request, i.e. it is untrusted. It gets a minimal environment:
# no API keys, no GitHub token, no database URL, nothing from the server's own configuration.
_SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TZ", "SYSTEMROOT", "TMPDIR", "TEMP", "TMP")


def _env(workdir: Path, src_dir: str) -> dict[str, str]:
    env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
    env["HOME"] = str(workdir)
    env["PYTHONPATH"] = os.pathsep.join([str(workdir / src_dir), str(workdir)])
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    return env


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
    fail_fast: bool = False,
    timeout: int | None = None,
) -> TestRun:
    junit = workdir / ".spectract-junit.xml"
    junit.unlink(missing_ok=True)
    pytest_args = ["-q", "-p", "no:cacheprovider", "--no-header", "-o", "addopts=", f"--junitxml={junit}"]
    if fail_fast:
        pytest_args.append("-x")
    if with_coverage:
        cmd = [sys.executable, "-m", "coverage", "run", "--branch", f"--source={src_dir}",
               "--data-file=.spectract-coverage", "-m", "pytest", *pytest_args, *targets]
    else:
        cmd = [sys.executable, "-m", "pytest", *pytest_args, *targets]
    try:
        proc = subprocess.run(
            cmd, cwd=workdir, env=_env(workdir, src_dir), capture_output=True, text=True,
            timeout=timeout or settings.test_timeout,
        )
    except subprocess.TimeoutExpired:
        return TestRun(ok=False, returncode=-1, output="timeout", timed_out=True)
    run = TestRun(ok=junit.exists(), returncode=proc.returncode, cases=_parse_junit(junit),
                  output=(proc.stdout + proc.stderr)[-4000:])
    if with_coverage and (workdir / ".spectract-coverage").exists():
        cov_json = workdir / ".spectract-coverage.json"
        subprocess.run(
            [sys.executable, "-m", "coverage", "json", "--data-file=.spectract-coverage", "-o", str(cov_json), "-q"],
            cwd=workdir, env=_env(workdir, src_dir), capture_output=True, text=True, timeout=60,
        )
        if cov_json.exists():
            run.coverage = json.loads(cov_json.read_text())
    return run
