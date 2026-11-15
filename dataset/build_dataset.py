"""Build the planted-defect test set.

For every task in dataset/tasks/ this writes one bundle with the correct version and one bundle per planted
defect into dataset/generated/<task>__<variant>/. The answer key lives in ground_truth.yaml next to each bundle;
Spectract never reads it.

The agent's test report in mr.yaml is produced by actually running the agent's tests (an honest agent),
unless a variant overrides it to simulate an agent that misreports its results.

Usage: python dataset/build_dataset.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
BASE = HERE / "shopcore-base"
REGRESSION = HERE / "regression"
TASKS = HERE / "tasks"
OUT = HERE / "generated"
TEXT_FILES = ("requirements.md", "spec.md", "plan.md", "tasks.md", "mr.md")


def _copytree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))


def _agent_test_report(repo: Path) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        _copytree(repo, work)
        junit = Path(tmp) / "junit.xml"
        env = dict(os.environ, PYTHONPATH=str(work / "src"), PYTHONDONTWRITEBYTECODE="1")
        subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={junit}", "tests"],
                       cwd=work, env=env, capture_output=True, text=True, timeout=120)
        root = ET.parse(junit).getroot()
        passed = failed = skipped = 0
        for tc in root.iter("testcase"):
            tags = {c.tag for c in tc}
            if tags & {"failure", "error"}:
                failed += 1
            elif "skipped" in tags:
                skipped += 1
            else:
                passed += 1
    return {"tests_passed": passed, "tests_failed": failed, "tests_skipped": skipped}


def _apply(bundle: Path, edits: list[dict]) -> None:
    for edit in edits:
        path = bundle / edit["file"]
        text = path.read_text()
        find = edit["find"]
        if find not in text:
            raise SystemExit(f"edit target not found in {path}:\n{find}")
        path.write_text(text.replace(find, edit.get("replace", ""), 1))


def build_task(task_dir: Path) -> list[str]:
    task = task_dir.name
    variants = yaml.safe_load((task_dir / "variants.yaml").read_text())["variants"]
    built = []
    for variant in [{"id": "correct", "defect_type": "none", "defective": [], "edits": [],
                     "description": "Correct version."}] + variants:
        name = f"{task}__{variant['id']}"
        bundle = OUT / name
        shutil.rmtree(bundle, ignore_errors=True)
        bundle.mkdir(parents=True)
        for f in TEXT_FILES:
            if (task_dir / f).exists():
                shutil.copy(task_dir / f, bundle / f)
        _copytree(BASE, bundle / "base")
        _copytree(BASE, bundle / "repo")
        _copytree(task_dir / "repo", bundle / "repo")
        _copytree(REGRESSION, bundle / "regression")
        _apply(bundle, variant.get("edits", []))
        meta = yaml.safe_load((task_dir / "mr.yaml").read_text())
        meta["id"] = name
        meta["agent_report"] = variant.get("agent_report") or _agent_test_report(bundle / "repo")
        (bundle / "mr.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))
        (bundle / "ground_truth.yaml").write_text(yaml.safe_dump({
            "task": task, "variant": variant["id"], "defect_type": variant["defect_type"],
            "defective": variant["defective"], "description": variant["description"],
        }, sort_keys=False))
        built.append(name)
    return built


def main() -> None:
    OUT.mkdir(exist_ok=True)
    names = []
    for task_dir in sorted(p for p in TASKS.iterdir() if (p / "variants.yaml").exists()):
        names += build_task(task_dir)
    print(f"built {len(names)} bundles in {OUT}")
    for n in names:
        print(" ", n)


if __name__ == "__main__":
    main()
