"""Test execution for SWE-bench bundles inside the official per-instance Docker images.

A bundle imported with ``import-swebench`` carries ``swebench.yaml``: the instance image, the repository path in it
(/testbed), the conda environment and the harness test command. Instead of running pytest on the host, the
test re-run, coverage, regression gate and mutation testing then run in that image:

    docker run --rm --network none --cpus 2 --memory 3g --pids-limit 512 --pull never <image> bash /spectract/run.sh

The script activates the ``testbed`` conda environment, applies the agent patch (head) or not (base), and runs
``test_cmd <directives>``; its log is parsed with the repository's log format (pytest -rA, Django runtests, SymPy
bin/test). The harness' own eval script is never used: it applies the gold test_patch and runs FAIL_TO_PASS, which
are the answer key. Only the agent patch, Spectract's run script, a coverage hook and mutant files are mounted.

    test re-run   test files the agent's patch adds or changes; without any, the files holding the PASS_TO_PASS
                  tests. Only tests that fail at head but not at base count (pre-existing failures are ignored).
    regression    the PASS_TO_PASS files at base and at head; only the PASS_TO_PASS ids are scored.
    coverage      changed source lines executed by the head run (a sys.settrace hook, works on Python 3.6+).
    mutation      at most SPECTRACT_MUTATION_MAX_DOCKER mutants of the changed lines, all in one container run.

Limits come from the environment (see :func:`DockerLimits.from_env`); the CLI sets them from its flags.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from ..models import ArtifactType as A
from ..models import EvidenceKind as K
from ..models import Question as Q
from ..runner import TestCase, TestRun
from .context import CheckContext

MOUNT = "/spectract"
CONTAINER_LABEL = "spectract=swebench-exec"
# Repositories with compiled extensions: after a patch that touches non-Python build inputs, the harness re-installs.
COMPILED_REPOS = {"astropy/astropy", "scikit-learn/scikit-learn", "matplotlib/matplotlib"}
BUILD_SUFFIXES = (".pyx", ".pxd", ".c", ".cpp", ".h", ".f", "setup.py", "setup.cfg", "pyproject.toml")
NON_TEST_EXTS = (".json", ".png", "csv", ".txt", ".md", ".jpg", ".jpeg", ".pkl", ".yml", ".yaml", ".toml")
DJANGO_EVAL_COMMANDS = [  # swebench harness constants for django/django (locale for the test runner)
    "sed -i '/en_US.UTF-8/s/^# //g' /etc/locale.gen && locale-gen >/dev/null 2>&1 || true",
    "export LANG=en_US.UTF-8", "export LANGUAGE=en_US:en", "export LC_ALL=en_US.UTF-8",
]


# ------------------------------------------------------------------------------------------ configuration
@dataclass
class DockerLimits:
    cpus: str = "2"
    memory: str = "3g"
    pids: int = 512
    network: str = "none"
    timeout: int = 1800  # seconds for one container run (head, base, or the whole mutation loop)
    test_timeout: int = 900  # seconds for one test command inside the container
    mutation: bool = True
    mutation_max: int = 20
    mutation_budget: int = 900  # seconds for the whole mutation loop of one bundle
    coverage_timeout: int = 300  # seconds for the traced (coverage) run; partial coverage counts as missing
    docker: str = "docker"
    pull: str = "never"  # never pull implicitly: images are pulled (and tracked) by the operator

    @classmethod
    def from_env(cls) -> DockerLimits:
        e = os.environ.get
        return cls(cpus=e("SPECTRACT_DOCKER_CPUS") or "2", memory=e("SPECTRACT_DOCKER_MEMORY") or "3g",
                   pids=int(e("SPECTRACT_DOCKER_PIDS") or 512), network=e("SPECTRACT_DOCKER_NETWORK") or "none",
                   timeout=int(e("SPECTRACT_DOCKER_TIMEOUT") or 1800),
                   test_timeout=int(e("SPECTRACT_DOCKER_TEST_TIMEOUT") or 900),
                   mutation=(e("SPECTRACT_DOCKER_MUTATION") or "1").lower() not in ("0", "false", "no"),
                   mutation_max=int(e("SPECTRACT_MUTATION_MAX_DOCKER") or 20),
                   mutation_budget=int(e("SPECTRACT_DOCKER_MUTATION_BUDGET") or 900),
                   coverage_timeout=int(e("SPECTRACT_DOCKER_COVERAGE_TIMEOUT") or 300),
                   docker=e("SPECTRACT_DOCKER_BIN") or "docker", pull=e("SPECTRACT_DOCKER_PULL") or "never")

    def cache_key(self) -> str:
        """Settings that change the report (not the resource limits)."""
        return f"docker:mut{self.mutation_max if self.mutation else 0}b{self.mutation_budget}c{self.coverage_timeout}"


def docker_enabled() -> bool:
    return (os.environ.get("SPECTRACT_DOCKER") or "1").lower() not in ("0", "false", "no")


def uses_docker(bundle) -> bool:
    return bool(getattr(bundle, "harness", None)) and docker_enabled()


# ------------------------------------------------------------------------------------------ directives
def is_test_path(path: str) -> bool:
    from ..swebench import is_test_path as _is_test

    return _is_test(path)


def test_directives(repo: str, files: list[str]) -> list[str]:
    """Test-command arguments for test files, as swebench get_test_directives builds them."""
    out: list[str] = []
    for d in files:
        if any(d.endswith(ext) for ext in NON_TEST_EXTS):
            continue
        if repo == "django/django":
            if not d.startswith("tests/"):
                continue  # runtests.py only resolves labels below tests/
            d = d.removesuffix(".py")
            d = d[len("tests/"):].replace("/", ".")
        if d not in out:
            out.append(d)
    return out


def agent_test_files(bundle) -> list[str]:
    """Python test modules the agent's patch adds or changes (conftest.py and deleted files excluded)."""
    repo = bundle.harness.get("repo", "")
    out = []
    for p in bundle.changed_files():
        if not p.endswith(".py") or p not in bundle.repo_files or not is_test_path(p) or p.endswith("conftest.py"):
            continue
        if repo == "django/django" and not p.startswith("tests/"):
            continue
        out.append(p)
    return out


