"""SWE-bench Verified importer: mapping of an instance + agent prediction to a bundle. No network: a local git
repository stands in for the upstream project."""

import json
import subprocess

import pytest
import yaml

from spectract import swebench as sb
from spectract.bundle import load_bundle
from spectract.evaluation import _score

BASE_SRC = "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n"
BASE_TEST = "from calc.core import add, mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"
AGENT_PATCH = """diff --git a/calc/core.py b/calc/core.py
--- a/calc/core.py
+++ b/calc/core.py
@@ -1,5 +1,5 @@
 def add(a, b):
-    return a - b
+    return a + b


 def mul(a, b):
diff --git a/tests/test_core.py b/tests/test_core.py
--- a/tests/test_core.py
+++ b/tests/test_core.py
@@ -4,2 +4,6 @@ from calc.core import add, mul
 def test_mul():
     assert mul(2, 3) == 6
+
+
+def test_add_agent():
+    assert add(1, 2) == 3
"""
GOLD_PATCH = "diff --git a/calc/core.py b/calc/core.py\n# GOLD-PATCH-MARKER\n"
TEST_PATCH = "diff --git a/tests/test_core.py b/tests/test_core.py\n+def test_add_hidden_SECRET():\n"
ISSUE = "add() subtracts instead of adding\n\nCalling add(1, 2) returns -1.\n- FR-9: not a requirement\n"


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture()
def upstream(tmp_path):
    repo = tmp_path / "upstream" / "acme" / "calc"
    (repo / "calc").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "calc" / "__init__.py").write_text("")
    (repo / "calc" / "core.py").write_text(BASE_SRC)
    (repo / "tests" / "test_core.py").write_text(BASE_TEST)
    (repo / "README.md").write_text("calc\n")
    _git(repo, "init", "-q")
    _git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base")
    commit = _git(repo, "rev-parse", "HEAD")
    # a later commit (the "future fix") must never end up in a bundle
    (repo / "calc" / "core.py").write_text(BASE_SRC.replace("a - b", "a + b  # FUTURE"))
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-am", "fix")
    return repo, commit


def _instance(commit):
    return sb.normalize_instance({
        "instance_id": "acme__calc-1", "repo": "acme/calc", "base_commit": commit, "version": "1.0",
        "problem_statement": ISSUE, "patch": GOLD_PATCH, "test_patch": TEST_PATCH, "hints_text": "HINT-MARKER",
        "FAIL_TO_PASS": json.dumps(["tests/test_core.py::test_add_hidden_SECRET"]),
        "PASS_TO_PASS": json.dumps(["tests/test_core.py::test_mul"]),
        "environment_setup_commit": commit,
    })


def _submission(resolved: bool, patch: str = AGENT_PATCH):
    return sb.Submission(name="20250101_fake-agent", resolved={"acme__calc-1"} if resolved else set(),
                         predictions={"acme__calc-1": patch},
                         source={"submission": "20250101_fake-agent", "results_url": "file://results.json"})


def _build(tmp_path, upstream, resolved, patch=AGENT_PATCH, tree="full"):
    repo, commit = upstream
    out = tmp_path / "bundles"
    out.mkdir(exist_ok=True)
    answers = tmp_path / "answers"
    cache = sb.RepoCache(tmp_path / "repos", url_template=str(repo.parent.parent) + "/{repo}", log=lambda _m: None)
    res = sb.build_bundle(_instance(commit), _submission(resolved, patch), cache, out, answers, tree=tree)
    return res, out / res.bundle, answers


def test_bundle_layout_and_answer_key_kept_out(tmp_path, upstream):
    res, bundle, answers = _build(tmp_path, upstream, resolved=False)
    assert res.status == "built", res.detail
    assert (bundle / "base" / "calc" / "core.py").read_text() == BASE_SRC
    assert "return a + b" in (bundle / "repo" / "calc" / "core.py").read_text()
    assert "test_add_agent" in (bundle / "repo" / "tests" / "test_core.py").read_text()
    # regression = base version of the file holding the PASS_TO_PASS tests
    assert (bundle / "regression" / "tests" / "test_core.py").read_text() == BASE_TEST
    assert not (bundle / "spec.md").exists() and not (bundle / "plan.md").exists()
    assert not (bundle / "base" / ".git").exists()

    everything = "\n".join(p.read_text(errors="ignore") for p in bundle.rglob("*") if p.is_file())
    for secret in ("SECRET", "GOLD-PATCH-MARKER", "HINT-MARKER", "FUTURE"):
        assert secret not in everything, secret
    answer = json.loads((answers / f"{res.bundle}.json").read_text())
    assert answer["FAIL_TO_PASS"] == ["tests/test_core.py::test_add_hidden_SECRET"]
    assert answer["test_patch"] == TEST_PATCH and answer["patch"] == GOLD_PATCH

    harness = yaml.safe_load((bundle / "swebench.yaml").read_text())
    assert harness["docker_image"] == "swebench/sweb.eval.x86_64.acme_1776_calc-1:latest"
    assert harness["pass_to_pass_files"] == ["tests/test_core.py"]
    assert harness["test_cmd"] == "pytest -rA"


