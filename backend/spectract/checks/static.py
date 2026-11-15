"""Static analysis: ruff, mypy, complexity and duplication of the changed code."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import sys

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


def _run_tool(cmd: list[str], cwd) -> subprocess.CompletedProcess | None:
    from ..runner import _env

    try:
        return subprocess.run(cmd, cwd=cwd, env=_env(cwd, "src"), capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None


def run_static(ctx: CheckContext) -> None:
    b = ctx.bundle
    changed = [p for p in b.changed_files() if p.endswith(".py") and p in b.repo_files]
    src_changed = [p for p in changed if b.is_source_file(p)]
    if not changed:
        ctx.skip(A.CODE, "static_analysis", "No changed Python files.")
        return
    work = make_workspace(b.repo_files)
    try:
        _ruff(ctx, work, changed)
        _mypy(ctx, work, src_changed)
    finally:
        remove_workspace(work)
    _complexity_and_duplication(ctx, src_changed)


def _ruff(ctx: CheckContext, work, files: list[str]) -> None:
    proc = _run_tool([sys.executable, "-m", "ruff", "check", "--output-format", "json", "--no-cache",
                      "--isolated", "--select", "E9,F,B,C90,SIM", "--line-length", "120", *files], work)
    if proc is None or proc.stdout.strip() == "":
        ctx.skip(A.CODE, "ruff", "ruff is not available.")
        return
    try:
        issues = json.loads(proc.stdout)
    except json.JSONDecodeError:
        ctx.skip(A.CODE, "ruff", "ruff output could not be parsed.")
        return
    serious = 0
    for issue in issues:
        path = issue.get("filename", "")
        rel = path.split(str(work) + "/")[-1]
        code = issue.get("code") or ""
        artifact = A.TESTS if ctx.bundle.is_test_file(rel) else A.CODE
        severity = "medium" if code.startswith(("F", "E9", "B")) else "low"
        if code.startswith("C9"):
            continue  # complexity handled by our own metric below
        serious += severity == "medium"
        row = issue.get("location", {}).get("row", 0)
        line = ctx.bundle.repo_files.get(rel, "").splitlines()[row - 1] if row else ""
        ctx.flag("ruff", artifact, Q.LONG_TERM if severity == "low" else Q.TECHNICAL, K.REPRODUCIBLE, severity,
                 f"ruff {code}: {issue.get('message')}", quote=line, location=f"{rel}:{row}")
    ctx.record("ruff", A.CODE, Q.TECHNICAL, K.REPRODUCIBLE, serious == 0,
               f"ruff: {len(issues)} issue(s), {serious} likely bug(s) in changed files.",
               issues=len(issues), serious=serious)


_MYPY_LINE = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+): error: (?P<msg>.*)$")


def _mypy(ctx: CheckContext, work, files: list[str]) -> None:
    if not files:
        return
    proc = _run_tool([sys.executable, "-m", "mypy", "--ignore-missing-imports", "--no-error-summary",
                      "--no-incremental", "--cache-dir=/dev/null", "--follow-imports=silent",
                      "--explicit-package-bases", "--config-file=/dev/null", *files],
                     work)
    if proc is None or "No module named mypy" in proc.stderr:
        ctx.skip(A.CODE, "mypy", "mypy is not available.")
        return
    errors = []
    for line in proc.stdout.splitlines():
        m = _MYPY_LINE.match(line)
        if m:
            errors.append(m)
            rel = m.group("file")
            row = int(m.group("line"))
            code_line = ctx.bundle.repo_files.get(rel, "").splitlines()[row - 1] if rel in ctx.bundle.repo_files else ""
            ctx.flag("mypy", A.CODE, Q.TECHNICAL, K.REPRODUCIBLE, "medium", f"mypy: {m.group('msg')}",
                     quote=code_line, location=f"{rel}:{row}")
    ctx.record("mypy", A.CODE, Q.TECHNICAL, K.REPRODUCIBLE, not errors,
               f"mypy: {len(errors)} type error(s) in changed source files.", errors=len(errors))


def _complexity_and_duplication(ctx: CheckContext, files: list[str]) -> None:
    b = ctx.bundle
    worst = 0
    windows: dict[str, list[str]] = {}
    for path in files:
        text = b.repo_files[path]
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
                if score > MAX_COMPLEXITY:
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
    ctx.record("complexity", A.CODE, Q.LONG_TERM, K.REPRODUCIBLE, worst <= MAX_COMPLEXITY and not dups,
               f"Max cyclomatic complexity of changed functions: {worst}; duplicated blocks: {len(dups)}.",
               max_complexity=worst, duplicated_blocks=len(dups))
