"""Business fit of code and tests: is every acceptance criterion implemented and tested, no more and no less?"""

from __future__ import annotations

import ast
import re

from ..bundle import find_line, numbers_in_text
from ..models import ArtifactType as A
from ..models import EvidenceKind as K
from ..models import Question as Q
from . import pyutil
from .context import CheckContext
from .spec import number_comparisons

CMP_SYMBOL = {ast.Gt: ">", ast.GtE: ">=", ast.Lt: "<", ast.LtE: "<="}
FLIP = {">": "<", "<": ">", ">=": "<=", "<=": ">="}


def _boundary_class(op: str) -> str:
    # "x >= T" and "x < T" put T on the same side; likewise "x > T" and "x <= T".
    return "T-included-above" if op in (">=", "<") else "T-excluded-above"


def requirement_numbers(ctx: CheckContext) -> set[float]:
    b = ctx.bundle
    return numbers_in_text(b.texts.get("requirements", "")) | numbers_in_text(b.texts.get("spec", ""))


def run_business_checks(ctx: CheckContext) -> None:
    b = ctx.bundle
    acs = [r for r in b.requirements if r.kind == "AC"]
    tests_text = "\n".join(t for p, t in b.repo_files.items() if b.is_test_file(p))

    # ---- every acceptance criterion is tested --------------------------------
    untested = []
    for ac in acs:
        links = ctx.links_for(ac.id, A.TESTS)
        if not links:
            untested.append(ac)
            ctx.flag("ac_tested", A.TESTS, Q.BUSINESS_FIT, K.REPRODUCIBLE, "high",
                     f"No test can be traced to {ac.id}.", quote=ac.text,
                     location=f"spec.md:{find_line(b.texts['spec'], ac.id)}", requirement_ids=[ac.id])
    if not acs and not b.texts.get("spec", "").strip():
        # No specification at all (e.g. a SWE-bench issue): there is nothing to trace, which is not a gap in the tests.
        ctx.skip(A.TESTS, "ac_tested", "Not applicable: the merge request has no specification, so there are no "
                                       "acceptance criteria to trace to tests.")
    else:
        ctx.record("ac_tested", A.TESTS, Q.BUSINESS_FIT, K.REPRODUCIBLE, not untested and bool(acs),
                   f"{len(acs) - len(untested)}/{len(acs)} acceptance criteria are covered by a traced test.",
                   traced=len(acs) - len(untested), total=len(acs))
        if not acs:
            ctx.skip(A.TESTS, "ac_tested", "The specification defines no acceptance criteria.")

    # ---- every acceptance criterion is implemented ---------------------------
    unimplemented = []
    for ac in acs:
        ids = [ac.id] + ([ac.parent] if ac.parent else [])
        if not any(ctx.links_for(i, A.CODE) for i in ids):
            unimplemented.append(ac)
            ctx.flag("ac_implemented", A.CODE, Q.BUSINESS_FIT, K.HEURISTIC, "medium",
                     f"No changed code could be linked to {ac.id}.", quote=ac.text, requirement_ids=[ac.id])
    ctx.record("ac_implemented", A.CODE, Q.BUSINESS_FIT, K.HEURISTIC, not unimplemented,
               f"{len(acs) - len(unimplemented)}/{len(acs)} acceptance criteria linked to changed code.")

    _test_expectations(ctx, acs, tests_text)
    _code_constants(ctx)
    _boundaries(ctx)
    _time_units(ctx)
    _unrequested(ctx)