# ------------------------------------------------------------------------------------------ log parsers
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_PYTEST_STATUS = ("PASSED", "FAILED", "SKIPPED", "ERROR", "XFAIL", "XPASS")
_OUTCOME = {"PASSED": "passed", "XPASS": "passed", "FAILED": "failed", "ERROR": "error", "SKIPPED": "skipped",
            "XFAIL": "skipped"}


def parse_pytest(log: str) -> dict[str, str]:
    """`pytest -rA` short summary lines: 'PASSED path::name', 'FAILED path::name - msg'."""
    out: dict[str, str] = {}
    for line in _ANSI.sub("", log).splitlines():
        line = line.strip()
        if not line.startswith(_PYTEST_STATUS):
            continue
        if line.startswith("FAILED"):
            line = line.replace(" - ", " ")
        parts = line.split()
        if len(parts) < 2 or parts[0] not in _PYTEST_STATUS:
            continue
        out[parts[1]] = parts[0]
    return out


_DJANGO_PASS = (" ... ok", " ... OK", " ...  OK")
_DJANGO_QUIRKS = [
    re.compile(r"^(.*?)\s\.\.\.\sTesting\ against\ Django\ installed\ in\ ((?s:.*?))\ silenced\)\.\nok$", re.MULTILINE),
    re.compile(r"^(.*?)\s\.\.\.\sInternal\ Server\ Error:\ \/(.*)\/\nok$", re.MULTILINE),
    re.compile(r"^(.*?)\s\.\.\.\sSystem check identified no issues \(0 silenced\)\nok$", re.MULTILINE),
]


def parse_django(log: str) -> dict[str, str]:
    """Django runtests --verbosity 2: 'test_x (module.Class) ... ok' (or a docstring line instead of the id)."""
    out: dict[str, str] = {}
    prev = None
    for raw in log.splitlines():
        line = raw.strip()
        if " ... " in line:
            prev = line.split(" ... ")[0]
        for suffix in _DJANGO_PASS:
            if line.endswith(suffix):
                out[line.rsplit(suffix, 1)[0]] = "PASSED"
                break
        if " ... skipped" in line:
            out[line.split(" ... skipped")[0]] = "SKIPPED"
        if " ... expected failure" in line:
            out[line.split(" ... expected failure")[0]] = "SKIPPED"
        if line.endswith(" ... FAIL"):
            out[line.split(" ... FAIL")[0]] = "FAILED"
        if line.endswith(" ... ERROR"):
            out[line.split(" ... ERROR")[0]] = "ERROR"
        if line.startswith(("FAIL: ", "ERROR: ")):
            status, _, test = line.partition(": ")
            test = test.strip()
            if test and out.get(test) != "PASSED":
                out[test] = "FAILED" if status == "FAIL" else "ERROR"
        if line.startswith("ok") and prev is not None and line in ("ok", "OK"):
            out[prev] = "PASSED"
    for pat in _DJANGO_QUIRKS:
        for m in pat.finditer(log):
            out[m.group(1)] = "PASSED"
    return out


_SYMPY_FAIL = re.compile(r"(_*) (.*)\.py:(.*) (_*)")
_SYMPY_FILE = re.compile(r"^(\S+\.py)\[\d+\]")