def test_ground_truth_unresolved_with_agent_tests(tmp_path, upstream):
    _res, bundle, _ = _build(tmp_path, upstream, resolved=False)
    truth = yaml.safe_load((bundle / "ground_truth.yaml").read_text())
    assert truth["defective"] == ["code", "tests"]
    assert set(truth["not_applicable"]) == {"specification", "plan", "tasks", "documentation", "test_results"}
    assert truth["label_source"]["submission"] == "20250101_fake-agent"
    assert truth["label_source"]["results_url"]


def test_submission_name_only_in_ground_truth(tmp_path, upstream):
    res, bundle, _ = _build(tmp_path, upstream, resolved=True)
    assert "fake-agent" not in res.bundle and res.bundle == sb.bundle_id("acme__calc-1", "20250101_fake-agent")
    for p in bundle.rglob("*"):
        if p.is_file() and p.name != "ground_truth.yaml":
            assert "fake-agent" not in p.read_text(errors="ignore"), p
    meta = yaml.safe_load((bundle / "mr.yaml").read_text())
    assert meta["title"] == "acme__calc-1: agent patch"
    assert (bundle / "agent.patch").read_text() == AGENT_PATCH
    assert "fake-agent" in (bundle / "ground_truth.yaml").read_text()


def test_ground_truth_resolved_without_agent_tests(tmp_path, upstream):
    code_only = AGENT_PATCH.split("diff --git a/tests")[0]
    _res, bundle, _ = _build(tmp_path, upstream, resolved=True, patch=code_only)
    truth = yaml.safe_load((bundle / "ground_truth.yaml").read_text())
    assert truth["defective"] == [] and truth["defect_type"] == "none"
    assert "tests" in truth["not_applicable"]


def test_bundle_loads_with_issue_as_single_requirement(tmp_path, upstream):
    _res, bundle, _ = _build(tmp_path, upstream, resolved=True)
    b = load_bundle(bundle)
    assert [r.id for r in b.requirements] == ["BR-1"]  # "FR-9" inside the quoted issue is not parsed
    assert "add() subtracts instead of adding" in b.requirements[0].text
    assert b.changed_files() == ["calc/core.py", "tests/test_core.py"]
    assert b.src_dir == "calc" or b.meta["src_dir"]  # layout from REPO_LAYOUT or the repo name
    assert "agent_report" not in b.meta
    assert set(b.regression_files) == {"tests/test_core.py"}


def test_touched_tree_keeps_only_patched_files(tmp_path, upstream):
    _res, bundle, _ = _build(tmp_path, upstream, resolved=True, tree="touched")
    files = sorted(p.relative_to(bundle / "repo").as_posix() for p in (bundle / "repo").rglob("*") if p.is_file())
    assert files == ["calc/core.py", "tests/test_core.py"]


def test_rebuild_is_skipped_and_bad_patch_is_an_error(tmp_path, upstream):
    _build(tmp_path, upstream, resolved=True)
    res, _bundle, _ = _build(tmp_path, upstream, resolved=True)
    assert res.status == "exists"
    bad = "diff --git a/calc/core.py b/calc/core.py\n--- a/calc/core.py\n+++ b/calc/core.py\n@@ -1,1 +1,1 @@\n-nope\n+x\n"
    out = tmp_path / "other"
    out.mkdir()
    repo, commit = upstream
    cache = sb.RepoCache(tmp_path / "repos", url_template=str(repo.parent.parent) + "/{repo}", log=lambda _m: None)
    res = sb.build_bundle(_instance(commit), _submission(False, bad), cache, out, tmp_path / "a2")
    assert res.status == "error" and "does not apply" in res.detail
    assert not any(out.iterdir())


def test_parse_results_both_formats():
    resolved, excluded, evaluated = sb.parse_results({"resolved": ["a"], "no_generation": ["b"], "no_logs": []})
    assert resolved == {"a"} and excluded == {"b"} and evaluated is None
    resolved, excluded, evaluated = sb.parse_results({"a": {"resolved": True}, "c": {"resolved": False}})
    assert resolved == {"a"} and evaluated == {"a", "c"}
    sub = sb.Submission("s", resolved={"a"}, excluded={"b"}, evaluated=None)
    assert sub.label("a") is True and sub.label("x") is False and sub.label("b") is None


def test_parse_predictions_formats():
    line = {"instance_id": "a", "model_patch": "diff", "model_name_or_path": "m"}
    assert sb.parse_predictions(json.dumps(line) + "\n" + json.dumps({"instance_id": "b", "model_patch": ""})) == {"a": "diff"}
    assert sb.parse_predictions(json.dumps({"a": line})) == {"a": "diff"}


