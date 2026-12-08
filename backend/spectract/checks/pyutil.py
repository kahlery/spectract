"""Small AST helpers shared by the code and test checks."""

from __future__ import annotations

import ast
from dataclasses import dataclass

TRIVIAL_NUMBERS = {0.0, 1.0, 2.0, -1.0, 100.0, 0.01, 0.5, 10.0 ** -2}


def parse(text: str) -> ast.Module | None:
    try:
        return ast.parse(text)
    except SyntaxError:
        return None


def numeric_value(node: ast.AST) -> float | None:
    """Numbers written as literals, Decimal("1.50") or float("1.5")."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        try:
            return float(node.value)
        except OverflowError:  # integer literals beyond float range (e.g. in SymPy) are no business constants
            return None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = numeric_value(node.operand)
        return -inner if inner is not None else None
    if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        if name in ("Decimal", "float", "int"):
            try:
                return float(str(node.args[0].value))
            except (ValueError, OverflowError):
                return None
    return None


@dataclass
class NumberUse:
    value: float
    line: int


def numbers_in_code(tree: ast.AST, lines: set[int] | None = None) -> list[NumberUse]:
    out: list[NumberUse] = []
    skip: set[int] = set()
    for node in ast.walk(tree):
        # Decimal("0.10") would otherwise be seen twice (call + its string constant is not numeric anyway)
        if isinstance(node, ast.Subscript):
            skip.add(id(node.slice))
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        value = numeric_value(node)
        if value is None or isinstance(node, ast.UnaryOp):
            continue
        line = getattr(node, "lineno", 0)
        if lines is not None and line not in lines:
            continue
        # ignore the inner constant of Decimal(...) - numeric_value handles the call
        out.append(NumberUse(value=round(value, 6), line=line))
    return out


def module_constants(tree: ast.Module) -> dict[str, float]:
    consts: dict[str, float] = {}
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = [t for t in node.targets if isinstance(t, ast.Name)]
            value = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            targets = [node.target]
            value = node.value
        else:
            continue
        v = numeric_value(value)
        if v is not None:
            for t in targets:
                consts[t.id] = v
    return consts


def test_functions(tree: ast.Module) -> list[ast.FunctionDef]:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            out.append(node)  # type: ignore[arg-type]
    return out


def asserts_in(fn: ast.AST) -> list[ast.AST]:
    """assert statements, pytest.raises blocks and unittest-style self.assert* calls."""
    found: list[ast.AST] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Assert):
            found.append(node)
        elif isinstance(node, ast.With):
            for item in node.items:
                call = item.context_expr
                if isinstance(call, ast.Call) and getattr(call.func, "attr", "") in ("raises", "warns"):
                    found.append(node)
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "").startswith("assert"):
            found.append(node)
    return found


def function_defs(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out[node.name] = node
    return out  # type: ignore[return-value]


def line_of(text: str, line: int) -> str:
    lines = text.splitlines()
    return lines[line - 1] if 0 < line <= len(lines) else ""