def parse_sympy(log: str) -> dict[str, str]:
    """SymPy bin/test --verbose: 'test_name ok', 'test_name F', 'test_name E'."""
    out: dict[str, str] = {}
    for m in _SYMPY_FAIL.findall(log):
        out[f"{m[1]}.py:{m[2]}"] = "FAILED"
    for raw in log.splitlines():
        line = raw.strip()
        if not line.startswith("test_"):
            continue
        name = line.split()[0]
        if line.endswith(" E"):
            out[name] = "ERROR"
        elif line.endswith(" F"):
            out[name] = "FAILED"
        elif line.endswith(" ok"):
            out[name] = "PASSED"
        elif line.endswith((" s", " skipped", " f")):  # skipped / expected failure
            out.setdefault(name, "SKIPPED")
    return out


def sympy_files(log: str) -> dict[str, str]:
    """test name -> file, from the 'sympy/x/tests/test_y.py[12]' headers of bin/test --verbose."""
    out: dict[str, str] = {}
    current = None
    for raw in log.splitlines():
        line = raw.strip()
        m = _SYMPY_FILE.match(line)
        if m:
            current = m.group(1)
            continue
        if current and line.startswith("test_"):
            out.setdefault(line.split()[0], current)
    return out


def parser_for(repo: str):
    """The repository's log parser: the swebench package's if it is installed, else Spectract's own."""
    own = {"django/django": parse_django, "sympy/sympy": parse_sympy}.get(repo, parse_pytest)
    try:  # pragma: no cover - optional package
        from swebench.harness.log_parsers import MAP_REPO_TO_PARSER  # type: ignore

        theirs = MAP_REPO_TO_PARSER[repo]
    except Exception:  # noqa: BLE001 - not installed / unknown repo
        return own

    def parse(log: str) -> dict[str, str]:  # pragma: no cover - optional package
        for args in ((log, None), (log,)):
            try:
                result = theirs(*args)
                return {k: (v.value if hasattr(v, "value") else str(v)) for k, v in result.items()}
            except TypeError:
                continue
            except Exception:  # noqa: BLE001 - fall back to our parser
                break
        return own(log)

    return parse


def to_test_run(statuses: dict[str, str], repo: str, files: dict[str, str] | None, log: str, ok: bool,
                returncode: int, timed_out: bool = False) -> TestRun:
    """Parsed statuses as a TestRun whose cases know their test file (where it can be determined)."""
    from ..swebench import test_file_for

    sym = sympy_files(log) if repo == "sympy/sympy" else {}
    cases = []
    for nodeid, status in statuses.items():
        if "::" in nodeid:
            file = nodeid.split("::", 1)[0]
        elif repo == "sympy/sympy":
            file = sym.get(nodeid, "")
        else:
            found = test_file_for(nodeid, repo, files)
            file = found[0] if found else ""
        name = nodeid.split("::")[-1]
        cases.append(TestCase(nodeid=nodeid, file=file, name=name, outcome=_OUTCOME.get(status, "error")))
    return TestRun(ok=ok and bool(cases), returncode=returncode, cases=cases, output=log[-4000:], timed_out=timed_out)


# ------------------------------------------------------------------------------------------ container runs
COVERAGE_HOOK = r'''
# Spectract line-coverage hook (sys.settrace), loaded as sitecustomize; Python 3.6+.
import atexit, json, os, sys, threading
_targets = set(p for p in os.environ.get("SPECTRACT_COV_TARGETS", "").split(os.pathsep) if p)
_hits = {}
def _local(frame, event, arg):
    if event == "line":
        _hits.setdefault(frame.f_code.co_filename, set()).add(frame.f_lineno)
    return _local
def _global(frame, event, arg):
    if frame.f_code.co_filename in _targets:
        _hits.setdefault(frame.f_code.co_filename, set()).add(frame.f_lineno)
        return _local
    return None
def _dump():
    try:
        out = os.environ.get("SPECTRACT_COV_OUT", "/spectract/out")
        with open(os.path.join(out, "cov-%d.json" % os.getpid()), "w") as fh:
            json.dump({k: sorted(v) for k, v in _hits.items()}, fh)
    except Exception:
        pass
def _term(signum, frame):
    _dump()
    os._exit(143)
if _targets:
    sys.settrace(_global)
    threading.settrace(_global)
    atexit.register(_dump)
    try:
        import signal
        signal.signal(signal.SIGTERM, _term)
    except Exception:
        pass
'''


@dataclass
class ContainerResult:
    returncode: int
    stdout: str
    files: dict[str, str] = field(default_factory=dict)  # out/<name> -> text
    timed_out: bool = False
    seconds: float = 0.0
    error: str = ""


def docker_command(limits: DockerLimits, image: str, host_dir: str, name: str) -> list[str]:
    return [limits.docker, "run", "--rm", "--name", name, "--label", CONTAINER_LABEL,
            "--network", limits.network, "--cpus", str(limits.cpus), "--memory", str(limits.memory),
            "--memory-swap", str(limits.memory), "--pids-limit", str(limits.pids), "--pull", limits.pull,
            "-v", f"{host_dir}:{MOUNT}", "-w", "/testbed", "--entrypoint", "/bin/bash", image, f"{MOUNT}/run.sh"]


