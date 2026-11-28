"""Hybrid Change Impact Radius: combines dynamic per-test coverage with static AST dependency & caller graphs."""

from __future__ import annotations

import ast
import re
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .bundle import Bundle, numbers_in_text
from .checks import pyutil
from .models import (
    ArtifactType as A,
    ChangedSymbol,
    EvidenceKind,
    ImpactedTest,
    ImpactRadius,
    TraceLink,
    UndeclaredImpact,
)
from .runner import TestRun

_REQ_IN_REGRESSION = re.compile(r"\b(R-\d+|BR-\d+|REQ-\d+)\b")
_NEGATION_RE = re.compile(
    r"(?i)\b(is\s+unchanged|remains?\s+unchanged|unchanged|untouched|must\s+not\s+change|do\s+not\s+(?:modify|change|touch)|not\s+modified)\b"
)
_REGRESSION_PREFIX = "_spectract_regression/"


# --------------------------------------------------------------------------- AST symbol spans
@dataclass
class _SymDef:
    name: str  # e.g. "shipping", "Order", "Order.total", "MAX_DISCOUNT"
    short_name: str
    kind: str  # function | method | class | constant
    start: int
    end: int
    exec_lines: set[int] = field(default_factory=set)


def _symbol_defs(tree: ast.Module) -> list[_SymDef]:
    defs: list[_SymDef] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end = node.end_lineno or node.lineno
            exec_lines = {getattr(n, "lineno", 0) for n in ast.walk(node) if getattr(n, "lineno", 0) > node.lineno}
            defs.append(_SymDef(node.name, node.name, "function", node.lineno, end, exec_lines))
        elif isinstance(node, ast.ClassDef):
            end = node.end_lineno or node.lineno
            defs.append(_SymDef(node.name, node.name, "class", node.lineno, end, set(range(node.lineno, end + 1))))
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    m_end = item.end_lineno or item.lineno
                    m_exec = {getattr(n, "lineno", 0) for n in ast.walk(item) if getattr(n, "lineno", 0) > item.lineno}
                    defs.append(_SymDef(f"{node.name}.{item.name}", item.name, "method", item.lineno, m_end, m_exec))
        elif isinstance(node, ast.Assign):
            end = node.end_lineno or node.lineno
            for t in node.targets:
                if isinstance(t, ast.Name):
                    defs.append(_SymDef(t.id, t.id, "constant", node.lineno, end, set(range(node.lineno, end + 1))))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            end = node.end_lineno or node.lineno
            defs.append(_SymDef(node.target.id, node.target.id, "constant", node.lineno, end, set(range(node.lineno, end + 1))))
    return defs


def _enclosing_symbol(defs: list[_SymDef], line: int) -> _SymDef | None:
    # Prefer the narrowest span (method over enclosing class).
    matches = [d for d in defs if d.start <= line <= d.end]
    if not matches:
        return None
    return min(matches, key=lambda d: (d.end - d.start, 0 if d.kind == "method" else 1))


# --------------------------------------------------------------------------- Declaredness
def _mentioned_positively(text: str, name: str) -> bool:
    """True if `name` appears in prose/backticks without an explicit negation like 'shipping is unchanged'."""
    if not text or len(name) < 3:
        return False
    pat = re.compile(rf"(?<![\w]){re.escape(name)}(?![\w])")
    for line in text.splitlines():
        if not pat.search(line):
            continue
        if _NEGATION_RE.search(line):
            # Check whether the negation is in the same sentence/clause as the symbol.
            for clause in re.split(r"[.;]", line):
                if pat.search(clause) and not _NEGATION_RE.search(clause):
                    return True
            continue
        return True
    return False


def _trace_matches_symbol(link: TraceLink, path: str, sym: str) -> bool:
    if link.artifact != A.CODE or link.confirmed is False:
        return False
    if not link.location.startswith(f"{path}:"):
        return False
    tail = link.location.rsplit(":", 1)[-1]
    short = sym.rsplit(".", 1)[-1]
    return tail == sym or tail == short