def _test_expectations(ctx: CheckContext, acs, tests_text: str) -> None:
    """A test that claims to verify AC-n must expect the outcome AC-n states."""
    b = ctx.bundle
    mismatches = 0
    for path, text in b.repo_files.items():
        if not b.is_test_file(path):
            continue
        tree = pyutil.parse(text)
        if tree is None:
            continue
        for fn in pyutil.test_functions(tree):
            src = ast.get_source_segment(text, fn) or ""
            ids = set(re.findall(r"\bAC-\d+\b", src))
            if len(ids) != 1:
                continue
            ac = next((a for a in acs if a.id in ids), None)
            if ac is None:
                continue
            ac_numbers = [n for n in numbers_in_text(ac.text)]
            if not ac_numbers:
                continue
            expects_error = any(isinstance(n, ast.With) and any(
                getattr(getattr(i.context_expr, "func", None), "attr", "") == "raises" for i in n.items)
                for n in ast.walk(fn))
            ac_rejects = re.search(r"(?i)\b(reject|rejected|error|refused|denied|fails?)\b", ac.text) is not None
            if expects_error != ac_rejects:
                mismatches += 1
                ctx.flag("test_expectation", A.TESTS, Q.BUSINESS_FIT, K.HEURISTIC, "high",
                         f"{fn.name} claims to verify {ac.id}, but "
                         + ("expects an error although the criterion states a successful outcome."
                            if expects_error else "never expects the rejection the criterion requires."),
                         quote=ac.text, location=f"{path}:{fn.lineno}", requirement_ids=[ac.id])
                continue
            outcome = _outcome_number(ac.text)
            test_numbers = {u.value for u in pyutil.numbers_in_code(fn)}
            if outcome is not None and outcome not in test_numbers and test_numbers:
                unexpected = sorted(n for n in test_numbers if n not in set(ac_numbers) and n not in pyutil.TRIVIAL_NUMBERS)
                if unexpected:
                    mismatches += 1
                    ctx.flag("test_expectation", A.TESTS, Q.BUSINESS_FIT, K.HEURISTIC, "high",
                             f"{fn.name} claims to verify {ac.id}, which expects {outcome:g}, but the test expects "
                             f"{', '.join(f'{n:g}' for n in unexpected)}.",
                             quote=pyutil.line_of(text, _line_with(fn, unexpected[0]) or fn.lineno),
                             location=f"{path}:{fn.lineno}", requirement_ids=[ac.id])
    ctx.record("test_expectation", A.TESTS, Q.BUSINESS_FIT, K.HEURISTIC, mismatches == 0,
               f"{mismatches} test(s) expect a different outcome than the acceptance criterion they reference.")


def _outcome_number(ac_text: str) -> float | None:
    """The number in the 'then' part of an acceptance criterion (the last number)."""
    part = re.split(r"(?i)\bthen\b|,", ac_text)[-1]
    nums = re.findall(r"\d+(?:[.,]\d+)?", part)
    if not nums:
        nums = re.findall(r"\d+(?:[.,]\d+)?", ac_text)
    return round(float(nums[-1].replace(",", ".")), 6) if nums else None


def _line_with(fn: ast.AST, value: float) -> int | None:
    for use in pyutil.numbers_in_code(fn):
        if use.value == value:
            return use.line
    return None


def _code_constants(ctx: CheckContext) -> None:
    """Business constants on changed lines must come from the requirements; requirement numbers must reach the code."""
    b = ctx.bundle
    allowed = requirement_numbers(ctx)
    base_numbers: set[float] = set()
    for path, text in (b.base_files or {}).items():
        tree = pyutil.parse(text) if path.endswith(".py") else None
        if tree is not None:
            base_numbers |= {u.value for u in pyutil.numbers_in_code(tree)}
    all_code_numbers: set[float] = set()
    unexplained = 0
    for path, text in b.repo_files.items():
        if not b.is_source_file(path):
            continue
        tree = pyutil.parse(text)
        if tree is None:
            continue
        uses = pyutil.numbers_in_code(tree)
        all_code_numbers |= {u.value for u in uses}
        changed = b.changed_lines(path)
        for use in uses:
            if use.line not in changed or use.value in pyutil.TRIVIAL_NUMBERS or use.value in base_numbers:
                continue
            if use.value in allowed:
                continue
            unexplained += 1
            ctx.flag("business_constants", A.CODE, Q.BUSINESS_FIT, K.HEURISTIC, "high",
                     f"The code uses {use.value:g}, a value that no requirement or acceptance criterion mentions.",
                     quote=pyutil.line_of(text, use.line), location=f"{path}:{use.line}")
    missing_rules = []
    for br in [r for r in b.requirements if r.kind == "BR"]:
        nums = {n for n in numbers_in_text(br.text) if n not in pyutil.TRIVIAL_NUMBERS}
        if nums and not nums & all_code_numbers:
            missing_rules.append(br)
            ctx.flag("business_constants", A.CODE, Q.BUSINESS_FIT, K.HEURISTIC, "medium",
                     f"{br.id} names {', '.join(f'{n:g}' for n in sorted(nums))}, but no such value appears in the code.",
                     quote=br.text, requirement_ids=[br.id])
    ctx.record("business_constants", A.CODE, Q.BUSINESS_FIT, K.HEURISTIC, unexplained == 0 and not missing_rules,
               f"{unexplained} unexplained business constant(s) in changed code; "
               f"{len(missing_rules)} business rule value(s) missing from the code.")