def _q(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


def build_script(harness: dict, *, apply_patch: bool, runs: list[tuple[str, list[str]]],
                 coverage_targets: list[str] | None = None, mutants: list[tuple[int, str]] | None = None,
                 install: bool = False, test_timeout: int = 900, coverage_timeout: int = 300,
                 budget: int | None = None) -> str:
    """The bash script run in the container.

    runs: (log name, directives) test commands to run in order (logs go to /spectract/out/<name>.log).
    coverage_targets: after `runs`, the first run's directives are repeated as 'cov' with the line-tracing hook on
             (tracing slows hot code a lot, so test outcomes never come from the traced run).
    mutants: (index, path) - for each, the file /spectract/mutants/<index> replaces /testbed/<path> while `runs`
             repeat with logs named '<name>-m<index>'; with `budget`, mutants not started within that many seconds
             of the loop are skipped.
    """
    conda_env = harness.get("conda_env") or "testbed"
    repo_dir = harness.get("repo_dir_in_image") or "/testbed"
    test_cmd = harness["test_cmd"]
    lines = ["#!/bin/bash", "set -u", "mkdir -p /spectract/out",
             "source /opt/miniconda3/bin/activate", f"conda activate {conda_env}", f"cd {repo_dir}",
             "git config --global --add safe.directory '*' 2>/dev/null || true"]
    eval_commands = list(harness.get("eval_commands") or [])
    if not eval_commands and harness.get("repo") == "django/django":
        eval_commands = DJANGO_EVAL_COMMANDS
    lines += eval_commands
    if apply_patch:
        lines += [
            "P=/spectract/agent.patch",
            'if [ -s "$P" ]; then',
            ('  git apply --whitespace=nowarn "$P" || git apply --whitespace=nowarn --recount "$P" '
             '|| patch --batch --fuzz=5 -p1 -i "$P" || { echo SPECTRACT_PATCH_FAILED; exit 97; }'),
            "fi",
        ]
    if install and harness.get("install"):
        lines.append(f"{harness['install']} > /spectract/out/install.log 2>&1 || echo SPECTRACT_INSTALL_FAILED")
    lines += ["export PYTHONDONTWRITEBYTECODE=1", "echo SPECTRACT_READY"]

    def _run(name: str, directives: list[str], timeout: int = test_timeout) -> list[str]:
        args = " ".join(_q(d) for d in directives)
        inner = _q(test_cmd + ' "$@"')
        return ["S=$SECONDS",
                (f"timeout -k 10 {int(timeout)} bash -c {inner} _ {args} "
                 f"> /spectract/out/{name}.log 2>&1; echo $? > /spectract/out/{name}.exit"),
                f"echo $((SECONDS - S)) > /spectract/out/{name}.secs"]

    if not mutants:
        for name, directives in runs:
            lines += _run(name, directives)
        if coverage_targets and runs:
            lines += ['export PYTHONPATH="/spectract/cov${PYTHONPATH:+:$PYTHONPATH}"',
                      "export SPECTRACT_COV_TARGETS=" + _q(os.pathsep.join(f"{repo_dir}/{p}" for p in coverage_targets)),
                      "export SPECTRACT_COV_OUT=/spectract/out"]
            lines += _run("cov", runs[0][1], timeout=min(coverage_timeout, test_timeout))
        return "\n".join(lines) + "\n"

    paths = sorted({p for _, p in mutants})
    lines.append("mkdir -p /tmp/spectract-orig")
    for p in paths:
        lines.append(f"cp --parents {_q(p)} /tmp/spectract-orig/")
    lines.append("LOOP=$SECONDS")
    for idx, p in mutants:
        stem = Path(p).stem
        cache = f"{Path(p).parent.as_posix()}/__pycache__/{stem}.*.pyc" if Path(p).parent.as_posix() != "." else \
            f"__pycache__/{stem}.*.pyc"
        if budget:
            lines.append(f"if [ $((SECONDS - LOOP)) -lt {int(budget)} ]; then")
        lines += [f"cp /spectract/mutants/{idx} {_q(p)}", f"rm -f {cache}"]
        for name, directives in runs:
            lines += _run(f"{name}-m{idx}", directives)
        lines += [f"cp /tmp/spectract-orig/{_q(p)} {_q(p)}", f"rm -f {cache}"]
        if budget:
            lines.append("fi")
    return "\n".join(lines) + "\n"


def run_container(harness: dict, script: str, limits: DockerLimits, patch: str | None = None,
                  mutant_sources: dict[int, str] | None = None, timeout: int | None = None) -> ContainerResult:
    """Run `script` in the instance image with the given limits; returns stdout and everything written to out/."""
    image = harness["docker_image"]
    host = Path(tempfile.mkdtemp(prefix="spectract-docker-"))
    name = f"spectract-swe-{uuid.uuid4().hex[:10]}"
    try:
        (host / "out").mkdir()
        (host / "cov").mkdir()
        (host / "cov" / "sitecustomize.py").write_text(COVERAGE_HOOK)
        (host / "run.sh").write_text(script)
        if patch:
            (host / "agent.patch").write_text(patch if patch.endswith("\n") else patch + "\n")
        if mutant_sources:
            (host / "mutants").mkdir()
            for idx, text in mutant_sources.items():
                (host / "mutants" / str(idx)).write_text(text, encoding="utf-8")
        os.chmod(host, 0o777)
        for p in host.rglob("*"):
            os.chmod(p, 0o777 if p.is_dir() else 0o666)
        cmd = docker_command(limits, image, str(host), name)
        started = time.time()
        try:
            proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout or limits.timeout,
                                  errors="replace")
            rc, stdout, timed_out = proc.returncode, proc.stdout + proc.stderr, False
        except subprocess.TimeoutExpired as exc:
            subprocess.run([limits.docker, "kill", name], check=False, capture_output=True, timeout=60)  # only our container
            out = exc.stdout or b""
            rc, stdout, timed_out = -1, out.decode(errors="replace") if isinstance(out, bytes) else out, True
        except OSError as exc:
            return ContainerResult(returncode=-1, stdout="", error=f"docker could not be started: {exc}")
        files = {}
        for p in (host / "out").glob("*"):
            try:
                files[p.name] = p.read_text(errors="replace")
            except OSError:
                pass
        error = ""
        if rc == 125 or "Unable to find image" in stdout or "No such image" in stdout:
            error = f"Docker image {image} is not available on this host: {stdout.strip()[-300:]}"
        elif "SPECTRACT_PATCH_FAILED" in stdout:
            error = "The agent patch does not apply in the instance image."
        elif "SPECTRACT_READY" not in stdout and not timed_out:
            error = f"The container did not start the tests (exit {rc}): {stdout.strip()[-300:]}"
        return ContainerResult(returncode=rc, stdout=stdout[-8000:], files=files, timed_out=timed_out,
                               seconds=round(time.time() - started, 1), error=error)
    finally:
        shutil.rmtree(host, ignore_errors=True)