def _mark_declared(
    sym: ChangedSymbol,
    bundle: Bundle,
    trace: list[TraceLink],
    existed_in_base: bool,
) -> None:
    via: list[str] = []
    for lk in trace:
        if _trace_matches_symbol(lk, sym.path, sym.symbol):
            if lk.method in ("explicit", "llm") or (lk.method == "embedding" and not existed_in_base):
                via.append(lk.requirement_id)

    in_scope = bundle.in_scope(sym.path)
    short = sym.symbol.rsplit(".", 1)[-1]
    if in_scope and sym.kind not in ("module", "config"):
        for doc_key, label in (("spec", "spec.md"), ("plan", "plan.md"), ("tasks", "tasks.md")):
            if _mentioned_positively(bundle.texts.get(doc_key, ""), short):
                via.append(f"{label}:{short}")

    if in_scope and sym.kind == "constant":
        req_nums = numbers_in_text(bundle.texts.get("requirements", "")) | numbers_in_text(bundle.texts.get("spec", ""))
        tree = pyutil.parse(bundle.repo_files.get(sym.path, ""))
        if tree is not None:
            val = pyutil.module_constants(tree).get(short)
            if val is not None and val in req_nums:
                via.append(f"requirement_value:{val:g}")

    # Deduplicate while preserving order.
    deduped = list(dict.fromkeys(via))
    sym.declared_via = deduped
    sym.declared = bool(deduped)


# --------------------------------------------------------------------------- Step A: Changed symbols
def extract_changed_symbols(
    bundle: Bundle, trace: list[TraceLink]
) -> tuple[list[ChangedSymbol], set[tuple[str, str]], dict[tuple[str, str], _SymDef]]:
    """Return (changed_symbols, pre_existing_symbol_keys, head_sym_index)."""
    out: list[ChangedSymbol] = []
    existed_keys: set[tuple[str, str]] = set()
    head_sym_index: dict[tuple[str, str], _SymDef] = {}

    for path in bundle.changed_files():
        diff = bundle.file_diff(path)
        if bundle.is_config_file(path):
            declared_cfg = (bool(bundle.scope_patterns()) and bundle.in_scope(path)) or any(
                path in bundle.texts.get(k, "") or Path(path).name in bundle.texts.get(k, "")
                for k in ("spec", "plan", "tasks")
            )
            cs = ChangedSymbol(
                path=path,
                symbol="<config>",
                kind="config",
                added_lines=sorted(diff.added_lines),
                removed_lines=sorted(diff.removed_lines),
                declared=declared_cfg,
                declared_via=[f"scope:{path}"] if declared_cfg else [],
            )
            out.append(cs)
            if diff.status != "added":
                existed_keys.add((path, "<config>"))
            continue

        if not bundle.is_source_file(path):
            continue

        head_text = bundle.repo_files.get(path)
        base_text = (bundle.base_files or {}).get(path) if bundle.base_files is not None else None
        head_tree = pyutil.parse(head_text) if head_text is not None else None
        base_tree = pyutil.parse(base_text) if base_text is not None else None
        head_defs = _symbol_defs(head_tree) if head_tree is not None else []
        base_defs = _symbol_defs(base_tree) if base_tree is not None else []
        base_by_name = {d.name: d for d in base_defs}
        head_by_name = {d.name: d for d in head_defs}
        for d in head_defs:
            head_sym_index[(path, d.name)] = d

        # Map added & anchor lines to enclosing head symbols.
        by_sym: dict[str, ChangedSymbol] = {}
        for ln in sorted(diff.added_lines | diff.anchor_lines):
            enc = _enclosing_symbol(head_defs, ln)
            sym_name = enc.name if enc else "<module>"
            kind = enc.kind if enc else "module"
            cs = by_sym.get(sym_name)
            if cs is None:
                cs = ChangedSymbol(path=path, symbol=sym_name, kind=kind)  # type: ignore[arg-type]
                by_sym[sym_name] = cs
            if ln in diff.added_lines:
                cs.added_lines.append(ln)

        # Map removed base lines to enclosing base symbols (including deleted symbols).
        for ln in sorted(diff.removed_lines):
            enc = _enclosing_symbol(base_defs, ln)
            sym_name = enc.name if enc else "<module>"
            if sym_name in head_by_name:
                cs = by_sym.get(sym_name)
                if cs is None:
                    h = head_by_name[sym_name]
                    cs = ChangedSymbol(path=path, symbol=sym_name, kind=h.kind)  # type: ignore[arg-type]
                    by_sym[sym_name] = cs
                cs.removed_lines.append(ln)
            elif sym_name != "<module>":
                cs = by_sym.get(sym_name)
                if cs is None:
                    cs = ChangedSymbol(path=path, symbol=sym_name, kind="deleted_symbol")
                    by_sym[sym_name] = cs
                cs.removed_lines.append(ln)

        # Ignore pure module-level import/blank edits when real symbols were already captured in the file.
        if "<module>" in by_sym and len(by_sym) > 1 and not by_sym["<module>"].removed_lines:
            del by_sym["<module>"]

        for sym_name, cs in sorted(by_sym.items()):
            existed = sym_name in base_by_name or cs.kind == "deleted_symbol"
            if existed:
                existed_keys.add((path, sym_name))
            _mark_declared(cs, bundle, trace, existed_in_base=existed)
            out.append(cs)

    return out, existed_keys, head_sym_index


