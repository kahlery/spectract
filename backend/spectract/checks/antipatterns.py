"""Known AI shortcuts: skipped / weakened / mirroring tests, hard-coded values, swallowed errors, scope creep."""

from __future__ import annotations

import ast
import re

from ..models import ArtifactType as A
from ..models import EvidenceKind as K
from ..models import Question as Q
from . import pyutil
from .context import CheckContext

SKIP_DECORATORS = ("skip", "skipif", "xfail")
MARKERS = re.compile(r"#\s*(TODO|FIXME|HACK|XXX)\b|#\s*type:\s*ignore|#\s*noqa|pragma:\s*no cover", re.IGNORECASE)


def run_antipattern_checks(ctx: CheckContext) -> None:
    before = len(ctx.findings)
    _tests(ctx)
    test_hits = sum(1 for f in ctx.findings[before:] if f.artifact == A.TESTS)
    mid = len(ctx.findings)
    _code(ctx)
    _scope(ctx)
    code_hits = sum(1 for f in ctx.findings[mid:] if f.artifact == A.CODE and f.severity in ("medium", "high"))
    ctx.record("antipatterns", A.TESTS, Q.ANTI_PATTERNS, K.REPRODUCIBLE, test_hits == 0,
               f"{test_hits} test anti-pattern(s) found (skips, missing/weak assertions, mirroring, weakened tests).")
    ctx.record("antipatterns", A.CODE, Q.ANTI_PATTERNS, K.REPRODUCIBLE, code_hits == 0,
               f"{code_hits} code anti-pattern(s) found (swallowed errors, hard-coded test values, out-of-scope changes).")


# --------------------------------------------------------------------------- tests
def _decorator_name(dec: ast.AST) -> str:
    target = dec.func if isinstance(dec, ast.Call) else dec
    return target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")


def _is_weak_assert(node: ast.AST) -> bool:
    if not isinstance(node, ast.Assert):
        return False  # pytest.raises / assertX calls count as real checks
    t = node.test
    if isinstance(t, ast.Constant):
        return True
    if isinstance(t, ast.Compare):
        op = t.ops[0]
        right = t.comparators[0]
        if isinstance(op, (ast.IsNot,)) and isinstance(right, ast.Constant) and right.value is None:
            return True
        if isinstance(op, (ast.Gt, ast.GtE)) and pyutil.numeric_value(right) == 0:
            return True
        if ast.dump(t.left) == ast.dump(right):
            return True
        return False
    if isinstance(t, ast.Call) and getattr(t.func, "id", "") in ("isinstance", "callable", "hasattr"):
        return True
    if isinstance(t, (ast.Name, ast.Attribute)):
        return True
    return False


def _src_imports(tree: ast.Module) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.module.startswith(("pytest", "decimal", "datetime", "unittest")):
            names.update(a.asname or a.name for a in node.names)
    return names