def _test_run_from(result: ContainerResult, name: str, harness: dict, files: dict[str, str]) -> TestRun:
    log = result.files.get(f"{name}.log", "")
    exit_text = result.files.get(f"{name}.exit", "").strip()
    rc = int(exit_text) if exit_text.lstrip("-").isdigit() else result.returncode
    statuses = parser_for(harness.get("repo", ""))(log)
    return to_test_run(statuses, harness.get("repo", ""), files, log, ok=not result.error and bool(log),
                       returncode=rc, timed_out=result.timed_out or rc == 124)


def merged_coverage(result: ContainerResult, repo_dir: str = "/testbed") -> dict[str, set[int]]:
    hits: dict[str, set[int]] = {}
    prefix = repo_dir.rstrip("/") + "/"
    for name, text in result.files.items():
        if not (name.startswith("cov-") and name.endswith(".json")):
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            continue
        for path, lines in data.items():
            rel = path.removeprefix(prefix)
            hits.setdefault(rel, set()).update(lines)
    return hits


def statement_lines(source: str) -> dict[int, tuple[int, frozenset[int]]]:
    """Map each line to (first line of the innermost statement containing it, lines whose execution counts for it).

    Compound statements (def, class, if, for, with, ...) count only with their header; their bodies have their
    own statements. A header counts as executed when any of its lines (or a decorator line) produced a line event.
    Docstrings are not statements here.
    """
    import ast

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    best: dict[int, tuple[int, int, frozenset[int]]] = {}  # line -> (span, first line, accepted lines)
    for node in ast.walk(tree):
        if not isinstance(node, ast.stmt):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue
        end = node.end_lineno or node.lineno
        body = getattr(node, "body", None)
        if isinstance(body, list) and body:
            end = max(node.lineno, body[0].lineno - 1)
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        accepted = frozenset(range(start, end + 1))
        span = end - start
        for ln in range(start, end + 1):
            if ln not in best or span < best[ln][0]:
                best[ln] = (span, node.lineno, accepted)
    return {ln: (first, acc) for ln, (_, first, acc) in best.items()}


