"""Mutation testing: do the tests notice deliberately broken code?

A small, self-contained mutmut-style engine. Only lines changed by the merge request are mutated, so
the score measures the strength of the tests for exactly the behaviour under review.
"""

from __future__ import annotations

import ast
import copy
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ..config import settings
from ..models import ArtifactType as A
from ..models import EvidenceKind as K
from ..models import Question as Q
from ..runner import make_workspace, remove_workspace, run_pytest
from .context import CheckContext

_BINOP_SWAP = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult, ast.FloorDiv: ast.Mult}
_CMP_SWAP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq,
             ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is}


@dataclass
class Mutant:
    path: str
    line: int
    description: str
    source: str


class _Collector(ast.NodeVisitor):
    """Finds mutation points on the selected lines."""

    def __init__(self, lines: set[int]):
        self.lines = lines
        self.points: list[tuple[int, str, int]] = []  # (node index, description, line)
        self._i = -1

    def generic_visit(self, node):
        self._i += 1
        idx = self._i
        line = getattr(node, "lineno", None)
        if line in self.lines and not _in_docstring(node):
            if isinstance(node, ast.BinOp) and type(node.op) in _BINOP_SWAP:
                self.points.append((idx, f"{type(node.op).__name__} -> {_BINOP_SWAP[type(node.op)].__name__}", line))
            elif isinstance(node, ast.Compare) and type(node.ops[0]) in _CMP_SWAP:
                self.points.append((idx, f"{type(node.ops[0]).__name__} -> {_CMP_SWAP[type(node.ops[0])].__name__}", line))
            elif isinstance(node, ast.BoolOp):
                self.points.append((idx, "and <-> or", line))
            elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
                self.points.append((idx, f"{node.value} -> {not node.value}", line))
            elif isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
                self.points.append((idx, f"{node.value} -> {node.value + 1}", line))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and _looks_numeric(node.value):
                self.points.append((idx, f"'{node.value}' -> shifted", line))
            elif isinstance(node, ast.Return) and node.value is not None:
                self.points.append((idx, "return value -> None", line))
            elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                self.points.append((idx, "remove not", line))
            elif isinstance(node, ast.Raise):
                self.points.append((idx, "remove raise", line))
        super().generic_visit(node)


def _in_docstring(node) -> bool:
    return False


def _looks_numeric(value: str) -> bool:
    try:
        float(value)
        return True
    except ValueError:
        return False


class _Applier(ast.NodeTransformer):
    def __init__(self, target: int):
        self.target = target
        self._i = -1

    def generic_visit(self, node):
        self._i += 1
        if self._i == self.target:
            return self._mutate(node)
        return super().generic_visit(node)

    def _mutate(self, node):
        if isinstance(node, ast.BinOp):
            node.op = _BINOP_SWAP[type(node.op)]()
        elif isinstance(node, ast.Compare):
            node.ops = [_CMP_SWAP[type(node.ops[0])]()] + node.ops[1:]
        elif isinstance(node, ast.BoolOp):
            node.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
        elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
            node.value = not node.value
        elif isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            node.value = node.value + 1
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            node.value = str(float(node.value) + 1)
        elif isinstance(node, ast.Return):
            node.value = ast.Constant(value=None)
        elif isinstance(node, ast.UnaryOp):
            return node.operand
        elif isinstance(node, ast.Raise):
            return ast.Pass()
        return node


def _skip_lines(tree: ast.AST) -> set[int]:
    """Docstrings, logging and type annotations are not worth mutating."""
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
                skip.update(range(body[0].lineno, (body[0].end_lineno or body[0].lineno) + 1))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            skip.add(node.lineno)  # signature / default values
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.AnnAssign)) and getattr(node, "value", None) is None:
            skip.add(node.lineno)
    return skip


def generate_mutants(path: str, source: str, lines: set[int]) -> list[Mutant]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = lines - _skip_lines(tree)
    collector = _Collector(lines)
    collector.visit(tree)
    mutants = []
    for idx, desc, line in collector.points:
        mutated = _Applier(idx).visit(copy.deepcopy(tree))
        ast.fix_missing_locations(mutated)
        try:
            new_source = ast.unparse(mutated)
        except Exception:  # pragma: no cover - unparse failure on exotic syntax
            continue
        mutants.append(Mutant(path=path, line=line, description=desc, source=new_source))
    return mutants


def _sample(mutants: list[Mutant], limit: int) -> list[Mutant]:
    if len(mutants) <= limit:
        return mutants
    step = len(mutants) / limit
    return [mutants[int(i * step)] for i in range(limit)]


sample_mutants = _sample


def _nodes_in_order(tree: ast.AST) -> list[ast.AST]:
    """Nodes in the order _Collector numbers them (pre-order generic_visit)."""
    out: list[ast.AST] = []

    class _V(ast.NodeVisitor):
        def generic_visit(self, node):
            out.append(node)
            super().generic_visit(node)

    _V().visit(tree)
    return out