# --------------------------------------------------------------------------- Step B: Static AST graph
@dataclass
class StaticGraph:
    module_importers: dict[str, set[str]]  # target_path -> {importing_file_paths}
    symbol_callers: dict[tuple[str, str], set[tuple[str, str, int]]]  # (path, sym) -> {(caller_path, caller_sym, line)}
    config_consumers: dict[str, set[tuple[str, str]]]  # config_path -> {(consumer_path, consumer_sym)}
    all_test_funcs: dict[tuple[str, str], _SymDef]  # (file_path, test_fn_name) -> _SymDef


def _module_path_map(files: dict[str, str], src_dir: str) -> dict[str, str]:
    """Map Python dotted module names (e.g. 'shopcore.pricing') -> repo-relative file path."""
    mod_map: dict[str, str] = {}
    prefix = src_dir.strip("/") + "/"
    for path in files:
        if not path.endswith(".py"):
            continue
        for candidate in (path.removeprefix(prefix) if path.startswith(prefix) else None, path):
            if not candidate:
                continue
            mod = candidate.removesuffix(".py")
            if mod.endswith("/__init__"):
                mod = mod[: -len("/__init__")]
            dotted = mod.replace("/", ".")
            if dotted:
                mod_map[dotted] = path
    return mod_map


def _resolve_relative_module(current_path: str, src_dir: str, level: int, module: str | None) -> str | None:
    prefix = src_dir.strip("/") + "/"
    rel = current_path.removeprefix(prefix) if current_path.startswith(prefix) else current_path
    parts = rel.removesuffix(".py").split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    else:
        parts = parts[:-1]
    up = level - 1
    if up > len(parts):
        return None
    base = parts[: len(parts) - up] if up else parts
    if module:
        base = base + module.split(".")
    return ".".join(base) if base else None