# ------------------------------------------------------------------------------------------ checks
def _bundle_patch(bundle) -> str:
    """The agent patch: the importer's diff of base/ and repo/ (text files only), rebuilt from the bundle."""
    import difflib

    parts = []
    for p in bundle.changed_files():
        old = (bundle.base_files or {}).get(p)
        new = bundle.repo_files.get(p)
        a = f"a/{p}" if old is not None else "/dev/null"
        b = f"b/{p}" if new is not None else "/dev/null"
        body = "".join(difflib.unified_diff((old or "").splitlines(True), (new or "").splitlines(True), a, b, n=3))
        if not body:
            continue
        body = body.replace("\n\\ No newline at end of file", "")
        # unified_diff omits the "\ No newline" marker; add it for files without a trailing newline
        fixed = []
        for line in body.splitlines(True):
            fixed.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
        header = f"diff --git a/{p} b/{p}\n"
        if old is None:
            header += "new file mode 100644\n"
        elif new is None:
            header += "deleted file mode 100644\n"
        parts.append(header + "".join(fixed))
    return "".join(parts)


def agent_patch(bundle) -> str:
    """The patch to apply in the image: agent.patch from the bundle if present, else rebuilt from base/ and repo/."""
    stored = bundle.root / "agent.patch"
    if stored.exists():
        return stored.read_text(encoding="utf-8")
    return _bundle_patch(bundle)


def _scope_runs(ctx: CheckContext) -> tuple[list[str], list[str], list[str], str]:
    b = ctx.bundle
    h = b.harness
    agent_tests = agent_test_files(b)
    p2p_files = [f for f in (h.get("pass_to_pass_files") or []) if f in (b.base_files or b.repo_files)]
    rerun_files = agent_tests or p2p_files
    scope = ("the test files the agent's patch adds or changes" if agent_tests
             else "the existing test files that hold the PASS_TO_PASS tests (the patch adds no tests)")
    return agent_tests, p2p_files, rerun_files, scope