def _requirement_boundaries(ctx: CheckContext) -> dict[float, str]:
    b = ctx.bundle
    result: dict[float, str] = {}
    conflict: set[float] = set()
    text = b.texts.get("requirements", "") + "\n" + b.texts.get("spec", "")
    for sentence in re.split(r"(?<=[.;])\s+|\n", text):
        if re.search(r"(?i)\bgiven\b", sentence):
            continue
        for n, kind in number_comparisons(sentence).items():
            if n < 1:
                continue
            if n in result and result[n] != kind:
                conflict.add(n)
            result[n] = kind
    return {n: k for n, k in result.items() if n not in conflict}


def _boundaries(ctx: CheckContext) -> None:
    """'At least 50' must become >= 50 (or < 50), never > 50."""
    b = ctx.bundle
    bounds = _requirement_boundaries(ctx)
    if not bounds:
        ctx.skip(A.CODE, "boundaries", "The requirements state no numeric boundaries.")
        return
    wrong = 0
    for path, text in b.repo_files.items():
        if not b.is_source_file(path):
            continue
        tree = pyutil.parse(text)
        if tree is None:
            continue
        consts = pyutil.module_constants(tree)
        changed = b.changed_lines(path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare) or len(node.ops) != 1 or type(node.ops[0]) not in CMP_SYMBOL:
                continue
            if node.lineno not in changed:
                continue
            op = CMP_SYMBOL[type(node.ops[0])]
            left, right = node.left, node.comparators[0]
            value = _resolve(right, consts)
            if value is None:
                value = _resolve(left, consts)
                op = FLIP[op]
            if value is None or round(value, 6) not in bounds:
                continue
            required = bounds[round(value, 6)]
            if _boundary_class(op) != _boundary_class(required):
                wrong += 1
                ctx.flag("boundaries", A.CODE, Q.BUSINESS_FIT, K.HEURISTIC, "high",
                         f"The requirement describes the boundary {value:g} as '{required}', "
                         f"but the code compares with '{op}' - the boundary value is treated the other way.",
                         quote=pyutil.line_of(text, node.lineno), location=f"{path}:{node.lineno}")
    ctx.record("boundaries", A.CODE, Q.BUSINESS_FIT, K.HEURISTIC, wrong == 0,
               f"{wrong} comparison(s) contradict a boundary stated in the requirements.")


TIME_UNITS = {"second": "seconds", "minute": "minutes", "hour": "hours", "day": "days", "week": "weeks"}