def test_balanced_sampling():
    instances = [{"instance_id": f"r__p-{i}"} for i in range(40)]
    preds = {i["instance_id"]: "diff" for i in instances}
    s1 = sb.Submission("s1", resolved={f"r__p-{i}" for i in range(30)}, predictions=preds)
    s2 = sb.Submission("s2", resolved={f"r__p-{i}" for i in range(0, 40, 2)}, predictions=preds)
    chosen = sb.select_instances(instances, [s1, s2], "10", balanced=True)
    assert len(chosen) == 10
    labels = [s.label(i["instance_id"]) for i in chosen for s in (s1, s2)]
    assert abs(labels.count(True) - labels.count(False)) <= 2
    assert sb.select_instances(instances, [s1], "r__p-3,r__p-5") == [instances[3], instances[5]]


def test_test_file_mapping():
    assert sb.test_file_for("tests/test_x.py::TestA::test_b[1-2]", "psf/requests") == ["tests/test_x.py"]
    files = {"tests/admin_views/tests.py": "", "sympy/core/tests/test_basic.py": "def test_subs():\n    pass\n"}
    assert sb.test_file_for("test_lookup (admin_views.tests.AdminViewTests)", "django/django", files) == [
        "tests/admin_views/tests.py"]
    assert sb.test_file_for("test_subs", "sympy/sympy", files) == ["sympy/core/tests/test_basic.py"]
    assert sb.test_file_for("A docstring line.", "django/django", files) == []


def test_harness_metadata():
    assert sb.instance_image("django__django-11099") == "swebench/sweb.eval.x86_64.django_1776_django-11099:latest"
    assert sb.harness_test_cmd("django/django", "3.0")[0].startswith("./tests/runtests.py")
    assert sb.harness_test_cmd("sympy/sympy", "1.1")[0].endswith("bin/test -C --verbose")


def test_downloader_refuses_other_hosts(tmp_path):
    with pytest.raises(ValueError):
        sb.Downloader(tmp_path).get("https://example.com/x")


def test_answer_key_dir_must_be_outside_bundles(tmp_path):
    with pytest.raises(ValueError):
        sb.import_swebench("1", ["s"], str(tmp_path / "out"), answers=str(tmp_path / "out" / "answers"),
                           dataset_file=str(tmp_path / "none.jsonl"), log=lambda _m: None)


def test_score_skips_not_applicable_artifacts():
    verdicts = {a: "JUDGE" for a in ("specification", "plan", "tasks", "code", "tests", "test_results", "documentation")}
    verdicts["code"] = "TRUST"
    row = {"methods": {"m": verdicts}, "defective": [], "not_applicable": ["specification", "plan", "tasks",
           "documentation", "test_results", "tests"], "defect_type": "none", "findings_per_artifact": {}}
    s = _score([row], "m")
    assert s["false_alarms"] == 0 and s["clean_artifacts"] == 1 and s["correct_merge_requests_flagged"] == 0


def test_cli_offline_end_to_end(tmp_path, upstream, monkeypatch):
    from spectract.cli import main

    repo, commit = upstream
    dataset = tmp_path / "verified.jsonl"
    dataset.write_text(json.dumps(_instance(commit)) + "\n")
    preds = tmp_path / "preds.jsonl"
    preds.write_text(json.dumps({"instance_id": "acme__calc-1", "model_patch": AGENT_PATCH}) + "\n")
    results = tmp_path / "results.json"
    results.write_text(json.dumps({"resolved": [], "no_generation": [], "no_logs": []}))
    monkeypatch.setattr(sb.Downloader, "get", lambda self, url, **kw: pytest.fail(f"network access: {url}"))
    out = tmp_path / "out"
    rc = main(["import-swebench", "--instances", "acme__calc-1", "--submissions", "20250101_fake-agent",
               "--out", str(out), "--dataset-file", str(dataset), "--predictions", str(preds),
               "--results", str(results), "--repos-cache", str(tmp_path / "repos"), "--cache-dir",
               str(tmp_path / "cache"), "--repo-url", str(repo.parent.parent) + "/{repo}"])
    assert rc == 0
    bid = sb.bundle_id("acme__calc-1", "20250101_fake-agent")
    bundle = out / bid
    assert yaml.safe_load((bundle / "ground_truth.yaml").read_text())["defective"] == ["code", "tests"]
    assert (tmp_path / "out-answer-key" / f"{bid}.json").exists()


def test_same_test_name_in_several_classes_is_not_a_weakened_test():
    """Real test modules (Django, xarray) reuse test names across classes; unchanged tests must not be flagged."""
    from spectract.checks.antipatterns import _qualified_tests
    from spectract.checks.pyutil import parse

    src = ("class A:\n    def test_x(self):\n        assert 1\n        assert 2\n\n"
           "class B:\n    def test_x(self):\n        assert 1\n")
    assert set(_qualified_tests(parse(src))) == {"A.test_x", "B.test_x"}