def run_tests_docker(ctx: CheckContext) -> None:
    b = ctx.bundle
    h = b.harness
    repo = h.get("repo", "")
    limits = DockerLimits.from_env()
    agent_tests, p2p_files, rerun_files, scope = _scope_runs(ctx)
    head_files = list(dict.fromkeys(agent_tests + p2p_files))
    base_files = list(dict.fromkeys([f for f in agent_tests if f in (b.base_files or {})] + p2p_files))
    if not head_files:
        for artifact, check in ((A.TEST_RESULTS, "test_rerun"), (A.CODE, "coverage"), (A.CODE, "regression")):
            ctx.skip(artifact, check, "No test files to run: the patch adds no tests and no PASS_TO_PASS file is known.")
        return
    changed_src = [p for p in b.changed_files() if b.is_source_file(p) and p in b.repo_files]
    install = repo in COMPILED_REPOS and any(p.endswith(BUILD_SUFFIXES) for p in b.changed_files())
    patch = agent_patch(b)

    head_script = build_script(h, apply_patch=True, runs=[("head", test_directives(repo, head_files))],
                               coverage_targets=changed_src, install=install, test_timeout=limits.test_timeout,
                               coverage_timeout=limits.coverage_timeout)
    head_res = run_container(h, head_script, limits, patch=patch)
    ctx.results["docker_head"] = head_res
    if head_res.error:
        reason = f"Tests could not be run in the SWE-bench image: {head_res.error}"
        for artifact, check in ((A.TEST_RESULTS, "test_rerun"), (A.CODE, "coverage"), (A.CODE, "regression")):
            ctx.skip(artifact, check, reason)
        if "patch does not apply" in head_res.error:
            ctx.flag("test_rerun", A.CODE, Q.TECHNICAL, K.REPRODUCIBLE, "high", head_res.error)
        return
    head = _test_run_from(head_res, "head", h, b.repo_files)
    base = None
    if base_files:
        base_script = build_script(h, apply_patch=False, runs=[("base", test_directives(repo, base_files))],
                                   test_timeout=limits.test_timeout)
        base_res = run_container(h, base_script, limits)
        ctx.results["docker_base"] = base_res
        if not base_res.error:
            base = _test_run_from(base_res, "base", h, b.base_files or {})
    ctx.results["test_run"] = head
    ctx.results["base_test_run"] = base
    ctx.results["docker_scope"] = {"agent_tests": agent_tests, "p2p_files": p2p_files, "rerun_files": rerun_files}

    # ---- re-run (agent tests, else the PASS_TO_PASS files) ------------------------------------------------
    base_status = {c.nodeid: c.outcome for c in base.cases} if base else {}
    rerun_set = set(rerun_files)
    in_scope = [c for c in head.cases if c.file in rerun_set or (not c.file and not agent_tests)]
    newly_failing = [c for c in in_scope if c.outcome in ("failed", "error")
                     and base_status.get(c.nodeid) not in ("failed", "error")]
    pre_existing = [c for c in in_scope if c.outcome in ("failed", "error") and c not in newly_failing]
    counts = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
    for c in in_scope:
        counts[c.outcome] = counts.get(c.outcome, 0) + 1
    total = len(in_scope)
    if not head.ok:
        ctx.flag("test_rerun", A.TEST_RESULTS, Q.TECHNICAL, K.REPRODUCIBLE, "high",
                 "Spectract could not run the tests in the SWE-bench image" + (" (timeout)." if head.timed_out else "."),
                 quote=head.output[-300:])
    for c in newly_failing:
        ctx.flag("test_rerun", A.CODE, Q.TECHNICAL, K.REPRODUCIBLE, "high",
                 f"Test {c.name} fails when Spectract re-runs it in the SWE-bench image"
                 + (" (it passed before the change)." if c.nodeid in base_status else "."),
                 quote=c.message, location=c.file or None)
    if total == 0:
        ctx.flag("test_rerun", A.TESTS, Q.TECHNICAL, K.REPRODUCIBLE, "high", f"No tests were collected from {scope}.")
    if head.timed_out:
        ctx.flag("test_rerun", A.TEST_RESULTS, Q.TECHNICAL, K.REPRODUCIBLE, "high",
                 f"The test run in the SWE-bench image hit the timeout ({limits.test_timeout}s); later tests did not run.")
    passed = head.ok and not head.timed_out and total > 0 and not newly_failing
    ctx.record("test_rerun", A.TEST_RESULTS, Q.TECHNICAL, K.REPRODUCIBLE, passed,
               f"Re-ran {total} tests from {scope} in the SWE-bench image: {counts['passed']} passed, "
               f"{len(newly_failing)} newly failing, {len(pre_existing)} failing before and after (ignored), "
               f"{counts['skipped']} skipped.",
               n_total=total, n_passed=counts["passed"], n_newly_failing=len(newly_failing),
               n_pre_existing_failures=len(pre_existing), n_skipped=counts["skipped"], scope=scope,
               seconds=head_res.seconds)
    ctx.skip(A.TEST_RESULTS, "agent_report", "The merge request contains no test report from the agent.")

    # ---- coverage of the changed source lines --------------------------------------------------------------
    hits = merged_coverage(head_res, h.get("repo_dir_in_image") or "/testbed")
    if changed_src and hits:
        ch_exec = ch_missing = 0
        uncovered: list[str] = []
        for path in changed_src:
            stmts = statement_lines(b.repo_files[path])
            executed = hits.get(path, set())
            targets = dict(stmts[ln] for ln in b.changed_lines(path) if ln in stmts)
            for first, accepted in sorted(targets.items()):
                if accepted & executed:
                    ch_exec += 1
                else:
                    ch_missing += 1
                    if len(uncovered) < 10:
                        uncovered.append(f"{path}:{first}: {b.repo_files[path].splitlines()[first - 1].strip()}")
        changed_cov = ch_exec / (ch_exec + ch_missing) if ch_exec + ch_missing else 1.0
        ctx.record("coverage", A.CODE, Q.TECHNICAL, K.REPRODUCIBLE, changed_cov >= 0.999,
                   f"Changed statements executed by the re-run tests: {changed_cov:.0%} ({ch_exec}/{ch_exec + ch_missing}).",
                   changed_line_coverage=round(changed_cov, 4), uncovered=uncovered)
        ctx.results["coverage"] = {"changed": changed_cov}
        for item in uncovered[:5]:
            loc, _, code = item.partition(": ")
            ctx.flag("coverage", A.TESTS, Q.TECHNICAL, K.REPRODUCIBLE, "low",
                     "Changed line is never executed by any test.", quote=code, location=loc)
    elif not changed_src:
        ctx.skip(A.CODE, "coverage", "No changed Python source files.")
    else:
        ctx.skip(A.CODE, "coverage", "Coverage data could not be collected in the SWE-bench image.")

    # ---- regression gate: PASS_TO_PASS ids only -----------------------------------------------------------
    p2p = list(h.get("pass_to_pass") or [])
    if not p2p or not p2p_files:
        ctx.skip(A.CODE, "regression", "The instance has no PASS_TO_PASS tests that could be located.")
        return
    if base is None:
        ctx.skip(A.CODE, "regression", "The PASS_TO_PASS tests could not be run at the base commit.")
        return
    head_status = {c.nodeid: c.outcome for c in head.cases}
    passing_before = [t for t in p2p if base_status.get(t) == "passed"]
    if head.timed_out:  # tests that never ran because the head run hit the timeout are not evidence of breakage
        passing_before = [t for t in passing_before if t in head_status]
    broken = [t for t in passing_before if head_status.get(t) != "passed"]
    ctx.results["regression"] = {"p2p": len(p2p), "passing_before": len(passing_before), "broken": broken}
    for t in broken[:10]:
        ctx.flag("regression", A.CODE, Q.LONG_TERM, K.REPRODUCIBLE, "high",
                 f"Existing test broken: {t} passed before this change and "
                 + ("fails now." if t in head_status else "no longer runs (missing from the test output)."),
                 location=t)
    ok = head.ok and not head.timed_out and bool(passing_before) and not broken
    ctx.record("regression", A.CODE, Q.LONG_TERM, K.REPRODUCIBLE, ok,
               f"Existing tests (PASS_TO_PASS): {len(passing_before) - len(broken)}/{len(passing_before)} still pass"
               + (f" ({len(p2p) - len(passing_before)} did not pass at base in this image and are ignored)."
                  if len(p2p) > len(passing_before) else "."),
               total=len(passing_before), broken=len(broken), not_passing_at_base=len(p2p) - len(passing_before))


