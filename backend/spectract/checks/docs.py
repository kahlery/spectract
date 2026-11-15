"""Documentation: do its statements match the code and the requirements?"""

from __future__ import annotations

import ast
import re

from ..bundle import numbers_in_text
from ..models import ArtifactType as A
from ..models import EvidenceKind as K
from ..models import Question as Q
from . import pyutil
from .business import _requirement_boundaries, requirement_numbers
from .spec import number_comparisons

CODE_REF = re.compile(r"`([A-Za-z_][\w.]*)(\(([^)`]*)\))?`")


def _code_index(ctx) -> tuple[dict[str, list[str] | None], set[float]]:
    """Public names in the source tree -> parameter names (None for classes/constants), plus all numbers."""
    names: dict[str, list[str] | None] = {}
    numbers: set[float] = set()
    b = ctx.bundle
    for path, text in b.repo_files.items():
        if not b.is_source_file(path):
            continue
        tree = pyutil.parse(text)
        if tree is None:
            continue
        numbers |= {u.value for u in pyutil.numbers_in_code(tree)}
        module = path.rsplit("/", 1)[-1].removesuffix(".py")
        names[module] = None
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                params = [a.arg for a in node.args.args + node.args.kwonlyargs if a.arg not in ("self", "cls")]
                names[node.name] = params
            elif isinstance(node, ast.ClassDef):
                names[node.name] = None
                for item in node.body:
                    if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                        names[item.target.id] = None
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    names.setdefault((alias.asname or alias.name).split(".")[0], None)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        names[t.id] = None
    return names, numbers


def run_doc_checks(ctx) -> None:
    b = ctx.bundle
    doc_paths = [p for p in b.repo_files if b.is_doc_file(p)]
    changed_docs = [p for p in b.changed_files() if p in doc_paths]
    changed_src = [p for p in b.changed_files() if b.is_source_file(p)]
    if not doc_paths:
        ctx.skip(A.DOCUMENTATION, "doc_consistency", "The repository has no documentation files.")
        return
    if changed_src and not changed_docs:
        ctx.flag("doc_updated", A.DOCUMENTATION, Q.LONG_TERM, K.REPRODUCIBLE, "medium",
                 "The code changed but no documentation was updated.")
        ctx.record("doc_consistency", A.DOCUMENTATION, Q.BUSINESS_FIT, K.REPRODUCIBLE, False,
                   "Documentation was not updated for this change.")
        return
    names, code_numbers = _code_index(ctx)
    allowed_numbers = requirement_numbers(ctx) | code_numbers
    bounds = _requirement_boundaries(ctx)
    problems = 0
    checked_refs = 0
    for path in changed_docs:
        text = b.repo_files[path]
        lines = b.changed_lines(path)
        in_code_block = False
        for i, line in enumerate(text.splitlines(), start=1):
            if line.strip().startswith("```"):
                in_code_block = not in_code_block
            if i not in lines:
                continue
            loc = f"{path}:{i}"
            for m in CODE_REF.finditer(line):
                ident = m.group(1).split(".")[-1]
                if not (m.group(2) or "_" in ident or ident[:1].isupper() and any(c.islower() for c in ident)):
                    continue
                if ident.isupper() and ident not in names:
                    pass
                checked_refs += 1
                if ident not in names:
                    problems += 1
                    ctx.flag("doc_reference", A.DOCUMENTATION, Q.BUSINESS_FIT, K.REPRODUCIBLE, "high",
                             f"The documentation refers to `{ident}`, which does not exist in the code.",
                             quote=line, location=loc)
                elif m.group(2) and names[ident] is not None:
                    args = [a.strip().split("=")[0].strip() for a in (m.group(3) or "").split(",") if a.strip()]
                    unknown = [a for a in args if a.isidentifier() and a not in names[ident]]  # type: ignore[operator]
                    if unknown or len(args) > len(names[ident] or []):
                        problems += 1
                        ctx.flag("doc_reference", A.DOCUMENTATION, Q.BUSINESS_FIT, K.REPRODUCIBLE, "high",
                                 f"The documented call `{m.group(0).strip('`')}` does not match the signature "
                                 f"{ident}({', '.join(names[ident] or [])}).", quote=line, location=loc)
            if in_code_block:
                continue
            prose = CODE_REF.sub(" ", line)
            for n in numbers_in_text(prose):
                if n in pyutil.TRIVIAL_NUMBERS or n in allowed_numbers:
                    continue
                problems += 1
                ctx.flag("doc_numbers", A.DOCUMENTATION, Q.BUSINESS_FIT, K.HEURISTIC, "high",
                         f"The documentation states {n:g}, which appears neither in the requirements nor in the code.",
                         quote=line, location=loc)
                break
            for n, kind in number_comparisons(prose).items():
                if n in bounds and (bounds[n] in (">=", "<")) != (kind in (">=", "<")):
                    problems += 1
                    ctx.flag("doc_numbers", A.DOCUMENTATION, Q.BUSINESS_FIT, K.HEURISTIC, "high",
                             f"The documentation describes the boundary {n:g} as '{kind}', the requirements as '{bounds[n]}'.",
                             quote=line, location=loc)
                    break
    ctx.record("doc_consistency", A.DOCUMENTATION, Q.BUSINESS_FIT, K.REPRODUCIBLE, problems == 0,
               f"Checked {checked_refs} code reference(s) and the stated values in {len(changed_docs)} changed "
               f"documentation file(s): {problems} mismatch(es).", problems=problems, references=checked_refs)
    ctx.skip(A.DOCUMENTATION, "doc_semantics",
             "Free-text claims without code references or numbers are only checked by the LLM documentation check.")
