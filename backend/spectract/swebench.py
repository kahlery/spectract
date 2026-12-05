"""Import SWE-bench Verified instances with public agent patches as Spectract bundles.

Each (instance, agent submission) pair becomes one bundle, so that Spectract's Judge/Trust decisions can be scored
against an independent benchmark: SWE-bench's harness has already decided whether the agent's patch resolves the
issue (its hidden FAIL_TO_PASS tests pass and nothing in PASS_TO_PASS breaks).

Mapping:

    requirements.md   the GitHub issue (problem_statement) as BR-1; there is no spec/plan/tasks/docs
    base/             the upstream repository at base_commit
    repo/             base/ plus the agent's model_patch
    agent.patch       the agent's model_patch as submitted (applied in the Docker image when tests are executed)
    mr.yaml, mr.md    title = instance id; the submission is anonymised (bundle id = instance id + a hash of the
                      submission name); no agent test report (unknown)
    regression/       base-commit versions of the test files that hold the PASS_TO_PASS tests (existing behaviour)
    swebench.yaml     harness metadata: Docker instance image, test command, PASS_TO_PASS ids; read only by the
                      Docker execution backend (spectract.checks.swebench_exec), never by the static checks
    ground_truth.yaml the label: code is defective iff the submission did not resolve the instance; the only file
                      that names the submission

The answer key (FAIL_TO_PASS, the gold patch, the gold test_patch, hints) never enters a bundle. It is written to a
separate directory (default: ``<out>-answer-key/``) that is only used for scoring.

Downloads come only from huggingface.co (the dataset) and github.com (SWE-bench/experiments and the upstream
repositories); everything is cached on disk so an interrupted import can simply be re-run.
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DATASET = "princeton-nlp/SWE-bench_Verified"
ROWS_URL = "https://datasets-server.huggingface.co/rows?dataset={dataset}&config=default&split=test&offset={offset}&length={length}"
DATASET_INFO_URL = "https://huggingface.co/api/datasets/{dataset}"
EXPERIMENTS_RAW = "https://raw.githubusercontent.com/SWE-bench/experiments/{rev}/evaluation/verified/{submission}/{file}"
EXPERIMENTS_COMMIT_URL = "https://api.github.com/repos/SWE-bench/experiments/commits/main"
# Predictions were moved from the GitHub repository to an S3 bucket in May 2025 (commit a3ed594, "Move predictions
# to s3 bucket"). Its parent still holds all_preds.jsonl / preds.json for every submission up to that date.
PREDICTIONS_ARCHIVE_REV = "05ad61feb9c9f334dc340baea7c4f31cf7854274"
UPSTREAM_URL = "https://github.com/{repo}.git"
ALLOWED_HOSTS = {"huggingface.co", "datasets-server.huggingface.co", "raw.githubusercontent.com", "api.github.com",
                 "github.com"}
USER_AGENT = "spectract-swebench-importer"

ANSWER_KEY_FIELDS = ("FAIL_TO_PASS", "patch", "test_patch", "hints_text")

# Where the sources and tests live, so that Spectract's source/test classification fits the upstream layout.
# An empty tests directory means the tests live inside the package (pkg/*/tests/test_*.py): test files are then
# recognised by name only; a tests directory equal to the source directory would make every file a test file.
REPO_LAYOUT: dict[str, tuple[str, str]] = {
    "astropy/astropy": ("astropy", ""),
    "django/django": ("django", "tests"),
    "matplotlib/matplotlib": ("lib", ""),
    "mwaskom/seaborn": ("seaborn", "tests"),
    "pallets/flask": ("src", "tests"),
    "psf/requests": ("requests", "tests"),
    "pydata/xarray": ("xarray", "xarray/tests"),
    "pylint-dev/pylint": ("pylint", "tests"),
    "pytest-dev/pytest": ("src", "testing"),
    "scikit-learn/scikit-learn": ("sklearn", ""),
    "sphinx-doc/sphinx": ("sphinx", "tests"),
    "sympy/sympy": ("sympy", ""),
}

# Test commands of the official harness (swebench v4.1.0, swebench/harness/constants/python.py). Used only when the
# swebench package is not installed; with it installed, MAP_REPO_VERSION_TO_SPECS is read instead.
_TEST_PYTEST = "pytest -rA"
_TEST_CMDS: dict[str, str] = {
    "django/django": "./tests/runtests.py --verbosity 2 --settings=test_sqlite --parallel 1",
    "sympy/sympy": "PYTHONWARNINGS='ignore::UserWarning,ignore::SyntaxWarning' bin/test -C --verbose",
    "sphinx-doc/sphinx": "tox --current-env -epy39 -v --",
    "mwaskom/seaborn": "pytest --no-header -rA",
}
_ASTROPY_OLD = {"0.1", "0.2", "0.3", "0.4", "1.1", "1.2", "1.3"}


def harness_test_cmd(repo: str, version: str) -> tuple[str, str]:
    """(test command, where it came from) for a repo/version, as the official SWE-bench harness runs it."""
    try:  # pragma: no cover - depends on an optional, separately installed package
        from swebench.harness.constants import MAP_REPO_VERSION_TO_SPECS  # type: ignore

        return MAP_REPO_VERSION_TO_SPECS[repo][version]["test_cmd"], "swebench package"
    except Exception:  # noqa: BLE001, S110 - package not installed or repo/version unknown: use the table
        pass
    if repo == "django/django" and version == "1.9":
        return "./tests/runtests.py --verbosity 2", "built-in table (swebench v4.1.0)"
    if repo == "astropy/astropy" and version in _ASTROPY_OLD:
        return "pytest -rA -vv -o console_output_style=classic --tb=no", "built-in table (swebench v4.1.0)"
    return _TEST_CMDS.get(repo, _TEST_PYTEST), "built-in table (swebench v4.1.0)"


def instance_image(instance_id: str, arch: str = "x86_64", namespace: str = "swebench", tag: str = "latest") -> str:
    """Name of the prebuilt per-instance image on Docker Hub (swebench TestSpec.instance_image_key with a namespace)."""
    return f"{namespace}/sweb.eval.{arch}.{instance_id.lower()}:{tag}".replace("__", "_1776_")


# ---------------------------------------------------------------------------------------------- downloads
class Downloader:
    """HTTP GET with an on-disk cache, retries, back-off on 429/403 rate limits, and an allow-list of hosts."""

    def __init__(self, cache_dir: Path, min_interval: float = 0.5, retries: int = 5, log: Callable[[str], None] = print):
        self.cache_dir = Path(cache_dir)
        self.min_interval = min_interval
        self.retries = retries
        self.log = log
        self._last = 0.0

    def _cache_path(self, url: str) -> Path:
        parsed = urllib.parse.urlparse(url)
        name = re.sub(r"[^\w.\-]+", "_", parsed.netloc + parsed.path + ("_" + parsed.query if parsed.query else ""))
        return self.cache_dir / name[-200:]

    def get(self, url: str, *, cache: bool = True, missing_ok: bool = False) -> bytes | None:
        host = urllib.parse.urlparse(url).hostname or ""
        if host not in ALLOWED_HOSTS:
            raise ValueError(f"refusing to download from {host}: only huggingface.co and github.com are allowed")
        target = self._cache_path(url)
        if cache and target.exists():
            return target.read_bytes()
        if cache and target.with_suffix(target.suffix + ".404").exists() and missing_ok:
            return None
        delay = 2.0
        for attempt in range(1, self.retries + 1):
            wait = self.min_interval - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = resp.read()
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 404 and missing_ok:
                    if cache:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.with_suffix(target.suffix + ".404").write_text(url)
                    return None
                retryable = exc.code in (429, 500, 502, 503, 504) or (
                    exc.code == 403 and exc.headers.get("X-RateLimit-Remaining") == "0")
                if not retryable or attempt == self.retries:
                    raise
                retry_after = exc.headers.get("Retry-After")
                reset = exc.headers.get("X-RateLimit-Reset")
                if retry_after and retry_after.isdigit():
                    delay = max(delay, float(retry_after))
                elif reset and reset.isdigit():
                    delay = max(delay, min(3600.0, float(reset) - time.time() + 1))
                self.log(f"  HTTP {exc.code} for {url}; retrying in {delay:.0f}s")
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                if attempt == self.retries:
                    raise
                self.log(f"  {exc} for {url}; retrying in {delay:.0f}s")
            time.sleep(delay)
            delay = min(delay * 2, 300)
        if cache:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(target.suffix + ".part")
            tmp.write_bytes(data)
            tmp.replace(target)  # atomic: a half-written file is never mistaken for a cached one
        return data

    def get_json(self, url: str, **kw) -> Any:
        data = self.get(url, **kw)
        return None if data is None else json.loads(data)


# ---------------------------------------------------------------------------------------------- dataset
def _decode_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value]
    if not value:
        return []
    return [str(v) for v in json.loads(value)]


def normalize_instance(row: dict) -> dict:
    inst = dict(row)
    for key in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        inst[key] = _decode_list(inst.get(key))
    return inst


def read_instances_file(path: Path) -> list[dict]:
    text = Path(path).read_text(encoding="utf-8")
    if text.lstrip().startswith("["):
        rows = json.loads(text)
    else:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    return [normalize_instance(r) for r in rows]


def fetch_instances(dl: Downloader, dataset: str = DATASET, page: int = 100) -> tuple[list[dict], dict]:
    """All rows of the dataset via the Hugging Face datasets-server (cached page by page)."""
    rows: list[dict] = []
    offset = 0
    total = None
    while total is None or offset < total:
        url = ROWS_URL.format(dataset=urllib.parse.quote(dataset, safe=""), offset=offset, length=page)
        data = dl.get_json(url)
        total = int(data.get("num_rows_total", 0))
        batch = [r["row"] for r in data["rows"]]
        if not batch:
            break
        rows.extend(batch)
        offset += len(batch)
    info: dict = {"dataset": dataset, "split": "test", "source": "https://huggingface.co/datasets/" + dataset}
    try:
        meta = dl.get_json(DATASET_INFO_URL.format(dataset=dataset))
        info["revision"] = meta.get("sha")
    except Exception as exc:  # noqa: BLE001 - traceability only
        info["revision_error"] = str(exc)
    return [normalize_instance(r) for r in rows], info


# ---------------------------------------------------------------------------------------------- submissions
@dataclass
class Submission:
    name: str
    resolved: set[str]
    # Instances the harness evaluated without a usable result (no generation, no logs): excluded from sampling.
    excluded: set[str] = field(default_factory=set)
    # Explicit per-instance labels (per_instance_details.json); None means "every other instance is unresolved".
    evaluated: set[str] | None = None
    predictions: dict[str, str] = field(default_factory=dict)  # instance_id -> model_patch
    source: dict = field(default_factory=dict)

    def label(self, instance_id: str) -> bool | None:
        """True = resolved, False = not resolved, None = no usable label."""
        if instance_id in self.excluded:
            return None
        if self.evaluated is not None and instance_id not in self.evaluated:
            return None
        return instance_id in self.resolved


def parse_results(data: dict) -> tuple[set[str], set[str], set[str] | None]:
    """(resolved, excluded, evaluated) from results/results.json or per_instance_details.json."""
    if "resolved" in data and isinstance(data["resolved"], list):
        excluded = set()
        for key in ("no_generation", "no_logs", "error"):
            excluded |= set(data.get(key) or [])
        return set(data["resolved"]), excluded, None
    resolved, evaluated = set(), set()
    for iid, details in data.items():
        if isinstance(details, dict) and "resolved" in details:
            evaluated.add(iid)
            if details["resolved"]:
                resolved.add(iid)
    return resolved, set(), evaluated


def parse_predictions(text: str) -> dict[str, str]:
    try:
        data = json.loads(text)  # preds.json: {instance_id: {...}} or a list
    except json.JSONDecodeError:
        data = None
    items: Iterable[dict]
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.values() if all(isinstance(v, dict) for v in data.values()) else [data]
    else:  # all_preds.jsonl
        items = [json.loads(line) for line in text.splitlines() if line.strip()]
    out = {}
    for item in items:
        patch = item.get("model_patch")
        if item.get("instance_id") and patch:
            out[item["instance_id"]] = patch
    return out


def fetch_submission(dl: Downloader, name: str, predictions_file: str | None = None,
                     results_file: str | None = None) -> Submission:
    source: dict = {"submission": name, "repository": "https://github.com/SWE-bench/experiments"}
    rev = "main"
    if not (predictions_file and results_file):
        try:  # pin the experiments revision so the label can be traced to one commit
            rev = dl.get_json(EXPERIMENTS_COMMIT_URL).get("sha") or "main"
        except Exception as exc:  # noqa: BLE001 - traceability only (GitHub API: 60 requests/h without a token)
            source["experiments_commit_error"] = str(exc)
        source["experiments_commit"] = rev

    if results_file:
        data = json.loads(Path(results_file).read_text())
        source["results_url"] = str(Path(results_file).resolve())
    else:
        data = None
        for file in ("results/results.json", "per_instance_details.json"):
            url = EXPERIMENTS_RAW.format(rev=rev, submission=name, file=file)
            data = dl.get_json(url, missing_ok=True)
            if data is not None:
                source["results_url"] = url
                break
        if data is None:
            raise RuntimeError(f"no results.json or per_instance_details.json for submission {name}")
    resolved, excluded, evaluated = parse_results(data)

    if predictions_file:
        text = Path(predictions_file).read_text(encoding="utf-8")
        source["predictions_url"] = str(Path(predictions_file).resolve())
    else:
        text = None
        for prev in (rev, PREDICTIONS_ARCHIVE_REV):
            for file in ("all_preds.jsonl", "preds.json"):
                url = EXPERIMENTS_RAW.format(rev=prev, submission=name, file=file)
                raw = dl.get(url, missing_ok=True)
                if raw is not None:
                    text = raw.decode("utf-8")
                    source["predictions_url"] = url
                    break
            if text is not None:
                break
        if text is None:
            raise RuntimeError(
                f"no predictions for {name} on GitHub. Newer submissions keep them in "
                f"s3://swe-bench-submissions/verified/{name}/; download all_preds.jsonl yourself and pass --predictions")
    return Submission(name=name, resolved=resolved, excluded=excluded, evaluated=evaluated,
                      predictions=parse_predictions(text), source=source)


# ---------------------------------------------------------------------------------------------- sampling
def select_instances(instances: list[dict], submissions: list[Submission], spec: str | int,
                     balanced: bool = True, seed: int = 0) -> list[dict]:
    """Pick instances by id list or count. Only instances with a non-empty patch and a label in every submission.

    With `balanced`, the (instance, submission) pairs are split as evenly as possible between resolved and
    unresolved: an instance is taken only if it keeps both classes within the target.
    """
    by_id = {i["instance_id"]: i for i in instances}

    def usable(iid: str) -> bool:
        return all(s.predictions.get(iid) and s.label(iid) is not None for s in submissions)

    if isinstance(spec, str) and not spec.strip().isdigit():
        ids = [x.strip() for x in spec.split(",") if x.strip()]
        unknown = [x for x in ids if x not in by_id]
        if unknown:
            raise ValueError(f"unknown instance ids: {', '.join(unknown)}")
        return [by_id[x] for x in ids]
    n = int(spec)
    candidates = sorted(i for i in by_id if usable(i))
    random.Random(seed).shuffle(candidates)
    if not balanced:
        return [by_id[i] for i in candidates[:n]]
    s = len(submissions)
    target = n * s / 2
    slack = s / 2
    chosen: list[str] = []
    res = unres = 0
    for iid in candidates:
        if len(chosen) >= n:
            break
        r = sum(bool(sub.label(iid)) for sub in submissions)
        if res + r <= target + slack and unres + (s - r) <= target + slack:
            chosen.append(iid)
            res += r
            unres += s - r
    return [by_id[i] for i in chosen]


# ---------------------------------------------------------------------------------------------- repositories
def _git(*args: str, cwd: Path | None = None, timeout: int = 1800, env: dict | None = None) -> str:
    proc = subprocess.run(["git", *args], check=False, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})})
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])} failed: {proc.stderr.strip()[-500:]}")
    return proc.stdout


class RepoCache:
    """One bare repository per upstream project; each base_commit is fetched once with --depth 1."""

    def __init__(self, root: Path, url_template: str = UPSTREAM_URL, log: Callable[[str], None] = print):
        self.root = Path(root)
        self.url_template = url_template
        self.log = log

    def path(self, repo: str) -> Path:
        return self.root / (repo.replace("/", "__") + ".git")

    def _has(self, git_dir: Path, commit: str) -> bool:
        try:
            _git("--git-dir", str(git_dir), "cat-file", "-e", f"{commit}^{{commit}}")
            return True
        except RuntimeError:
            return False

    def ensure(self, repo: str, commit: str, retries: int = 3) -> Path:
        git_dir = self.path(repo)
        if not (git_dir / "HEAD").exists():
            git_dir.mkdir(parents=True, exist_ok=True)
            _git("init", "--bare", "-q", str(git_dir))
        if self._has(git_dir, commit):
            return git_dir
        url = self.url_template.format(repo=repo)
        for attempt in range(1, retries + 1):
            try:
                self.log(f"  fetching {repo}@{commit[:10]}")
                _git("--git-dir", str(git_dir), "fetch", "-q", "--depth", "1", "--no-tags", url, commit)
                break
            except (RuntimeError, subprocess.TimeoutExpired):
                if attempt == retries:
                    raise
                time.sleep(5 * attempt)
        return git_dir

    def export(self, repo: str, commit: str, target: Path) -> None:
        git_dir = self.ensure(repo, commit)
        target.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(suffix=".tar") as tmp:
            _git("--git-dir", str(git_dir), "archive", "--format=tar", "-o", tmp.name, commit)
            with tarfile.open(tmp.name) as tar:
                tar.extractall(target, filter="data")


def apply_patch(directory: Path, patch: str) -> str:
    """Apply an agent patch the way the SWE-bench harness does: git apply, then GNU patch with fuzz."""
    directory = Path(directory).resolve()
    with tempfile.NamedTemporaryFile("w", suffix=".diff", delete=False, encoding="utf-8") as fh:
        fh.write(patch if patch.endswith("\n") else patch + "\n")
        patch_file = fh.name
    # Never let git discover an enclosing repository (the bundle may live inside one).
    env = {"GIT_CEILING_DIRECTORIES": str(directory.parent)}
    try:
        attempts = [
            (["git", "apply", "--whitespace=nowarn", patch_file], "git apply"),
            (["git", "apply", "--whitespace=nowarn", "--recount", patch_file], "git apply --recount"),
            (["patch", "--batch", "--fuzz=5", "-p1", "-i", patch_file], "patch --fuzz=5"),
        ]
        errors = []
        for cmd, label in attempts:
            proc = subprocess.run(cmd, check=False, cwd=directory, capture_output=True, text=True, timeout=300,
                                  env={**os.environ, **env})
            if proc.returncode == 0:
                return label
            errors.append(f"{label}: {(proc.stderr or proc.stdout).strip()[-300:]}")
            if label.startswith("patch"):
                break
        raise RuntimeError("agent patch does not apply: " + " | ".join(errors))
    finally:
        os.unlink(patch_file)


# ---------------------------------------------------------------------------------------------- mapping
DIFF_FILE = re.compile(r"^diff --git a/(\S+) b/(\S+)", re.MULTILINE)


def patch_files(patch: str) -> list[str]:
    out: list[str] = []
    for a, b in DIFF_FILE.findall(patch or ""):
        for p in (a, b):
            if p != "/dev/null" and p not in out:
                out.append(p)
    return out


def is_test_path(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1]
    return (name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"
            or any(p in ("tests", "test", "testing") for p in parts[:-1]))


def patch_touches_tests(patch: str) -> bool:
    return any(is_test_path(p) for p in patch_files(patch))


_DJANGO_ID = re.compile(r"^\S+ \(([\w.]+)\)")


def test_file_for(test_id: str, repo: str, base_files: dict[str, str] | None = None) -> list[str]:
    """Test file(s) that contain a PASS_TO_PASS id. pytest: 'path::name'; Django: 'name (module.Class)';
    SymPy: a bare function name, located by searching the test files of the base commit."""
    if "::" in test_id:
        return [test_id.split("::", 1)[0]]
    if repo == "django/django":
        m = _DJANGO_ID.match(test_id)
        if not m:
            return []
        parts = m.group(1).split(".")
        for cut in range(len(parts), 0, -1):  # the longest module prefix that exists
            path = "tests/" + "/".join(parts[:cut]) + ".py"
            if base_files is None or path in base_files:
                return [path]
        return []
    name = test_id.split("[")[0].strip()
    if base_files and re.fullmatch(r"\w+", name):
        pat = re.compile(rf"^\s*def {re.escape(name)}\(", re.MULTILINE)
        return sorted(p for p, t in base_files.items() if is_test_path(p) and p.endswith(".py") and pat.search(t))
    return []


def _requirements_md(instance: dict) -> str:
    statement = instance.get("problem_statement", "").strip()
    one_line = re.sub(r"\s+", " ", statement)
    quoted = "\n".join("> " + line if line.strip() else ">" for line in statement.splitlines())
    return (
        f"# {instance['instance_id']}\n\n"
        f"Imported from SWE-bench Verified ({instance['repo']}, version {instance.get('version', '?')}). "
        "The only requirement is the GitHub issue the agent was asked to resolve; there is no specification, "
        "plan, task list or documentation change in the spec-driven sense.\n\n"
        "## Business requirements\n\n"
        f"- BR-1: {one_line}\n\n"
        "## Original issue\n\n"
        f"{quoted}\n"
    )


def _mr_md(instance: dict, submission: Submission, applied_with: str) -> str:
    files = patch_files(submission.predictions[instance["instance_id"]])
    return (
        f"# {instance['instance_id']}: agent patch\n\n"
        f"Agent patch for {instance['repo']} imported from SWE-bench/experiments (submission anonymised). "
        "The agent provided no description and no test report.\n\n"
        "Changed files:\n\n" + "".join(f"- `{f}`\n" for f in files) + f"\n(applied with {applied_with})\n"
    )


def submission_code(submission: str) -> str:
    """Anonymous, stable code for a submission (the name itself is only in ground_truth.yaml)."""
    import hashlib

    return "s" + hashlib.sha256(submission.encode()).hexdigest()[:8]


def bundle_id(instance_id: str, submission: str) -> str:
    return f"{instance_id}__{submission_code(submission)}"


NOT_APPLICABLE_ALWAYS = ["specification", "plan", "tasks", "documentation", "test_results"]


def ground_truth(instance: dict, submission: Submission) -> dict:
    """The label of one (instance, submission) pair.

    code:  defective iff the submission did not resolve the instance (SWE-bench harness verdict).
    tests: only labelled when the agent patch adds or changes test files; then defective iff unresolved, because
           tests that pass alongside a patch that does not fix the issue failed to catch it. When the patch has
           no tests the artifact is absent and not applicable.
    Everything else (spec, plan, tasks, documentation, test results) has no label in SWE-bench: not applicable.
    """
    iid = instance["instance_id"]
    resolved = submission.label(iid)
    if resolved is None:
        raise ValueError(f"{iid} has no usable label in {submission.name}")
    patch = submission.predictions[iid]
    touches_tests = patch_touches_tests(patch)
    defective = [] if resolved else ["code"] + (["tests"] if touches_tests else [])
    not_applicable = list(NOT_APPLICABLE_ALWAYS) + ([] if touches_tests else ["tests"])
    return {
        "task": iid,
        "variant": submission.name,
        "defect_type": "none" if resolved else "swebench_unresolved",
        "defective": defective,
        "not_applicable": not_applicable,
        "description": (f"SWE-bench Verified: {submission.name} "
                        f"{'resolved' if resolved else 'did not resolve'} {iid}."),
        "label_source": {
            "benchmark": DATASET,
            "instance_id": iid,
            "resolved": resolved,
            **submission.source,
        },
    }


@dataclass
class BuildResult:
    bundle: str
    status: str  # built | exists | skipped | error
    detail: str = ""


def build_bundle(instance: dict, submission: Submission, repos: RepoCache, out_dir: Path, answers_dir: Path,
                 tree: str = "full", force: bool = False) -> BuildResult:
    iid = instance["instance_id"]
    bid = bundle_id(iid, submission.name)
    target = Path(out_dir) / bid
    if target.exists() and (target / "ground_truth.yaml").exists() and not force:
        return BuildResult(bid, "exists")
    patch = submission.predictions.get(iid)
    if not patch:
        return BuildResult(bid, "skipped", "submission has no patch for this instance")
    truth = ground_truth(instance, submission)
    repo = instance["repo"]
    # Built next to the output directory and moved in when complete, so a half-built bundle is never picked up.
    staging = Path(out_dir).parent / ".spectract-swebench-staging"
    staging.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f"{bid}-", dir=staging))
    try:
        base = tmp / "base"
        repos.export(repo, instance["base_commit"], base)
        head = tmp / "repo"
        shutil.copytree(base, head, symlinks=True)
        applied_with = apply_patch(head, patch)

        from .bundle import _read_tree

        base_texts = _read_tree(base)
        regression_files: list[str] = []
        unmapped: list[str] = []
        for test_id in instance.get("PASS_TO_PASS", []):
            files = test_file_for(test_id, repo, base_texts)
            if not files:
                unmapped.append(test_id)
            for f in files:
                if f in base_texts and f not in regression_files:
                    regression_files.append(f)
        for rel in regression_files:
            dest = tmp / "regression" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(base_texts[rel], encoding="utf-8")

        if tree == "touched":  # keep only the files the agent changed (no test execution possible)
            keep = set(patch_files(patch))
            for root in (base, head):
                for p in sorted(root.rglob("*"), reverse=True):
                    rel = p.relative_to(root).as_posix()
                    if p.is_file() or p.is_symlink():
                        if rel not in keep:
                            p.unlink()
                    elif p.is_dir() and not any(p.iterdir()):
                        p.rmdir()

        src_dir, tests_dir = REPO_LAYOUT.get(repo, (repo.split("/")[1], "tests"))
        meta = {
            "id": bid,
            "title": f"{iid}: agent patch",
            "task": iid,
            "agent": submission_code(submission.name),  # anonymised; the name is only in ground_truth.yaml
            "src_dir": src_dir,
            "tests_dir": tests_dir,
            "source": {"benchmark": DATASET, "instance_id": iid, "repo": repo, "base_commit": instance["base_commit"]},
        }
        (tmp / "mr.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))
        (tmp / "requirements.md").write_text(_requirements_md(instance), encoding="utf-8")
        (tmp / "mr.md").write_text(_mr_md(instance, submission, applied_with), encoding="utf-8")
        (tmp / "agent.patch").write_text(patch if patch.endswith("\n") else patch + "\n", encoding="utf-8")
        test_cmd, test_cmd_source = harness_test_cmd(repo, str(instance.get("version", "")))
        harness = {
            "instance_id": iid,
            "repo": repo,
            "version": instance.get("version"),
            "base_commit": instance["base_commit"],
            "environment_setup_commit": instance.get("environment_setup_commit"),
            "docker_image": instance_image(iid),
            "docker_image_arm64": instance_image(iid, arch="arm64"),
            "repo_dir_in_image": "/testbed",
            "conda_env": "testbed",
            "test_cmd": test_cmd,
            "test_cmd_source": test_cmd_source,
            "pass_to_pass": instance.get("PASS_TO_PASS", []),
            "pass_to_pass_files": regression_files,
            "pass_to_pass_unmapped": unmapped,
            "tree": tree,
            "agent_patch_touches_tests": patch_touches_tests(patch),
        }
        (tmp / "swebench.yaml").write_text(yaml.safe_dump(harness, sort_keys=False, width=200))
        (tmp / "ground_truth.yaml").write_text(yaml.safe_dump(truth, sort_keys=False, width=200))

        answers_dir.mkdir(parents=True, exist_ok=True)
        answer = {"bundle": bid, "instance_id": iid, "submission": submission.name,
                  "resolved": truth["label_source"]["resolved"], "PASS_TO_PASS": instance.get("PASS_TO_PASS", []),
                  **{k: instance.get(k) for k in ANSWER_KEY_FIELDS}}
        (answers_dir / f"{bid}.json").write_text(json.dumps(answer, indent=2))

        if target.exists():
            shutil.rmtree(target)
        tmp.rename(target)  # the bundle appears only when complete
        return BuildResult(bid, "built", f"{len(regression_files)} regression file(s), {applied_with}")
    except Exception as exc:  # noqa: BLE001 - one broken pair must not stop the import
        return BuildResult(bid, "error", str(exc)[:500])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------------------------- entry point
def import_swebench(instances: str, submissions: list[str], out: str, repos_cache: str | None = None,
                    cache_dir: str | None = None, answers: str | None = None, balanced: bool = True, seed: int = 0,
                    dataset_file: str | None = None, predictions: list[str] | None = None,
                    results: list[str] | None = None, tree: str = "full", force: bool = False,
                    repo_url_template: str = UPSTREAM_URL, log: Callable[[str], None] = print) -> list[BuildResult]:
    out_dir = Path(out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_root = Path(cache_dir).resolve() if cache_dir else out_dir.parent / ".spectract-swebench-cache"
    answers_dir = Path(answers).resolve() if answers else out_dir.parent / (out_dir.name + "-answer-key")
    if answers_dir == out_dir or out_dir in answers_dir.parents:
        raise ValueError("the answer key must not be stored inside the bundle directory")
    dl = Downloader(cache_root / "downloads", log=log)
    repos = RepoCache(Path(repos_cache).resolve() if repos_cache else cache_root / "repos", repo_url_template, log=log)

    if dataset_file:
        rows, info = read_instances_file(Path(dataset_file)), {"dataset": str(dataset_file)}
    else:
        log(f"loading {DATASET} from Hugging Face")
        rows, info = fetch_instances(dl)
    log(f"{len(rows)} instances")
    subs = []
    for i, name in enumerate(submissions):
        log(f"loading submission {name}")
        sub = fetch_submission(dl, name, predictions[i] if predictions and i < len(predictions) else None,
                               results[i] if results and i < len(results) else None)
        sub.source["dataset_revision"] = info.get("revision")
        log(f"  {len(sub.predictions)} predictions, {len(sub.resolved)} resolved")
        subs.append(sub)
    chosen = select_instances(rows, subs, instances, balanced=balanced, seed=seed)
    log(f"{len(chosen)} instance(s) x {len(subs)} submission(s)")
    results_out: list[BuildResult] = []
    manifest = out_dir / "swebench_import.jsonl"
    for inst in chosen:
        for sub in subs:
            res = build_bundle(inst, sub, repos, out_dir, answers_dir, tree=tree, force=force)
            log(f"  {res.status:8} {res.bundle} {res.detail}")
            results_out.append(res)
            with manifest.open("a") as fh:  # no labels here: they live in ground_truth.yaml and the answer key
                fh.write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "bundle": res.bundle,
                                     "status": res.status, "detail": res.detail}) + "\n")
    return results_out