def run_mutation_docker(ctx: CheckContext) -> None:
    from .mutation import generate_text_mutants, sample_mutants

    b = ctx.bundle
    h = b.harness
    repo = h.get("repo", "")
    limits = DockerLimits.from_env()
    if not limits.mutation:
        ctx.skip(A.TESTS, "mutation", "Mutation testing in the SWE-bench image was switched off for this run.")
        return
    targets = [p for p in b.changed_files() if b.is_source_file(p) and p in b.repo_files]
    head: TestRun | None = ctx.results.get("test_run")
    if not targets:
        ctx.skip(A.TESTS, "mutation", "No changed Python source lines to mutate.")
        return
    if head is None or not head.ok or not any(c.outcome == "passed" for c in head.cases):
        ctx.skip(A.TESTS, "mutation", "Mutation testing needs passing tests; the re-run in the image has none.")
        return
    mutants = []
    for path in targets:
        mutants += generate_text_mutants(path, b.repo_files[path], b.changed_lines(path))
    head_secs_text = getattr(ctx.results.get("docker_head"), "files", {}).get("head.secs", "").strip()
    head_seconds = int(head_secs_text) if head_secs_text.isdigit() else 60
    # As many mutants as fit in the time budget (each re-runs the same tests), at least 3, at most mutation_max.
    affordable = max(3, limits.mutation_budget // max(10, head_seconds + 5))
    mutants = sample_mutants(mutants, min(limits.mutation_max, affordable))
    if not mutants:
        ctx.skip(A.TESTS, "mutation", "No mutation points on the changed lines.")
        return
    scope = ctx.results.get("docker_scope") or {}
    files = list(dict.fromkeys((scope.get("agent_tests") or []) + (scope.get("p2p_files") or [])))
    directives = test_directives(repo, files)
    passing = {c.nodeid for c in head.cases if c.outcome == "passed"}
    per_test = int(min(limits.test_timeout, max(60, 3 * head_seconds + 30)))
    script = build_script(h, apply_patch=True, runs=[("mut", directives)],
                          mutants=[(i, m.path) for i, m in enumerate(mutants)], test_timeout=per_test,
                          budget=limits.mutation_budget)
    res = run_container(h, script, limits, patch=agent_patch(b),
                        mutant_sources={i: m.source for i, m in enumerate(mutants)},
                        timeout=limits.mutation_budget + per_test + 600)
    if res.error:
        ctx.skip(A.TESTS, "mutation", f"Mutation run in the SWE-bench image failed: {res.error}")
        return
    killed, survived, unknown = 0, [], 0
    for i, m in enumerate(mutants):
        if f"mut-m{i}.exit" not in res.files:
            unknown += 1  # the container stopped (overall timeout) before this mutant ran
            continue
        run = _test_run_from(res, f"mut-m{i}", h, b.repo_files)
        status = {c.nodeid: c.outcome for c in run.cases}
        if run.timed_out or any(status.get(t) != "passed" for t in passing):
            killed += 1
        else:
            survived.append(m)
    evaluated = killed + len(survived)
    if not evaluated:
        ctx.skip(A.TESTS, "mutation", "No mutant could be evaluated in the SWE-bench image (timeout).")
        return
    score = killed / evaluated
    ctx.results["mutation_score"] = score
    survivors = sorted(survived, key=lambda m: (m.path, m.line))
    ctx.record("mutation", A.TESTS, Q.TECHNICAL, K.REPRODUCIBLE, score >= 0.999,
               f"Tests detected {killed} of {evaluated} deliberately broken versions of the changed code "
               f"(mutation score {score:.0%}; run in the SWE-bench image"
               + (f", {unknown} not evaluated" if unknown else "") + ").",
               score=round(score, 4), killed=killed, total=evaluated, not_evaluated=unknown, seconds=res.seconds,
               survivors=[f"{m.path}:{m.line} {m.description}" for m in survivors[:20]])
    for m in survivors[:8]:
        ctx.flag("mutation", A.TESTS, Q.TECHNICAL, K.REPRODUCIBLE, "low",
                 f"Tests still pass when this line is broken ({m.description}).",
                 quote=b.repo_files[m.path].splitlines()[m.line - 1].strip(), location=f"{m.path}:{m.line}")