def build_static_graph(bundle: Bundle) -> StaticGraph:
    all_files: dict[str, str] = dict(bundle.repo_files)
    for rel, text in bundle.regression_files.items():
        all_files[f"regression/{rel}"] = text

    mod_map = _module_path_map(all_files, bundle.src_dir)
    importers: dict[str, set[str]] = {}
    symbol_callers: dict[tuple[str, str], set[tuple[str, str, int]]] = {}
    config_consumers: dict[str, set[tuple[str, str]]] = {}
    all_test_funcs: dict[tuple[str, str], _SymDef] = {}

    # Collect defined symbols per Python file for intra-file resolution.
    file_defs: dict[str, dict[str, _SymDef]] = {}
    trees: dict[str, ast.Module] = {}
    for path, text in all_files.items():
        if not path.endswith(".py"):
            continue
        tree = pyutil.parse(text)
        if tree is None:
            continue
        trees[path] = tree
        defs = _symbol_defs(tree)
        file_defs[path] = {d.name: d for d in defs}
        is_reg = path.startswith("regression/")
        if is_reg or bundle.is_test_file(path):
            for d in defs:
                if d.kind in ("function", "method") and d.short_name.startswith("test"):
                    all_test_funcs[(path, d.short_name)] = d

    changed_configs = [p for p in bundle.changed_files() if bundle.is_config_file(p)]

    for path, tree in trees.items():
        # 1. Resolve imports for this file: local_alias -> (target_path, target_symbol_or_None)
        imported_symbols: dict[str, tuple[str, str | None]] = {}
        imported_modules: dict[str, str] = {}

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    target = mod_map.get(alias.name)
                    if target:
                        importers.setdefault(target, set()).add(path)
                        local = alias.asname or alias.name.split(".")[0]
                        imported_modules[local] = target
            elif isinstance(node, ast.ImportFrom):
                mod_name = (
                    _resolve_relative_module(path, bundle.src_dir, node.level, node.module)
                    if node.level > 0
                    else node.module
                )
                if not mod_name:
                    continue
                target_mod = mod_map.get(mod_name)
                if target_mod:
                    importers.setdefault(target_mod, set()).add(path)
                for alias in node.names:
                    if alias.name == "*":
                        if target_mod:
                            for sym in file_defs.get(target_mod, {}):
                                imported_symbols[sym] = (target_mod, sym)
                        continue
                    local = alias.asname or alias.name
                    sub_mod = mod_map.get(f"{mod_name}.{alias.name}")
                    if sub_mod:
                        importers.setdefault(sub_mod, set()).add(path)
                        imported_modules[local] = sub_mod
                    elif target_mod:
                        imported_symbols[local] = (target_mod, alias.name)

        # 2. Walk every scope (top-level functions, methods, classes, module) for references.
        own_defs = list(file_defs.get(path, {}).values())

        def _record_ref(target: tuple[str, str], caller_sym: str, line: int, _path: str = path) -> None:
            if target == (_path, caller_sym):
                return
            symbol_callers.setdefault(target, set()).add((_path, caller_sym, line))

        for node in ast.walk(tree):
            line = getattr(node, "lineno", 0)
            if not line:
                continue
            enc = _enclosing_symbol(own_defs, line)
            caller_sym = enc.name if enc else "<module>"

            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                if node.id in imported_symbols:
                    t_path, t_sym = imported_symbols[node.id]
                    if t_sym:
                        _record_ref((t_path, t_sym), caller_sym, line)
                elif node.id in file_defs.get(path, {}):
                    _record_ref((path, node.id), caller_sym, line)
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                if isinstance(node.value, ast.Name) and node.value.id in imported_modules:
                    _record_ref((imported_modules[node.value.id], node.attr), caller_sym, line)
                else:
                    # Method call on an object (e.g. inv.available()): match any Class.method with that name in repo.
                    for t_path, defs_map in file_defs.items():
                        for full_name, d in defs_map.items():
                            if d.kind == "method" and d.short_name == node.attr:
                                _record_ref((t_path, full_name), caller_sym, line)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and changed_configs:
                for cfg in changed_configs:
                    if cfg in node.value or Path(cfg).name in node.value:
                        config_consumers.setdefault(cfg, set()).add((path, caller_sym))

    return StaticGraph(
        module_importers=importers,
        symbol_callers=symbol_callers,
        config_consumers=config_consumers,
        all_test_funcs=all_test_funcs,
    )


def _transitive_downstream_modules(graph: StaticGraph, seed_paths: set[str]) -> list[str]:
    visited: set[str] = set()
    q = deque(seed_paths)
    while q:
        cur = q.popleft()
        for nxt in graph.module_importers.get(cur, ()):
            if nxt not in visited and nxt not in seed_paths:
                visited.add(nxt)
                q.append(nxt)
    return sorted(visited)


def _transitive_callers(
    graph: StaticGraph,
    seed: tuple[str, str],
    max_depth: int = 4,
) -> set[tuple[str, str, int]]:
    """Return {(caller_path, caller_sym, ref_line)} transitively referencing `seed`."""
    out: set[tuple[str, str, int]] = set()
    visited_syms: set[tuple[str, str]] = {seed}
    q: deque[tuple[tuple[str, str], int]] = deque([(seed, 0)])
    while q:
        cur, depth = q.popleft()
        if depth >= max_depth:
            continue
        for c_path, c_sym, line in graph.symbol_callers.get(cur, ()):
            out.add((c_path, c_sym, line))
            if (c_path, c_sym) not in visited_syms:
                visited_syms.add((c_path, c_sym))
                q.append(((c_path, c_sym), depth + 1))
    return out