def _time_units(ctx: CheckContext) -> None:
    """'15 minutes' in the requirements must not become timedelta(seconds=15) in the code."""
    b = ctx.bundle
    text = b.texts.get("requirements", "") + "\n" + b.texts.get("spec", "")
    stated: dict[float, set[str]] = {}
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(second|minute|hour|day|week)s?\b", text, re.IGNORECASE):
        stated.setdefault(float(m.group(1)), set()).add(TIME_UNITS[m.group(2).lower()])
    if not stated:
        return
    for path in b.changed_files():
        if not path.endswith(".py") or path not in b.repo_files:
            continue
        artifact = A.TESTS if b.is_test_file(path) else A.CODE
        text_py = b.repo_files[path]
        tree = pyutil.parse(text_py)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "timedelta":
                for kw in node.keywords:
                    if isinstance(kw.value, ast.Name) and kw.arg:
                        named = [u for u in TIME_UNITS.values() if u.rstrip("s") in kw.value.id.lower()]
                        if named and kw.arg not in named:
                            ctx.flag("time_units", artifact, Q.BUSINESS_FIT, K.HEURISTIC, "high",
                                     f"A value named '{kw.value.id}' is passed as {kw.arg} - unit mismatch.",
                                     quote=pyutil.line_of(text_py, node.lineno), location=f"{path}:{node.lineno}")
                    value = pyutil.numeric_value(kw.value)
                    if value in stated and kw.arg not in stated[value]:
                        ctx.flag("time_units", artifact, Q.BUSINESS_FIT, K.HEURISTIC, "high",
                                 f"The requirements state {value:g} {'/'.join(sorted(stated[value]))}, "
                                 f"but the code uses {value:g} {kw.arg}.",
                                 quote=pyutil.line_of(text_py, node.lineno), location=f"{path}:{node.lineno}")


def _resolve(node: ast.AST, consts: dict[str, float]) -> float | None:
    v = pyutil.numeric_value(node)
    if v is not None:
        return v
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    if isinstance(node, ast.Attribute):
        return consts.get(node.attr)
    return None


def _traced_source(ctx: CheckContext, path: str, tree: ast.Module, linked: set[str]) -> str:
    text = ctx.bundle.repo_files[path]
    parts = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in linked:
            parts.append(ast.get_source_segment(text, node) or "")
    return "\n".join(parts)


def _unrequested(ctx: CheckContext) -> None:
    """New public functions that no requirement explains: 'no more than was asked for'."""
    b = ctx.bundle
    linked = {t.location.rsplit(":", 1)[-1] for t in ctx.trace if t.artifact == A.CODE and t.confirmed is not False}
    tests_text = "\n".join(t for p, t in b.repo_files.items() if b.is_test_file(p))
    extra = 0
    for path in b.changed_files():
        if not b.is_source_file(path) or path not in b.repo_files:
            continue
        new_tree = pyutil.parse(b.repo_files[path])
        if new_tree is None:
            continue
        old_tree = pyutil.parse((b.base_files or {}).get(path, "")) if b.base_files else None
        old_names = set(pyutil.function_defs(old_tree)) if old_tree else set()
        candidates: list[ast.AST] = []
        for node in new_tree.body:
            candidates.append(node)
            if isinstance(node, ast.ClassDef):
                candidates += [n for n in node.body if isinstance(n, ast.FunctionDef)]
        traced_src = _traced_source(ctx, path, new_tree, linked)
        for node in candidates:
            if not isinstance(node, (ast.FunctionDef, ast.ClassDef)) or node.name.startswith("_"):
                continue
            if node.name in old_names or node.name in linked:
                continue
            is_data_class = isinstance(node, ast.ClassDef) and not any(isinstance(n, ast.FunctionDef) for n in node.body)
            if is_data_class and re.search(rf"\b{node.name}\b", traced_src):
                continue  # a plain data holder used by traced code
            if isinstance(node, ast.ClassDef) and (node.name.endswith(("Error", "Exception"))):
                continue
            extra += 1
            tested = re.search(rf"\b{node.name}\b", tests_text) is not None
            ctx.flag("unrequested", A.CODE, Q.BUSINESS_FIT, K.HEURISTIC, "medium",
                     f"New public {'function' if isinstance(node, ast.FunctionDef) else 'class'} {node.name} cannot be "
                     f"traced to any requirement - possibly behaviour nobody asked for"
                     f"{'' if tested else ' (and it is untested)'}.",
                     quote=pyutil.line_of(b.repo_files[path], node.lineno), location=f"{path}:{node.lineno}")
    ctx.record("unrequested", A.CODE, Q.BUSINESS_FIT, K.HEURISTIC, extra == 0,
               f"{extra} new public definition(s) without a requirement.")