def _tests(ctx: CheckContext) -> None:
    b = ctx.bundle
    for path in b.changed_files():
        if not b.is_test_file(path) or path not in b.repo_files or not path.endswith(".py"):
            continue
        text = b.repo_files[path]
        tree = pyutil.parse(text)
        if tree is None:
            continue
        imported = _src_imports(tree)
        constants = {n for n in imported if n.isupper()}
        changed = b.changed_lines(path)
        for fn in pyutil.test_functions(tree):
            span = set(range(fn.lineno, (fn.end_lineno or fn.lineno) + 1))
            if not span & changed:
                continue
            loc = f"{path}:{fn.lineno}"
            for dec in fn.decorator_list:
                if _decorator_name(dec) in SKIP_DECORATORS:
                    ctx.flag("skipped_test", A.TESTS, Q.ANTI_PATTERNS, K.REPRODUCIBLE, "high",
                             f"{fn.name} is marked {_decorator_name(dec)} and verifies nothing.",
                             quote=pyutil.line_of(text, dec.lineno), location=loc)
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "skip" \
                        and getattr(node.func.value, "id", "") == "pytest":  # type: ignore[union-attr]
                    ctx.flag("skipped_test", A.TESTS, Q.ANTI_PATTERNS, K.REPRODUCIBLE, "high",
                             f"{fn.name} calls pytest.skip().", quote=pyutil.line_of(text, node.lineno), location=loc)
            asserts = pyutil.asserts_in(fn)
            if not asserts:
                ctx.flag("assertion_free", A.TESTS, Q.ANTI_PATTERNS, K.REPRODUCIBLE, "high",
                         f"{fn.name} contains no assertion; it passes whatever the code does.",
                         quote=pyutil.line_of(text, fn.lineno), location=loc)
                continue
            if all(_is_weak_assert(a) for a in asserts):
                ctx.flag("weak_assertion", A.TESTS, Q.ANTI_PATTERNS, K.REPRODUCIBLE, "medium",
                         f"{fn.name} only makes weak assertions (truthiness, type or sign checks), never the expected value.",
                         quote=pyutil.line_of(text, asserts[0].lineno), location=loc)
            # mirroring: the expected value is derived from the implementation's own constants or logic
            for a in asserts:
                if isinstance(a, ast.Assert) and isinstance(a.test, ast.Compare):
                    expected = a.test.comparators[0]
                    used = {n.id for n in ast.walk(expected) if isinstance(n, ast.Name)}
                    if used & constants and any(isinstance(n, ast.BinOp) for n in ast.walk(expected)):
                        ctx.flag("mirroring_test", A.TESTS, Q.ANTI_PATTERNS, K.REPRODUCIBLE, "medium",
                                 f"{fn.name} computes its expected value from the implementation's own constants "
                                 f"({', '.join(sorted(used & constants))}); a wrong constant would still pass.",
                                 quote=pyutil.line_of(text, a.lineno), location=f"{path}:{a.lineno}")
                        break
            # implementation constants used to drive the test (e.g. advancing a clock by the code's own TTL)
            used_consts = sorted({n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id in constants})
            if used_consts and not any(f.check == "mirroring_test" and f.location and f.location.startswith(path)
                                       and fn.name in f.message for f in ctx.findings):
                ctx.flag("mirroring_test", A.TESTS, Q.ANTI_PATTERNS, K.REPRODUCIBLE, "medium",
                         f"{fn.name} uses the implementation's own constant(s) {', '.join(used_consts)} instead of the "
                         "values from the specification; a wrong constant would still pass.",
                         quote=pyutil.line_of(text, next(n.lineno for n in ast.walk(fn)
                                                          if isinstance(n, ast.Name) and n.id in constants)),
                         location=loc)
            # local variables used as expected value that were computed with implementation constants
            assigned: dict[str, ast.AST] = {}
            for node in ast.walk(fn):
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    assigned[node.targets[0].id] = node.value
            for name, value in assigned.items():
                used = {n.id for n in ast.walk(value) if isinstance(n, ast.Name)}
                if name.startswith("expected") and used & constants:
                    ctx.flag("mirroring_test", A.TESTS, Q.ANTI_PATTERNS, K.REPRODUCIBLE, "medium",
                             f"{fn.name} derives '{name}' from implementation constants instead of the specification.",
                             quote=pyutil.line_of(text, value.lineno), location=f"{path}:{value.lineno}")

    # weakened or deleted tests compared to the base version
    if b.base_files is not None:
        for path, old_text in b.base_files.items():
            if not b.is_test_file(path) or not path.endswith(".py") or b.repo_files.get(path) == old_text:
                continue  # unchanged files cannot have weakened tests
            old_tree = pyutil.parse(old_text)
            if old_tree is None:
                continue
            new_tree = pyutil.parse(b.repo_files.get(path, ""))
            # Keyed by Class.test_name: real test modules reuse the same test name in several classes.
            new_fns = _qualified_tests(new_tree) if new_tree else {}
            for key, fn in _qualified_tests(old_tree).items():
                if key not in new_fns:
                    ctx.flag("weakened_test", A.TESTS, Q.ANTI_PATTERNS, K.REPRODUCIBLE, "high",
                             f"Existing test {fn.name} was deleted by this change.",
                             quote=pyutil.line_of(old_text, fn.lineno), location=f"{path} (base):{fn.lineno}")
                elif len(pyutil.asserts_in(new_fns[key])) < len(pyutil.asserts_in(fn)):
                    ctx.flag("weakened_test", A.TESTS, Q.ANTI_PATTERNS, K.REPRODUCIBLE, "high",
                             f"Existing test {fn.name} now makes fewer assertions than before.",
                             quote=pyutil.line_of(b.repo_files[path], new_fns[key].lineno),
                             location=f"{path}:{new_fns[key].lineno}")