def _offset(lines: list[str], lineno: int, col: int) -> int:
    """Character offset of (1-based line, UTF-8 byte column) in the joined text."""
    before = sum(len(ln) for ln in lines[: lineno - 1])
    return before + len(lines[lineno - 1].encode("utf-8")[:col].decode("utf-8", errors="ignore"))


def generate_text_mutants(path: str, source: str, lines: set[int]) -> list[Mutant]:
    """Like generate_mutants, but only the mutated expression or statement is rewritten in the original text.

    The rest of the file stays byte-identical, so a mutant also runs on an older Python than the one that
    generated it (ast.unparse of a whole module may use newer syntax, e.g. in f-strings).
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = lines - _skip_lines(tree)
    collector = _Collector(lines)
    collector.visit(tree)
    nodes = _nodes_in_order(tree)
    parents = {id(child): node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    text_lines = source.splitlines(keepends=True)
    mutants: list[Mutant] = []
    seen: set[str] = set()
    for idx, desc, line in collector.points:
        node = nodes[idx]
        if isinstance(parents.get(id(node)), (ast.JoinedStr, ast.FormattedValue)) or not hasattr(node, "end_lineno"):
            continue  # pieces of f-strings have no reliable source positions
        if isinstance(node, ast.Return):
            replacement = "return None"
        elif isinstance(node, ast.Raise):
            replacement = "pass"
        else:
            mutated = _Applier(0)._mutate(copy.deepcopy(node))
            try:
                replacement = "(" + ast.unparse(mutated) + ")"
            except Exception:  # pragma: no cover - unparse failure on exotic syntax
                continue
        start = _offset(text_lines, node.lineno, node.col_offset)
        end = _offset(text_lines, node.end_lineno, node.end_col_offset)
        new_source = source[:start] + replacement + source[end:]
        if new_source == source or new_source in seen:
            continue
        try:
            ast.parse(new_source)
        except SyntaxError:
            continue
        seen.add(new_source)
        mutants.append(Mutant(path=path, line=line, description=desc, source=new_source))
    return mutants


def run_mutation(ctx: CheckContext) -> None:
    b = ctx.bundle
    targets = [p for p in b.changed_files() if b.is_source_file(p) and p in b.repo_files]
    base_run = ctx.results.get("test_run")
    if not targets:
        ctx.skip(A.TESTS, "mutation", "No changed Python source lines to mutate.")
        return
    if base_run is None or not base_run.all_passed:
        ctx.skip(A.TESTS, "mutation", "Mutation testing needs a green test suite; the re-run is not green.")
        return
    mutants: list[Mutant] = []
    for path in targets:
        mutants += generate_mutants(path, b.repo_files[path], b.changed_lines(path))
    mutants = _sample(mutants, settings.mutation_max)
    if not mutants:
        ctx.skip(A.TESTS, "mutation", "No mutation points on the changed lines.")
        return

    workers = max(1, settings.workers)
    workspaces = [make_workspace(b.repo_files) for _ in range(workers)]
    # Pre-normalise the original files through ast.unparse so that formatting differences never matter.
    survived: list[Mutant] = []
    killed = 0

    def _evaluate(job: tuple[int, Mutant]) -> bool:
        i, mutant = job
        work = workspaces[i % workers]
        target = work / mutant.path
        original = b.repo_files[mutant.path]
        target.write_text(mutant.source, encoding="utf-8")
        try:
            run = run_pytest(work, [b.tests_dir], src_dir=b.src_dir, fail_fast=True, timeout=60)
            return run.timed_out or not run.all_passed
        finally:
            target.write_text(original, encoding="utf-8")

    try:
        # Each worker owns one workspace: partition the jobs so no two threads share a directory.
        buckets = [[(i, m) for i, m in enumerate(mutants) if i % workers == w] for w in range(workers)]

        def _bucket(bucket):
            return [(m, _evaluate((i, m))) for i, m in bucket]

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for results in pool.map(_bucket, buckets):
                for mutant, was_killed in results:
                    if was_killed:
                        killed += 1
                    else:
                        survived.append(mutant)
    finally:
        for w in workspaces:
            remove_workspace(w)

    score = killed / len(mutants)
    ctx.results["mutation_score"] = score
    survivors = sorted(survived, key=lambda m: (m.path, m.line))
    ctx.record("mutation", A.TESTS, Q.TECHNICAL, K.REPRODUCIBLE, score >= 0.999,
               f"Tests detected {killed} of {len(mutants)} deliberately broken versions of the changed code "
               f"(mutation score {score:.0%}).",
               score=round(score, 4), killed=killed, total=len(mutants),
               survivors=[f"{m.path}:{m.line} {m.description}" for m in survivors[:20]])
    for m in survivors[:8]:
        line_text = b.repo_files[m.path].splitlines()[m.line - 1].strip()
        ctx.flag("mutation", A.TESTS, Q.TECHNICAL, K.REPRODUCIBLE, "low",
                 f"Tests still pass when this line is broken ({m.description}).",
                 quote=line_text, location=f"{m.path}:{m.line}")
