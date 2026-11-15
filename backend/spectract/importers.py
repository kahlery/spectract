"""Build a Spectract bundle from a real git repository produced by a spec-driven tool.

GitHub Spec Kit writes its artifacts to specs/<feature>/{spec.md, plan.md, tasks.md}. Given the commit before
and after the agent's work, this exports base/ and repo/ trees, copies the Spec Kit artifacts and, if
available, the human-written business requirements and the tests of earlier requirements.
"""

from __future__ import annotations

import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

import yaml


def _export(repo: Path, rev: str, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".tar") as tmp:
        subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", "-o", tmp.name, rev], check=True)
        with tarfile.open(tmp.name) as tar:
            tar.extractall(target, filter="data")


def import_git(repo: str, base: str, head: str, spec_dir: str, out: str,
               requirements: str | None = None, regression: str | None = None) -> Path:
    repo_path = Path(repo).resolve()
    out_path = Path(out).resolve()
    if out_path.exists():
        shutil.rmtree(out_path)
    _export(repo_path, base, out_path / "base")
    _export(repo_path, head, out_path / "repo")
    spec_src = out_path / "repo" / spec_dir
    for name in ("spec.md", "plan.md", "tasks.md"):
        if (spec_src / name).exists():
            shutil.copy(spec_src / name, out_path / name)
    if requirements:
        shutil.copy(requirements, out_path / "requirements.md")
    if regression:
        shutil.copytree(regression, out_path / "regression")
    log = subprocess.run(["git", "-C", str(repo_path), "log", "--format=%s%n%n%b", f"{base}..{head}"],
                         capture_output=True, text=True, check=True).stdout
    (out_path / "mr.md").write_text(log)
    title = log.strip().splitlines()[0] if log.strip() else f"{base}..{head}"
    meta = {"id": out_path.name, "title": title, "spec_dir": spec_dir, "source": {"repo": str(repo_path), "base": base, "head": head}}
    (out_path / "mr.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))
    return out_path