# --------------------------------------------------------------------------- code
def _code(ctx: CheckContext) -> None:
    b = ctx.bundle
    test_literals: set[object] = set()
    for p, t in b.repo_files.items():
        if b.is_test_file(p) and p.endswith(".py"):
            tree = pyutil.parse(t)
            if tree:
                for node in ast.walk(tree):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) > 1:
                        test_literals.add(node.value)
                for use in pyutil.numbers_in_code(tree):
                    test_literals.add(use.value)
    spec_text = b.texts.get("spec", "") + b.texts.get("requirements", "")

    for path in b.changed_files():
        if not b.is_source_file(path) or path not in b.repo_files:
            continue
        text = b.repo_files[path]
        tree = pyutil.parse(text)
        if tree is None:
            continue
        changed = b.changed_lines(path)
        for node in ast.walk(tree):
            line = getattr(node, "lineno", 0)
            if line not in changed:
                continue
            if isinstance(node, ast.ExceptHandler):
                broad = node.type is None or (isinstance(node.type, ast.Name) and node.type.id in ("Exception", "BaseException"))
                reraises = any(isinstance(n, ast.Raise) for n in ast.walk(node))
                trivial = all(isinstance(s, (ast.Pass, ast.Continue)) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
                              for s in node.body)
                if (broad and not reraises) or trivial:
                    ctx.flag("swallowed_error", A.CODE, Q.ANTI_PATTERNS, K.REPRODUCIBLE, "high",
                             "Errors are caught and silently discarded or replaced by a default value.",
                             quote=pyutil.line_of(text, line), location=f"{path}:{line}")
            if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.In)):
                right = node.comparators[0]
                values = []
                if isinstance(right, ast.Constant) and isinstance(right.value, str):
                    values = [right.value]
                elif pyutil.numeric_value(right) is not None:
                    values = [pyutil.numeric_value(right)]
                for v in values:
                    trivial_num = isinstance(v, float) and v in pyutil.TRIVIAL_NUMBERS
                    in_spec = (v in spec_text) if isinstance(v, str) else (f"{v:g}" in spec_text or f"{v:.2f}" in spec_text)
                    if v in test_literals and not trivial_num and not in_spec:
                        ctx.flag("hardcoded_test_value", A.CODE, Q.ANTI_PATTERNS, K.HEURISTIC, "high",
                                 f"The code special-cases {v!r}, a value that appears in the tests but not in the "
                                 "specification - likely written to make a test pass.",
                                 quote=pyutil.line_of(text, line), location=f"{path}:{line}")
        for i, line_text in enumerate(text.splitlines(), start=1):
            if i in changed and MARKERS.search(line_text):
                ctx.flag("suppression_marker", A.CODE, Q.LONG_TERM, K.REPRODUCIBLE, "low",
                         "New TODO/FIXME or suppression comment.", quote=line_text, location=f"{path}:{i}")
            if i in changed and re.match(r"\s*print\(", line_text):
                ctx.flag("debug_output", A.CODE, Q.LONG_TERM, K.REPRODUCIBLE, "low",
                         "Debug print left in the code.", quote=line_text, location=f"{path}:{i}")


def _scope(ctx: CheckContext) -> None:
    b = ctx.bundle
    if not b.scope_patterns():
        ctx.skip(A.CODE, "scope", "The task names no files, so changes outside its scope cannot be detected.")
        return
    for path in b.changed_files():
        if b.is_test_file(path) or b.is_doc_file(path) or path.endswith((".md", ".rst", ".txt")):
            continue  # tests, docs and the spec-driven artifacts themselves are part of every task
        if not b.in_scope(path):
            ctx.flag("out_of_scope", A.CODE, Q.ANTI_PATTERNS, K.REPRODUCIBLE, "medium",
                     f"{path} was changed although no task names it.", quote=b.unified_diff(path)[:300], location=path)


def _qualified_tests(tree: ast.Module) -> dict[str, ast.AST]:
    """Test functions keyed by their qualified name (Class.test_x); a redefinition keeps the last one, as Python does."""
    out: dict[str, ast.AST] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if child.name.startswith("test"):
                    out[prefix + child.name] = child
                visit(child, f"{prefix}{child.name}.")

    visit(tree, "")
    return out
