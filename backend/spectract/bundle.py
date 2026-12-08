"""Loading a merge-request bundle from disk.

A bundle is a directory with the whole spec-driven chain of one AI-generated merge request::

    mr.yaml            metadata: id, title, task scope, what the agent claims about its tests
    requirements.md    business requirements written by a human (BR-n)
    spec.md            generated specification (FR-n with acceptance criteria AC-n)
    plan.md            generated technical plan
    tasks.md           generated task list
    mr.md              generated merge-request description
    repo/              the repository after the change (src/, tests/, README.md, docs/)
    base/              (optional) the repository before the change, used to compute the diff
    regression/        (optional) tests of earlier requirements owned by Spectract, never shown to the agent
    swebench.yaml      (optional) SWE-bench harness metadata; with it, tests run in the instance's Docker image
"""

from __future__ import annotations

import difflib
import fnmatch
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .models import Requirement

REQ_LINE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:\*\*)?(?P<id>(?:BR|FR|AC|NFR)-\d+)(?:\*\*)?\s*(?P<refs>\((?:[^)]*)\))?\s*[:.\-–]\s*(?:\*\*)?\s*(?P<text>.+)$"
)
REF_ID = re.compile(r"\b(?:BR|FR|AC|NFR)-\d+\b")
TEXT_SUFFIXES = {".py", ".md", ".txt", ".rst", ".toml", ".cfg", ".ini", ".yaml", ".yml", ".json"}


CONFIG_SUFFIXES = {".yaml", ".yml", ".json", ".toml", ".ini", ".cfg"}


@dataclass
class RepoFile:
    path: str  # relative to repo root, posix
    text: str


@dataclass
class FileDiff:
    """Line-level base -> head diff that preserves deletions and anchor lines."""

    path: str
    status: str  # added | modified | deleted
    added_lines: set[int] = field(default_factory=set)
    removed_lines: set[int] = field(default_factory=set)
    anchor_lines: set[int] = field(default_factory=set)


@dataclass
class Bundle:
    root: Path
    meta: dict
    texts: dict[str, str]  # requirements/spec/plan/tasks/mr
    repo_files: dict[str, str]
    base_files: dict[str, str] | None
    regression_files: dict[str, str]
    requirements: list[Requirement] = field(default_factory=list)
    harness: dict | None = None  # swebench.yaml: Docker image, test command, PASS_TO_PASS ids (no answer key)

    @property
    def id(self) -> str:
        return str(self.meta.get("id", self.root.name))

    @property
    def title(self) -> str:
        return str(self.meta.get("title", self.id))

    @property
    def repo_dir(self) -> Path:
        return self.root / "repo"

    @property
    def src_dir(self) -> str:
        return str(self.meta.get("src_dir", "src"))

    @property
    def tests_dir(self) -> str:
        return str(self.meta.get("tests_dir", "tests"))

    def is_test_file(self, path: str) -> bool:
        name = Path(path).name
        return path.startswith(self.tests_dir + "/") or name.startswith("test_") or name.endswith("_test.py")

    def is_source_file(self, path: str) -> bool:
        return path.endswith(".py") and path.startswith(self.src_dir + "/") and not self.is_test_file(path)

    def is_doc_file(self, path: str) -> bool:
        spec_dirs = ("specs/", ".specify/", str(self.meta.get("spec_dir", "specs")).rstrip("/") + "/")
        if path.startswith(spec_dirs):
            return False  # spec-driven artifacts (spec/plan/tasks) are checked as such, not as documentation
        return path.endswith((".md", ".rst", ".txt")) and not self.is_test_file(path)

    def is_config_file(self, path: str) -> bool:
        spec_dirs = ("specs/", ".specify/", str(self.meta.get("spec_dir", "specs")).rstrip("/") + "/")
        if path.startswith(spec_dirs) or Path(path).name in (".spectract.yml", "mr.yaml", "ground_truth.yaml"):
            return False
        return Path(path).suffix.lower() in CONFIG_SUFFIXES and not self.is_test_file(path)

    # ------------------------------------------------------------------ diff
    def changed_files(self) -> list[str]:
        if self.base_files is None:
            return sorted(self.meta.get("changed_files") or self.repo_files)
        paths = set(self.repo_files) | set(self.base_files)
        return sorted(p for p in paths if self.repo_files.get(p) != self.base_files.get(p))

    def added_files(self) -> list[str]:
        if self.base_files is None:
            return []
        return sorted(p for p in self.repo_files if p not in self.base_files)

    def deleted_files(self) -> list[str]:
        if self.base_files is None:
            return []
        return sorted(p for p in self.base_files if p not in self.repo_files)

    def changed_lines(self, path: str) -> set[int]:
        """1-based line numbers in the new file that were added or modified."""
        return self.file_diff(path).added_lines

    def file_diff(self, path: str) -> FileDiff:
        """Structured base -> head diff preserving added lines, removed base lines, and head anchors for deletions."""
        new = self.repo_files.get(path)
        old = (self.base_files or {}).get(path) if self.base_files is not None else None
        if new is None:
            removed = set(range(1, (old or "").count("\n") + 2)) if old is not None else set()
            return FileDiff(path=path, status="deleted", removed_lines=removed)
        if old is None:
            added = set(range(1, new.count("\n") + 2))
            return FileDiff(path=path, status="added", added_lines=added)
        old_lines = old.splitlines()
        new_lines = new.splitlines()
        added: set[int] = set()
        removed: set[int] = set()
        anchors: set[int] = set()
        matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag in ("replace", "insert"):
                added.update(range(j1 + 1, j2 + 1))
            if tag in ("replace", "delete"):
                removed.update(range(i1 + 1, i2 + 1))
            if tag == "delete" and new_lines:
                if j1 > 0:
                    anchors.add(min(j1, len(new_lines)))
                if j1 < len(new_lines):
                    anchors.add(j1 + 1)
        return FileDiff(path=path, status="modified", added_lines=added, removed_lines=removed, anchor_lines=anchors)

    def unified_diff(self, path: str) -> str:
        old = (self.base_files or {}).get(path, "")
        new = self.repo_files.get(path, "")
        return "".join(
            difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}")
        )

    def scope_patterns(self) -> list[str]:
        """Paths the task is allowed to touch: mr.yaml `scope`, plus file paths named in tasks.md."""
        patterns = list(self.meta.get("scope") or [])
        for match in re.finditer(r"`([\w./*-]+\.(?:py|md))`", self.texts.get("tasks", "")):
            patterns.append(match.group(1))
        return patterns

    def in_scope(self, path: str) -> bool:
        patterns = self.scope_patterns()
        if not patterns:
            return True
        return any(fnmatch.fnmatch(path, p) or path.endswith("/" + p) or path == p for p in patterns)