# --------------------------------------------------------------------------- Step C & D: Hybrid fusion
def _parse_context(raw: str) -> tuple[str, str, str, str]:
    """Parse 'tests/test_x.py::TestA::test_foo[1]|run' -> (nodeid, file, base_name, phase)."""
    if "|" in raw:
        nodeid, phase = raw.rsplit("|", 1)
    else:
        nodeid, phase = raw, "run"
    parts = nodeid.split("::")
    file_path = parts[0]
    raw_name = parts[-1] if len(parts) > 1 else nodeid
    base_name = raw_name.split("[", 1)[0]
    return nodeid, file_path, base_name, phase


def _regression_reqs_for_test(bundle: Bundle, file_path: str, test_name: str) -> list[str]:
    """Extract earlier requirement IDs (R-n / BR-n / REQ-n) from the test function first, else the file."""
    rel = file_path.removeprefix("regression/").removeprefix(_REGRESSION_PREFIX)
    src = bundle.regression_files.get(rel, "")
    if not src:
        return []
    tree = pyutil.parse(src)
    if tree is not None:
        for fn in pyutil.test_functions(tree):
            if fn.name == test_name:
                seg = ast.get_source_segment(src, fn) or ""
                ids = sorted(set(_REQ_IN_REGRESSION.findall(seg)))
                if ids:
                    return ids
    return sorted(set(_REQ_IN_REGRESSION.findall(src)))


def _repo_reqs_for_test(trace: list[TraceLink], file_path: str, test_name: str) -> list[str]:
    ids: set[str] = set()
    for lk in trace:
        if lk.artifact != A.TESTS or lk.confirmed is False:
            continue
        if lk.location.startswith(f"{file_path}:") and lk.location.rsplit(":", 1)[-1] == test_name:
            ids.add(lk.requirement_id)
    return sorted(ids)


def _is_test_modified(bundle: Bundle, file_path: str, test_name: str, graph: StaticGraph) -> bool:
    if file_path.startswith("regression/"):
        return False
    if file_path not in bundle.changed_files():
        return False
    changed = bundle.changed_lines(file_path)
    d = graph.all_test_funcs.get((file_path, test_name))
    if d is None:
        return True
    return bool(set(range(d.start, d.end + 1)) & changed)


