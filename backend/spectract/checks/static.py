"""Static analysis: ruff, mypy, complexity and duplication of the changed code."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass

from ..models import ArtifactType as A
from ..models import EvidenceKind as K
from ..models import Question as Q
from ..runner import make_workspace, remove_workspace
from .context import CheckContext

MAX_COMPLEXITY = 10
DUP_WINDOW = 6


def cyclomatic(fn: ast.AST) -> int:
    score = 1
    for node in ast.walk(fn):
        if isinstance(node, (ast.If, ast.For, ast.While, ast.IfExp, ast.ExceptHandler, ast.With,
                             ast.AsyncFor, ast.comprehension, ast.Assert, ast.match_case)):
            score += 1
        elif isinstance(node, ast.BoolOp):
            score += len(node.values) - 1
    return score


def _timeout() -> int:
    import os

    return int(os.environ.get("SPECTRACT_STATIC_TIMEOUT") or 120)


def _run_tool(cmd: list[str], cwd) -> subprocess.CompletedProcess | None:
    from ..runner import _env

    try:
        return subprocess.run(cmd, cwd=cwd, env=_env(cwd, "src"), capture_output=True, text=True, timeout=_timeout())
    except (OSError, subprocess.TimeoutExpired):
        return None


@dataclass
class StaticIssue:
    tool: str
    code: str
    path: str
    line: int
    message: str

    def key(self) -> tuple[str, str, str, str]:
        return (self.tool, self.code, self.path, normalise_message(self.message))


_NUM = re.compile(r"\b\d+\b")
_QUOTED_LINE = re.compile(r"\b(?:line|lines)\s+\d+", re.IGNORECASE)


def normalise_message(message: str) -> str:
    """Message without line numbers and other counts, so that a finding moved by the patch keeps its key."""
    return " ".join(_NUM.sub("#", _QUOTED_LINE.sub("line #", message)).split()).lower()


def introduced(head: list[StaticIssue], base: list[StaticIssue], changed: dict[str, set[int]]) -> tuple[list[StaticIssue], int]:
    """Findings of `head` that the patch introduced: per (tool, rule, file, normalised message), only the excess
    over the same files at base counts. Within a key, findings on changed lines are taken first.
    Returns (introduced findings, number of pre-existing findings ignored)."""
    base_counts: dict[tuple, int] = {}
    for issue in base:
        base_counts[issue.key()] = base_counts.get(issue.key(), 0) + 1
    groups: dict[tuple, list[StaticIssue]] = {}
    for issue in head:
        groups.setdefault(issue.key(), []).append(issue)
    out: list[StaticIssue] = []
    ignored = 0
    for key, issues in groups.items():
        issues.sort(key=lambda i: (i.line not in changed.get(i.path, set()), i.line))
        excess = max(0, len(issues) - base_counts.get(key, 0))
        out += issues[:excess]
        ignored += len(issues) - excess
    out.sort(key=lambda i: (i.path, i.line, i.code))
    return out, ignored


def run_static(ctx: CheckContext) -> None:
    b = ctx.bundle
    changed = [p for p in b.changed_files() if p.endswith(".py") and p in b.repo_files]
    src_changed = [p for p in changed if b.is_source_file(p)]
    if not changed:
        ctx.skip(A.CODE, "static_analysis", "No changed Python files.")
        return
    work = make_workspace(b.repo_files)
    try:
        ruff_head = _ruff_issues(work, changed)
        mypy_head = _mypy_issues(work, src_changed) if src_changed else []
    finally:
        remove_workspace(work)
    # Compare against the same files at base, so that findings the patch did not introduce do not count.
    ruff_base: list[StaticIssue] | None = []
    mypy_base: list[StaticIssue] | None = []
    if b.base_files is not None and (ruff_head or mypy_head):
        in_base = [p for p in changed if p in b.base_files]
        if in_base:
            base_work = make_workspace(b.base_files)
            try:
                ruff_base = _ruff_issues(base_work, in_base) if ruff_head else []
                src_in_base = [p for p in src_changed if p in b.base_files]
                mypy_base = _mypy_issues(base_work, src_in_base) if mypy_head and src_in_base else []
            finally:
                remove_workspace(base_work)
    lines = {p: b.changed_lines(p) for p in changed}
    _report_ruff(ctx, ruff_head, ruff_base, lines)
    if src_changed:
        _report_mypy(ctx, mypy_head, mypy_base, lines)
    _complexity_and_duplication(ctx, src_changed)


def _ruff_issues(work, files: list[str]) -> list[StaticIssue] | None:
    """None if ruff could not run."""
    proc = _run_tool([sys.executable, "-m", "ruff", "check", "--output-format", "json", "--no-cache",
                      "--isolated", "--select", "E9,F,B,C90,SIM", "--line-length", "120", *files], work)
    if proc is None or proc.stdout.strip() == "":
        return None
    try:
        issues = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    out = []
    for issue in issues:
        code = issue.get("code") or ""
        if code.startswith("C9"):
            continue  # complexity handled by our own metric below
        rel = issue.get("filename", "").split(str(work) + "/")[-1]
        out.append(StaticIssue("ruff", code, rel, issue.get("location", {}).get("row", 0) or 0,
                               issue.get("message") or ""))
    return out


def _diffed(head: list[StaticIssue] | None, base: list[StaticIssue] | None,
            lines: dict[str, set[int]]) -> tuple[list[StaticIssue], int]:
    if head is None:
        return [], 0
    if base is None:  # the base run failed: count everything, as without a base
        return head, 0
    return introduced(head, base, lines)


def _report_ruff(ctx: CheckContext, head, base, lines) -> None:
    if head is None:
        ctx.skip(A.CODE, "ruff", "ruff is not available.")
        return
    issues, ignored = _diffed(head, base, lines)
    serious = 0
    for issue in issues:
        artifact = A.TESTS if ctx.bundle.is_test_file(issue.path) else A.CODE
        severity = "medium" if issue.code.startswith(("F", "E9", "B")) else "low"
        serious += severity == "medium"
        row = issue.line
        line = ctx.bundle.repo_files.get(issue.path, "").splitlines()[row - 1] if row else ""
        ctx.flag("ruff", artifact, Q.LONG_TERM if severity == "low" else Q.TECHNICAL, K.REPRODUCIBLE, severity,
                 f"ruff {issue.code}: {issue.message}", quote=line, location=f"{issue.path}:{row}")
    ctx.record("ruff", A.CODE, Q.TECHNICAL, K.REPRODUCIBLE, serious == 0,
               f"ruff: {len(issues)} issue(s), {serious} likely bug(s) introduced in changed files"
               + (f" ({ignored} pre-existing at base ignored)." if ignored else "."),
               issues=len(issues), serious=serious, pre_existing=ignored)


_MYPY_LINE = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+): error: (?P<msg>.*?)(?:\s+\[(?P<code>[\w-]+)\])?$")


def _mypy_issues(work, files: list[str]) -> list[StaticIssue] | None:
    proc = _run_tool([sys.executable, "-m", "mypy", "--ignore-missing-imports", "--no-error-summary",
                      "--no-incremental", "--cache-dir=/dev/null", "--follow-imports=silent",
                      "--explicit-package-bases", "--config-file=/dev/null", *files],
                     work)
    if proc is None or "No module named mypy" in proc.stderr:
        return None
    wanted = set(files)
    out = []
    for line in proc.stdout.splitlines():
        m = _MYPY_LINE.match(line)
        if m and m.group("file") in wanted:
            out.append(StaticIssue("mypy", m.group("code") or "", m.group("file"), int(m.group("line")), m.group("msg")))
    return out


def _report_mypy(ctx: CheckContext, head, base, lines) -> None:
    if head is None:
        ctx.skip(A.CODE, "mypy", "mypy is not available.")
        return
    errors, ignored = _diffed(head, base, lines)
    for issue in errors:
        rel, row = issue.path, issue.line
        code_line = ctx.bundle.repo_files.get(rel, "").splitlines()[row - 1] if rel in ctx.bundle.repo_files else ""
        ctx.flag("mypy", A.CODE, Q.TECHNICAL, K.REPRODUCIBLE, "medium", f"mypy: {issue.message}",
                 quote=code_line, location=f"{rel}:{row}")
    ctx.record("mypy", A.CODE, Q.TECHNICAL, K.REPRODUCIBLE, not errors,
               f"mypy: {len(errors)} type error(s) introduced in changed source files"
               + (f" ({ignored} pre-existing at base ignored)." if ignored else "."),
               errors=len(errors), pre_existing=ignored)


def _complexity_and_duplication(ctx: CheckContext, files: list[str]) -> None:
    b = ctx.bundle
    worst = 0
    over_limit = 0
    windows: dict[str, list[str]] = {}
    for path in files:
        text = b.repo_files[path]
        before = _function_complexity((b.base_files or {}).get(path, ""))
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            ctx.flag("syntax", A.CODE, Q.TECHNICAL, K.REPRODUCIBLE, "high", f"Syntax error: {exc.msg}",
                     location=f"{path}:{exc.lineno}")
            continue
        changed = b.changed_lines(path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                span = set(range(node.lineno, (node.end_lineno or node.lineno) + 1))
                if not span & changed:
                    continue
                score = cyclomatic(node)
                worst = max(worst, score)
                # Only complexity the patch introduced counts: a function already over the limit at base is
                # pre-existing upstream debt, not a finding about this change.
                if score > MAX_COMPLEXITY and before.get(_qualname(tree, node), 0) <= MAX_COMPLEXITY:
                    over_limit += 1
                    ctx.flag("complexity", A.CODE, Q.LONG_TERM, K.REPRODUCIBLE, "medium",
                             f"Function {node.name} has cyclomatic complexity {score} (limit {MAX_COMPLEXITY}).",
                             quote=text.splitlines()[node.lineno - 1], location=f"{path}:{node.lineno}")
        lines = [ln.strip() for ln in text.splitlines()]
        for i in range(len(lines) - DUP_WINDOW + 1):
            chunk = [ln for ln in lines[i:i + DUP_WINDOW]]
            if sum(1 for ln in chunk if len(ln) > 3 and not ln.startswith(("#", '"', "'"))) < DUP_WINDOW:
                continue
            if not set(range(i + 1, i + DUP_WINDOW + 1)) & changed:
                continue
            key = hashlib.sha1("\n".join(chunk).encode()).hexdigest()
            windows.setdefault(key, []).append(f"{path}:{i + 1}")
    dups = [locs for locs in windows.values() if len(locs) > 1]
    for locs in dups[:5]:
        path, _, line = locs[0].partition(":")
        ctx.flag("duplication", A.CODE, Q.LONG_TERM, K.REPRODUCIBLE, "low",
                 f"{DUP_WINDOW} identical lines appear at {', '.join(locs)}.",
                 quote=b.repo_files[path].splitlines()[int(line) - 1], location=locs[0])
    ctx.record("complexity", A.CODE, Q.LONG_TERM, K.REPRODUCIBLE, not over_limit and not dups,
               f"Max cyclomatic complexity of changed functions: {worst}"
               f" ({over_limit} pushed over {MAX_COMPLEXITY} by this change); duplicated blocks: {len(dups)}.",
               max_complexity=worst, introduced_over_limit=over_limit, duplicated_blocks=len(dups))


def _qualname(tree: ast.AST, target: ast.AST) -> str:
    """Class.method style name of a function node (nested functions included)."""
    path: list[str] = []

    def visit(node: ast.AST, prefix: list[str]) -> bool:
        for child in ast.iter_child_nodes(node):
            if child is target:
                path.extend(prefix + [target.name])  # type: ignore[attr-defined]
                return True
            name = getattr(child, "name", None) if isinstance(
                child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) else None
            if visit(child, prefix + [name] if name else prefix):
                return True
        return False

    visit(tree, [])
    return ".".join(path)


def _function_complexity(text: str) -> dict[str, int]:
    """Qualified function name -> cyclomatic complexity, for the base version of a file."""
    if not text:
        return {}
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}
    out: dict[str, int] = {}

    def visit(node: ast.AST, prefix: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out[".".join(prefix + [child.name])] = cyclomatic(child)
                visit(child, prefix + [child.name])
            elif isinstance(child, ast.ClassDef):
                visit(child, prefix + [child.name])
            else:
                visit(child, prefix)

    visit(tree, [])
    return out