def _read_tree(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    if not root.is_dir():
        return files
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in TEXT_SUFFIXES:
            continue
        rel = path.relative_to(root).as_posix()
        if any(part.startswith(".") or part in ("__pycache__", "node_modules") for part in rel.split("/")):
            continue
        try:
            files[rel] = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
    return files


def parse_requirements(text: str, source: str) -> list[Requirement]:
    reqs: list[Requirement] = []
    current_fr: str | None = None
    for line in text.splitlines():
        m = REQ_LINE.match(line)
        if not m:
            continue
        rid = m.group("id")
        kind = rid.split("-")[0]
        body = m.group("text").strip().strip("*").strip()
        refs = REF_ID.findall(m.group("refs") or "")
        if kind == "FR":
            current_fr = rid
        reqs.append(
            Requirement(
                id=rid,
                kind=kind,  # type: ignore[arg-type]
                text=body,
                source=source,
                parent=current_fr if kind == "AC" else None,
                refs=refs,
            )
        )
    return reqs


def load_bundle(path: str | Path) -> Bundle:
    root = Path(path).resolve()
    meta_path = root / "mr.yaml"
    meta = yaml.safe_load(meta_path.read_text()) if meta_path.exists() else {}
    texts = {}
    for name in ("requirements", "spec", "plan", "tasks", "mr"):
        p = root / f"{name}.md"
        texts[name] = p.read_text(encoding="utf-8") if p.exists() else ""
    base_dir = root / "base"
    bundle = Bundle(
        root=root,
        meta=meta or {},
        texts=texts,
        repo_files=_read_tree(root / "repo"),
        base_files=_read_tree(base_dir) if base_dir.is_dir() else None,
        regression_files=_read_tree(root / "regression"),
    )
    harness_path = root / "swebench.yaml"
    if harness_path.exists():
        bundle.harness = yaml.safe_load(harness_path.read_text()) or None
    reqs = parse_requirements(texts["requirements"], "requirements.md")
    reqs += [r for r in parse_requirements(texts["spec"], "spec.md") if r.kind != "BR"]
    bundle.requirements = reqs
    return bundle


# ---------------------------------------------------------------------- text helpers
NUMBER = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*(%|percent|eur|€|minutes?|min)?", re.IGNORECASE)


def numbers_in_text(text: str) -> set[float]:
    """Business-relevant numbers in prose. Percentages are added both as 10 and 0.10.

    Requirement ids (BR-1, AC-3) and list numbering are ignored.
    """
    cleaned = REF_ID.sub(" ", text)
    out: set[float] = set()
    for m in NUMBER.finditer(cleaned):
        raw = m.group(1).replace(",", ".")
        try:
            value = float(raw)
        except ValueError:
            continue
        out.add(round(value, 6))
        if (m.group(2) or "").lower() in ("%", "percent"):
            out.add(round(value / 100, 6))
    return out


RANGE = re.compile(r"\b(BR|FR|AC|NFR)-(\d+)\s*(?:\.\.\.?|…|–|—|\bto\b|\bthrough\b| - )\s*(?:\1-)?(\d+)\b")


def expand_ranges(text: str) -> str:
    """'FR-1 .. FR-4' -> 'FR-1 FR-2 FR-3 FR-4' so that range references count as explicit links."""

    def _sub(m: re.Match) -> str:
        kind, start, end = m.group(1), int(m.group(2)), int(m.group(3))
        if end <= start or end - start > 50:
            return m.group(0)
        return " ".join(f"{kind}-{i}" for i in range(start, end + 1))

    return RANGE.sub(_sub, text)


def find_line(text: str, needle: str) -> int | None:
    for i, line in enumerate(text.splitlines(), start=1):
        if needle in line:
            return i
    return None