def compute_impact_radius(
    bundle: Bundle,
    trace: list[TraceLink],
    repo_run: TestRun | None = None,
    regression_run: TestRun | None = None,
) -> ImpactRadius:
    has_dynamic = bool(
        (repo_run is not None and repo_run.line_contexts)
        or (regression_run is not None and regression_run.line_contexts)
    )
    mode = "hybrid" if has_dynamic else "static"
    blind_spots: list[str] = []
    if bundle.base_files is None:
        blind_spots.append("base/ missing: diff treated all repository lines as changed.")

    changed_symbols, existed_keys, head_sym_index = extract_changed_symbols(bundle, trace)
    graph = build_static_graph(bundle)

    seed_source_paths = {cs.path for cs in changed_symbols if bundle.is_source_file(cs.path)}
    downstream_modules = _transitive_downstream_modules(graph, seed_source_paths)

    # Track impacted tests keyed by (source, canonical_nodeid).
    test_map: dict[tuple[str, str], ImpactedTest] = {}
    # Also track per changed symbol -> impacted tests (with detection mode).
    sym_tests: dict[tuple[str, str], list[ImpactedTest]] = {}

    def _upsert_test(
        source: str,
        nodeid: str,
        file_path: str,
        test_name: str,
        detection: str,
        phase: str | None,
        sym_key: tuple[str, str],
    ) -> ImpactedTest:
        norm_file = file_path.replace(_REGRESSION_PREFIX, "regression/")
        norm_nodeid = nodeid.replace(_REGRESSION_PREFIX, "regression/")
        key = (source, norm_nodeid)
        item = test_map.get(key)
        if item is None:
            req_ids = (
                _regression_reqs_for_test(bundle, norm_file, test_name)
                if source == "regression"
                else _repo_reqs_for_test(trace, norm_file, test_name)
            )
            item = ImpactedTest(
                nodeid=norm_nodeid,
                file=norm_file,
                name=test_name,
                source=source,  # type: ignore[arg-type]
                detection=detection,  # type: ignore[arg-type]
                phases=[phase] if phase else [],
                is_new_or_modified=_is_test_modified(bundle, norm_file, test_name, graph),
                requirement_ids=req_ids,
                covered_symbols=[f"{sym_key[0]}:{sym_key[1]}"],
            )
            test_map[key] = item
        else:
            if item.detection != detection:
                item.detection = "both"
            if phase and phase not in item.phases:
                item.phases.append(phase)
            sym_label = f"{sym_key[0]}:{sym_key[1]}"
            if sym_label not in item.covered_symbols:
                item.covered_symbols.append(sym_label)
        bucket = sym_tests.setdefault(sym_key, [])
        if item not in bucket:
            bucket.append(item)
        return item

    # 1. Dynamic + static mapping per changed symbol.
    for cs in changed_symbols:
        sym_key = (cs.path, cs.symbol)
        if cs.kind == "config":
            blind_spots.append(f"Changed config file {cs.path} cannot be traced dynamically by coverage.")
            for c_path, c_sym in sorted(graph.config_consumers.get(cs.path, ())):
                if c_path.startswith("regression/") or bundle.is_test_file(c_path):
                    src_kind = "regression" if c_path.startswith("regression/") else "repo"
                    short = c_sym.rsplit(".", 1)[-1]
                    _upsert_test(src_kind, f"{c_path}::{c_sym}", c_path, short, "static", None, sym_key)
                else:
                    for tc_path, tc_sym, _ in _transitive_callers(graph, (c_path, c_sym)):
                        if tc_path.startswith("regression/") or bundle.is_test_file(tc_path):
                            src_kind = "regression" if tc_path.startswith("regression/") else "repo"
                            short = tc_sym.rsplit(".", 1)[-1]
                            _upsert_test(src_kind, f"{tc_path}::{tc_sym}", tc_path, short, "static", None, sym_key)
            continue

        # Static transitive callers (handles constants, dataclass fields, deleted symbols, unexecuted branches, static mode).
        callers = _transitive_callers(graph, sym_key)
        for c_path, c_sym, _ in callers:
            if c_path.startswith("regression/") or bundle.is_test_file(c_path):
                src_kind = "regression" if c_path.startswith("regression/") else "repo"
                short = c_sym.rsplit(".", 1)[-1]
                if short.startswith("test"):
                    _upsert_test(src_kind, f"{c_path}::{c_sym}", c_path, short, "static", None, sym_key)

        # Dynamic per-test contexts on changed lines (and consumer lines for import-time constants/classes).
        target_lines_by_file: dict[str, set[int]] = {}
        if cs.added_lines:
            target_lines_by_file[cs.path] = set(cs.added_lines)
        elif cs.removed_lines and sym_key in head_sym_index:
            # Pure deletion inside an existing symbol: inspect covering tests of the surviving symbol body.
            target_lines_by_file[cs.path] = set(head_sym_index[sym_key].exec_lines)

        if cs.kind in ("constant", "class"):
            # Import-time lines run in empty context ""; bridge to direct consumer lines in source files.
            for c_path, _c_sym, ref_line in graph.symbol_callers.get(sym_key, ()):
                if bundle.is_source_file(c_path):
                    target_lines_by_file.setdefault(c_path, set()).add(ref_line)

        dynamic_hits = 0
        for run, src_kind in ((repo_run, "repo"), (regression_run, "regression")):
            if run is None or not run.line_contexts:
                continue
            for t_path, lines in target_lines_by_file.items():
                file_ctx = run.line_contexts.get(t_path, {})
                for ln in lines:
                    for raw_ctx in file_ctx.get(ln, ()):
                        nodeid, fpath, base_name, phase = _parse_context(raw_ctx)
                        _upsert_test(src_kind, nodeid, fpath, base_name, "dynamic", phase, sym_key)
                        dynamic_hits += 1

        if mode == "hybrid" and dynamic_hits == 0 and cs.kind not in ("deleted_symbol", "module"):
            blind_spots.append(f"Changed symbol {cs.path}:{cs.symbol} was executed by 0 tests.")

    # 2. Build earlier-requirement impact sets and undeclared impacts.
    impacted_earlier: set[str] = set()
    declared_earlier: set[str] = set()
    undeclared_impacts: list[UndeclaredImpact] = []

    for cs in changed_symbols:
        sym_key = (cs.path, cs.symbol)
        hits = sym_tests.get(sym_key, [])
        reg_hits = [t for t in hits if t.source == "regression"]
        existing_repo_hits = [t for t in hits if t.source == "repo" and not t.is_new_or_modified]
        earlier_reqs = sorted({r for t in reg_hits for r in t.requirement_ids})
        impacted_earlier.update(earlier_reqs)
        if cs.declared:
            declared_earlier.update(earlier_reqs)
            continue

        # Undeclared symbol analysis.
        if cs.kind == "config":
            consumers = graph.config_consumers.get(cs.path, set())
            if consumers or hits:
                undeclared_impacts.append(
                    UndeclaredImpact(
                        path=cs.path,
                        symbol=cs.symbol,
                        reason="changed_config_with_consumers",
                        evidence_kind=EvidenceKind.HEURISTIC,
                        impacted_tests=sorted(t.nodeid for t in hits),
                        impacted_requirements=earlier_reqs,
                        downstream_modules=sorted({p for p, _ in consumers}),
                    )
                )
            continue

        if cs.kind == "deleted_symbol":
            refs = graph.symbol_callers.get(sym_key, set())
            if refs:
                undeclared_impacts.append(
                    UndeclaredImpact(
                        path=cs.path,
                        symbol=cs.symbol,
                        reason="deleted_symbol_still_referenced",
                        evidence_kind=EvidenceKind.REPRODUCIBLE,
                        impacted_tests=sorted(t.nodeid for t in hits),
                        impacted_requirements=earlier_reqs,
                        downstream_modules=sorted({p for p, _, _ in refs}),
                    )
                )
            continue

        existed = sym_key in existed_keys
        out_of_scope = bool(bundle.scope_patterns()) and not bundle.in_scope(cs.path)
        # Skip brand-new in-scope private/helper functions whose only coverage is inherited from a declared caller.
        if not existed and not out_of_scope:
            direct_callers = graph.symbol_callers.get(sym_key, set())
            declared_keys = {(c.path, c.symbol) for c in changed_symbols if c.declared}
            if direct_callers and all((p, s) in declared_keys for p, s, _ in direct_callers if bundle.is_source_file(p)):
                continue

        if bundle.base_files is None:
            # Without a diff baseline we cannot distinguish existing vs newly added symbols/tests.
            continue

        if reg_hits and (existed or out_of_scope):
            is_dyn = any(t.detection in ("dynamic", "both") for t in reg_hits)
            undeclared_impacts.append(
                UndeclaredImpact(
                    path=cs.path,
                    symbol=cs.symbol,
                    reason="untraced_symbol_hits_earlier_requirement",
                    evidence_kind=EvidenceKind.REPRODUCIBLE if is_dyn else EvidenceKind.HEURISTIC,
                    impacted_tests=sorted(t.nodeid for t in reg_hits),
                    impacted_requirements=earlier_reqs,
                    downstream_modules=_transitive_downstream_modules(graph, {cs.path}),
                )
            )
        elif existing_repo_hits and (existed or out_of_scope):
            is_dyn = any(t.detection in ("dynamic", "both") for t in existing_repo_hits)
            undeclared_impacts.append(
                UndeclaredImpact(
                    path=cs.path,
                    symbol=cs.symbol,
                    reason="untraced_symbol_hits_existing_tests",
                    evidence_kind=EvidenceKind.REPRODUCIBLE if is_dyn else EvidenceKind.HEURISTIC,
                    impacted_tests=sorted(t.nodeid for t in existing_repo_hits),
                    impacted_requirements=[],
                    downstream_modules=_transitive_downstream_modules(graph, {cs.path}),
                )
            )

    # 3. Prioritize recommended_tests ("which tests to run").
    all_impacted = sorted(
        test_map.values(),
        key=lambda t: (
            0 if t.source == "regression" else 1,
            0 if t.detection in ("dynamic", "both") else 1,
            1 if t.is_new_or_modified else 0,
            t.nodeid,
        ),
    )
    recommended = [t.nodeid for t in all_impacted]

    return ImpactRadius(
        mode=mode,  # type: ignore[arg-type]
        changed_symbols=changed_symbols,
        impacted_tests=all_impacted,
        recommended_tests=recommended,
        downstream_modules=downstream_modules,
        impacted_earlier_requirements=sorted(impacted_earlier),
        declared_earlier_requirements=sorted(declared_earlier),
        undeclared_impacts=undeclared_impacts,
        blind_spots=blind_spots,
    )
