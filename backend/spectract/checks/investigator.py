"""Bounded Mismatch Investigator agent: writes & executes sandboxed probe tests to falsify subtle spec-code bugs.

Guardrails:
1. Runs ONLY when `execute_code=True`, an LLM is configured, and `settings.probe_enabled=True`.
2. Strictly bounded per target (`max_steps`, `max_probe_runs`) and per MR (`max_tokens`, `max_wall_seconds`).
   Budget exhaustion yields `UNKNOWN` (never emits a speculative finding, never grants TRUST).
3. 6-Stage Anti-False-Positive Probe Gate:
   - Stage 1 (AST Gate): valid syntax, >=1 assert/pytest.raises, valid src imports, no banned IO/network/OS calls.
   - Stage 2 (Sandboxed Head Run): read-only src/, subprocess resource limits, --disable-socket, --timeout=5.
   - Stage 3 (Exception Taxonomy): SyntaxError/ImportError/NameError/TypeError in probe = BROKEN_PROBE (self-repair);
     AssertionError / DID NOT RAISE / crash inside src_dir = FALSIFIED_CANDIDATE.
   - Stage 4 (Determinism Check): failing probe must reproduce identically on a second run.
   - Stage 5 (Differential Base Run): classify base=passed (regression) vs missing_symbol (new feature) vs failed_same.
   - Stage 6 (Independent Spec-Oracle Audit): verifies the probe's assertion faithfully reflects the quoted spec requirement.
"""

from __future__ import annotations

import ast
import json
import re
import time
from dataclasses import dataclass
from typing import Any

from ..config import settings
from ..models import ArtifactType as A
from ..models import EvidenceKind as K
from ..models import Question as Q
from ..runner import TestRun, make_workspace, remove_workspace, run_probe_pytest
from . import pyutil
from .context import CheckContext

PROBE_DIR = "_spectract_probes"

BANNED_MODULES = frozenset({
    "os", "sys", "subprocess", "socket", "urllib", "http", "shutil", "ctypes",
    "multiprocessing", "signal", "pathlib", "io", "tempfile", "importlib",
    "requests", "httpx", "aiohttp", "ftplib", "smtplib", "telnetlib", "webbrowser",
})
BANNED_CALLS = frozenset({"open", "eval", "exec", "compile", "__import__", "input", "breakpoint"})

_HIGH_RISK_SPEC_RE = re.compile(
    r"(?i)\b(at\s+least|at\s+most|more\s+than|less\s+than|capped|cap|maximum|minimum|exceed|after|expire|expires|exactly|"
    r"round|cent|eur|€|%|percent|reject|rejected|error|raise|refuse|twice|only\s+one|single|zero|negative|empty|exclude)\b"
)

_ORACLE_AUDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "valid_oracle": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["valid_oracle", "reason"],
    "additionalProperties": False,
}

_TOOLS: list[dict[str, Any]] = [
    {
        "name": "read_spec",
        "description": "Read business requirements and specification scenarios (optionally filtered by requirement IDs).",
        "parameters": {
            "type": "object",
            "properties": {"req_ids": {"type": "array", "items": {"type": "string"}}},
            "required": [],
        },
    },
    {
        "name": "list_symbols",
        "description": "Return exact AST-extracted import path, classes, dataclass fields, and function signatures for a source file.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "read_code",
        "description": "Read numbered lines (or unified diff) of a changed Python source file.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "run_probe_test",
        "description": (
            "Write and execute a small pytest (or Hypothesis property-based) probe test in an isolated sandbox "
            "to test whether the code violates a requirement. Must contain >=1 assert or pytest.raises."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "test_name": {"type": "string"},
                "code": {"type": "string"},
                "requirement_ids": {"type": "array", "items": {"type": "string"}},
                "style": {"type": "string", "enum": ["unit", "hypothesis"]},
            },
            "required": ["test_name", "code", "requirement_ids", "style"],
        },
    },
    {
        "name": "conclude",
        "description": "Finish investigating this target.",
        "parameters": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["FALSIFIED", "NO_BUG_FOUND", "UNKNOWN"]},
                "summary": {"type": "string"},
                "requirement_ids": {"type": "array", "items": {"type": "string"}},
                "verified_probe_id": {"type": "string"},
            },
            "required": ["status", "summary", "requirement_ids"],
        },
    },
]

_SYSTEM = """You are Spectract's Mismatch Investigator. Your job is to try to FALSIFY suspicious or boundary-sensitive
requirements against the changed Python code by writing a small, concrete pytest (or Hypothesis) probe test.

Rules:
1. Always inspect exact API signatures with `list_symbols` and `read_code` before writing a probe test.
2. Derive expected outputs strictly from the specification (`read_spec`), NEVER by copying buggy logic from the code.
3. Focus on edge cases existing unit tests often miss: fractional currency/decimals (e.g. 15.00 or 55.50 instead of 100.00),
   exact threshold boundaries (e.g. exactly N minutes/items/EUR), off-by-one counts (2 items when max is 1), or missing errors.
4. Keep probe tests self-contained, pure (no os/subprocess/socket/file IO), and deterministic.
   If using Hypothesis, decorate with `@settings(max_examples=50, deadline=500, database=None, derandomize=True)`.
5. If a probe fails with BROKEN_PROBE (ImportError/TypeError/NameError), fix the call signature and retry; do NOT report it as a bug.
6. Call `conclude` with `status="FALSIFIED"` ONLY when `run_probe_test` returns `VERIFIED_FALSIFICATION` with a `verified_probe_id`.
   Otherwise call `conclude` with `"NO_BUG_FOUND"` or `"UNKNOWN"`."""


# --------------------------------------------------------------------------- Target selection
@dataclass
class InvestigationTarget:
    id: str
    path: str
    requirement_ids: list[str]
    reason: str
    priority: int


def select_targets(ctx: CheckContext, limit: int | None = None) -> list[InvestigationTarget]:
    b = ctx.bundle
    max_t = limit if limit is not None else settings.probe_max_targets
    changed_src = [p for p in b.changed_files() if b.is_source_file(p) and p in b.repo_files]
    if not changed_src:
        return []

    targets: list[InvestigationTarget] = []
    seen_keys: set[tuple[str, tuple[str, ...]]] = set()

    def _add(path: str, req_ids: list[str], reason: str, priority: int) -> None:
        key = (path, tuple(sorted(req_ids)))
        if key in seen_keys:
            return
        seen_keys.add(key)
        targets.append(InvestigationTarget(
            id=f"T{len(targets) + 1}", path=path, requirement_ids=sorted(set(req_ids)), reason=reason, priority=priority
        ))

    # Priority 1: LLM business-fit findings on code (turn prose suspicion into executable proof).
    for f in ctx.findings:
        if f.artifact == A.CODE and f.check == "llm_business_fit":
            loc_path = f.location.split(":", 1)[0] if f.location and ":" in f.location else changed_src[0]
            if loc_path not in b.repo_files:
                loc_path = changed_src[0]
            _add(loc_path, f.requirement_ids or [r.id for r in b.requirements if r.kind == "AC"][:3],
                 f"LLM business-fit concern: {f.message}", priority=1)

    # Priority 2: High-risk spec ACs/FRs (boundaries, rounding, counts, expiry, rejections) traced to changed source.
    for req in b.requirements:
        if req.kind not in ("AC", "FR"):
            continue
        if not _HIGH_RISK_SPEC_RE.search(req.text):
            continue
        ids_to_check = [req.id] + ([req.parent] if req.parent else [])
        linked_paths = sorted({
            lk.location.split(":", 1)[0]
            for rid in ids_to_check
            for lk in ctx.links_for(rid, A.CODE)
            if lk.location.split(":", 1)[0] in changed_src
        })
        path = linked_paths[0] if linked_paths else changed_src[0]
        _add(path, [req.id], f"Boundary/calculation requirement {req.id}: {req.text}", priority=2)

    # Priority 3: Changed source files with surviving mutants or remaining ACs.
    mut_ev = next((e for e in ctx.evidence if e.check == "mutation" and e.artifact == A.TESTS), None)
    if mut_ev and mut_ev.metrics.get("survivors"):
        for surv in mut_ev.metrics["survivors"][:3]:
            spath = str(surv).split(":", 1)[0]
            if spath in changed_src:
                _add(spath, [r.id for r in b.requirements if r.kind == "FR"][:3],
                     f"Surviving mutant: {surv}", priority=3)

    if not targets:
        ac_ids = [r.id for r in b.requirements if r.kind in ("AC", "FR")][:3]
        for p in changed_src[:max_t]:
            _add(p, ac_ids, f"Changed source file {p}", priority=4)

    targets.sort(key=lambda t: (t.priority, t.path, t.requirement_ids))
    return targets[:max_t]


# --------------------------------------------------------------------------- Stage 1: Static AST gate
def _src_top_packages(ctx: CheckContext) -> set[str]:
    b = ctx.bundle
    prefix = b.src_dir.strip("/") + "/"
    pkgs: set[str] = set()
    for p in b.repo_files:
        if p.startswith(prefix) and p.endswith(".py"):
            rel = p.removeprefix(prefix)
            pkgs.add(rel.split("/", 1)[0].removesuffix(".py"))
    return pkgs


def validate_probe_ast(code: str, ctx: CheckContext) -> tuple[bool, str]:
    """Stage 1: Verify probe syntax, assertions, safe imports/calls, and project symbols."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return False, f"SyntaxError at line {exc.lineno}: {exc.msg}"

    test_fns = pyutil.test_functions(tree)
    if not test_fns:
        return False, "Probe must define at least one `def test_...` function."

    all_asserts: list[ast.AST] = []
    for fn in test_fns:
        all_asserts.extend(pyutil.asserts_in(fn))
    if not all_asserts:
        return False, "Probe test contains no assertion or pytest.raises block."
    if all(isinstance(a, ast.Assert) and isinstance(a.test, ast.Constant) for a in all_asserts):
        return False, "Probe only contains constant/tautological assertions."

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                if top in BANNED_MODULES:
                    return False, f"Disallowed import `{alias.name}` in probe test."
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".", 1)[0]
            if top in BANNED_MODULES:
                return False, f"Disallowed import from `{node.module}` in probe test."
        elif isinstance(node, ast.Call):
            fn_name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            if fn_name in BANNED_CALLS:
                return False, f"Disallowed call `{fn_name}()` in probe test."

    return True, "ok"


# --------------------------------------------------------------------------- Stage 3: Exception taxonomy
_BROKEN_ERRORS = ("SyntaxError", "IndentationError", "ImportError", "ModuleNotFoundError", "NameError")


def classify_probe_run(run: TestRun, src_dir: str) -> tuple[str, str]:
    """Classify a probe pytest run into PASSED | BROKEN_PROBE | FALSIFIED_CANDIDATE | TIMEOUT."""
    if run.timed_out:
        return "TIMEOUT", "Probe test timed out."
    if run.returncode == 0 and run.all_passed:
        return "PASSED", "Probe passed (code matched this probe)."
    # Pytest exit codes: 0=ok, 1=tests failed, 2=interrupted/usage/collection error, 3=internal, 4=usage, 5=no tests
    if run.returncode in (2, 3, 4, 5) or not run.ok or not run.cases:
        return "BROKEN_PROBE", (run.output or f"pytest exited with code {run.returncode}")[-800:]

    failing = [c for c in run.cases if c.outcome in ("failed", "error")]
    if not failing:
        return "BROKEN_PROBE", "No failing test cases recorded."

    case = failing[0]
    msg = (case.message or "") + "\n" + (run.output or "")

    # Check clear semantic falsification signals first.
    if "AssertionError" in msg or "Failed: DID NOT RAISE" in msg or "assert " in case.message:
        return "FALSIFIED_CANDIDATE", (case.message or run.output)[-800:]

    # Collection/import/name errors are always broken probes.
    if any(err in msg for err in _BROKEN_ERRORS):
        return "BROKEN_PROBE", (case.message or run.output)[-800:]

    # TypeError / AttributeError: broken probe if originating in _spectract_probes/, real bug if inside src_dir.
    if "TypeError" in msg or "AttributeError" in msg:
        lines = [ln for ln in (run.output or "").splitlines() if ".py:" in ln]
        deepest = lines[-1] if lines else ""
        if f"{src_dir.strip('/')}/" in deepest and PROBE_DIR not in deepest:
            return "FALSIFIED_CANDIDATE", (case.message or run.output)[-800:]
        return "BROKEN_PROBE", (case.message or run.output)[-800:]

    # Any other unhandled runtime exception originating inside src_dir is a falsification candidate.
    if f"{src_dir.strip('/')}/" in (run.output or ""):
        return "FALSIFIED_CANDIDATE", (case.message or run.output)[-800:]
    return "BROKEN_PROBE", (case.message or run.output)[-800:]


# --------------------------------------------------------------------------- Tool helpers
def _list_symbols(ctx: CheckContext, path: str) -> str:
    b = ctx.bundle
    text = b.repo_files.get(path)
    if text is None:
        return f"File not found: {path}. Available changed source files: {[p for p in b.changed_files() if b.is_source_file(p)]}"
    tree = pyutil.parse(text)
    if tree is None:
        return f"Could not parse {path}."
    prefix = b.src_dir.strip("/") + "/"
    mod = path.removeprefix(prefix).removesuffix(".py").replace("/", ".")
    lines = [f"Module: {mod} ({path})"]
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(x) for x in node.bases) if node.bases else ""
            lines.append(f"class {node.name}({bases}):  # line {node.lineno}")
            doc = ast.get_docstring(node)
            if doc:
                lines.append(f"  doc: {doc.splitlines()[0]}")
            for item in node.body:
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    ann = ast.unparse(item.annotation)
                    default = f" = {ast.unparse(item.value)}" if item.value is not None else ""
                    lines.append(f"  field {item.target.id}: {ann}{default}")
                elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    sig = ast.unparse(item.args)
                    ret = f" -> {ast.unparse(item.returns)}" if item.returns else ""
                    lines.append(f"  def {item.name}({sig}){ret}  # line {item.lineno}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            sig = ast.unparse(node.args)
            ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
            doc = ast.get_docstring(node)
            lines.append(f"def {node.name}({sig}){ret}  # line {node.lineno}" + (f"  # {doc.splitlines()[0]}" if doc else ""))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            try:
                lines.append(f"const {ast.unparse(node)[:120]}  # line {node.lineno}")
            except Exception:
                pass
    return "\n".join(lines)


def _read_spec(ctx: CheckContext, req_ids: list[str] | None) -> str:
    b = ctx.bundle
    want = set(req_ids or [])
    if want:
        matched = [r for r in b.requirements if r.id in want or r.parent in want or any(x in want for x in r.refs)]
        if matched:
            return "\n".join(f"{r.id} ({r.source}): {r.text}" for r in matched)
    return (
        "=== requirements.md ===\n" + b.texts.get("requirements", "").strip()
        + "\n\n=== spec.md ===\n" + b.texts.get("spec", "").strip()
    )[:4000]


def _read_code(ctx: CheckContext, path: str, start_line: int = 1, end_line: int = 120) -> str:
    text = ctx.bundle.repo_files.get(path)
    if text is None:
        return f"File not found: {path}"
    lines = text.splitlines()
    s = max(1, start_line)
    e = min(len(lines), max(s, end_line))
    return "\n".join(f"{i:4d}: {lines[i - 1]}" for i in range(s, e + 1))


def _oracle_audit(ctx: CheckContext, req_ids: list[str], code: str, failure: str) -> tuple[bool, str]:
    """Stage 6: Independent check confirming the probe's assertion matches the quoted specification."""
    if ctx.llm is None:
        return False, "No LLM available for oracle audit."
    spec_excerpt = _read_spec(ctx, req_ids)
    sys_prompt = (
        "You audit a failing pytest probe test against a software specification. "
        "Decide whether the probe test's inputs obey the specification's preconditions and its assertion "
        "faithfully reflects the stated requirement (valid_oracle=true), OR whether the probe test itself "
        "misread the spec, invented an unstated rule, or asserted the wrong expected value (valid_oracle=false)."
    )
    user = (
        f"Specification requirements ({', '.join(req_ids)}):\n{spec_excerpt}\n\n"
        f"Probe test code:\n```python\n{code}\n```\n\n"
        f"Observed failure:\n{failure}\n"
    )
    try:
        res = ctx.llm.structured(
            sys_prompt, user, _ORACLE_AUDIT_SCHEMA,
            model=ctx.llm.link_model or ctx.llm.check_model,
            purpose="probe_oracle_audit",
            reasoning_effort="low",
        )
        return bool(res.get("valid_oracle")), str(res.get("reason") or "")
    except Exception as exc:
        return False, f"Oracle audit failed: {exc}"


# --------------------------------------------------------------------------- Verified probe execution
@dataclass
class VerifiedProbe:
    probe_id: str
    path: str
    requirement_ids: list[str]
    code: str
    failure_output: str
    base_outcome: str
    oracle_reason: str


def _execute_probe_pipeline(
    ctx: CheckContext,
    probe_id: str,
    target_path: str,
    code: str,
    req_ids: list[str],
    style: str,
) -> tuple[str, dict[str, Any], VerifiedProbe | None]:
    b = ctx.bundle
    known_req_ids = {r.id for r in b.requirements}
    valid_req_ids = [r for r in req_ids if r in known_req_ids]
    if not valid_req_ids:
        return "BROKEN_PROBE", {"status": "BROKEN_PROBE", "error": f"No valid requirement IDs in {req_ids}; valid IDs: {sorted(known_req_ids)[:15]}"}, None

    # Stage 1: AST gate
    ok_ast, ast_msg = validate_probe_ast(code, ctx)
    if not ok_ast:
        return "BROKEN_PROBE", {"status": "BROKEN_PROBE", "stage": 1, "error": ast_msg}, None

    probe_file = f"{PROBE_DIR}/test_{probe_id}.py"

    def _run_on(files: dict[str, str]) -> TestRun:
        work = make_workspace(files, {probe_file: code})
        try:
            return run_probe_pytest(work, probe_file, src_dir=b.src_dir, timeout=settings.probe_timeout)
        finally:
            remove_workspace(work)

    # Stage 2 & 3: Head run + exception classification
    head_run = _run_on(b.repo_files)
    cls, detail = classify_probe_run(head_run, b.src_dir)
    if cls != "FALSIFIED_CANDIDATE":
        return cls, {"status": cls, "stage": 3, "output": detail}, None

    # Stage 4: Determinism check (re-run once)
    rerun = _run_on(b.repo_files)
    cls2, _ = classify_probe_run(rerun, b.src_dir)
    if cls2 != "FALSIFIED_CANDIDATE":
        return "FLAKY", {"status": "FLAKY", "stage": 4, "error": "Probe failure did not reproduce deterministically."}, None

    # Stage 5: Differential base vs head classification
    base_outcome = "no_base"
    if b.base_files is not None:
        base_run = _run_on(b.base_files)
        b_cls, b_detail = classify_probe_run(base_run, b.src_dir)
        if b_cls == "PASSED":
            base_outcome = "passed"  # verified regression!
        elif b_cls == "BROKEN_PROBE":
            base_outcome = "missing_symbol"  # new feature API didn't exist in base
        elif b_cls == "FALSIFIED_CANDIDATE":
            if b_detail.strip() == detail.strip():
                return "UNKNOWN", {
                    "status": "UNKNOWN",
                    "stage": 5,
                    "reason": "Probe failed identically on base and head (pre-existing behavior or wrong oracle).",
                }, None
            base_outcome = "failed_other"

    # Stage 6: Independent Spec-Oracle Audit
    oracle_ok, oracle_reason = _oracle_audit(ctx, valid_req_ids, code, detail)
    if not oracle_ok:
        return "UNKNOWN", {
            "status": "UNKNOWN",
            "stage": 6,
            "reason": f"Oracle audit rejected probe: {oracle_reason}",
        }, None

    verified = VerifiedProbe(
        probe_id=probe_id,
        path=target_path,
        requirement_ids=valid_req_ids,
        code=code,
        failure_output=detail,
        base_outcome=base_outcome,
        oracle_reason=oracle_reason,
    )
    return "VERIFIED_FALSIFICATION", {
        "status": "VERIFIED_FALSIFICATION",
        "verified_probe_id": probe_id,
        "base_outcome": base_outcome,
        "output": detail,
        "oracle_reason": oracle_reason,
    }, verified


# --------------------------------------------------------------------------- Main bounded agent loop
def run_investigator(ctx: CheckContext) -> dict[str, Any]:
    """Run the bounded Mismatch Investigator agent on selected targets."""
    if not settings.probe_enabled:
        ctx.skip(A.CODE, "probe_investigator", "Probe investigator disabled by configuration.")
        return {"ran": False, "verified": 0, "unknown": 0}
    if not ctx.results.get("execute_code", True):
        ctx.skip(A.CODE, "probe_investigator", "Code execution is disabled; probe tests cannot be run.")
        return {"ran": False, "verified": 0, "unknown": 0}
    if ctx.llm is None:
        ctx.skip(A.CODE, "probe_investigator", "No LLM configured: probe investigator did not run.")
        return {"ran": False, "verified": 0, "unknown": 0}

    targets = select_targets(ctx)
    if not targets:
        ctx.skip(A.CODE, "probe_investigator", "No changed Python source files to investigate.")
        return {"ran": False, "verified": 0, "unknown": 0}

    llm = ctx.llm
    started = time.time()
    start_tokens = llm.usage_summary().get("total_tokens", 0)
    verified_all: list[VerifiedProbe] = []
    unknown_count = 0
    probe_counter = 0
    budget_exhausted = False

    def _over_budget() -> bool:
        elapsed = time.time() - started
        spent = llm.usage_summary().get("total_tokens", 0) - start_tokens
        return elapsed >= settings.probe_max_wall_seconds or spent >= settings.probe_max_tokens

    for target in targets:
        if _over_budget():
            budget_exhausted = True
            unknown_count += 1
            break

        commit_comments = ctx.bundle.texts.get("commit_comments", "").strip()
        comments_note = (
            f"\n\nDeveloper commit comments on this merge request:\n{commit_comments}"
            if commit_comments
            else ""
        )
        messages: list[dict[str, Any]] = [{
            "role": "user",
            "content": (
                f"Investigate target {target.id}:\n"
                f"- File: {target.path}\n"
                f"- Requirements: {', '.join(target.requirement_ids)}\n"
                f"- Reason: {target.reason}\n"
                f"Inspect symbols and code first, then write a focused probe test to check for a spec-code mismatch."
                + comments_note
            ),
        }]
        verified_by_id: dict[str, VerifiedProbe] = {}
        probe_runs = 0
        concluded = False

        for _step in range(settings.probe_max_steps):
            if _over_budget():
                budget_exhausted = True
                break
            try:
                step_res = llm.tool_step(
                    _SYSTEM, messages, _TOOLS,
                    model=llm.check_model,
                    reasoning_effort=settings.openai_reasoning_effort,
                    purpose=f"investigator_{target.id}",
                )
            except Exception as exc:
                ctx.skip(A.CODE, "probe_investigator", f"Investigator error on {target.id}: {exc}")
                unknown_count += 1
                concluded = True
                break

            if not step_res.tool_calls:
                break

            messages.append({
                "role": "assistant",
                "content": step_res.text or "",
                "tool_calls": [
                    {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                    for tc in step_res.tool_calls
                ],
            })

            for tc in step_res.tool_calls:
                args = tc.arguments
                if tc.name == "read_spec":
                    out = _read_spec(ctx, args.get("req_ids"))
                elif tc.name == "list_symbols":
                    out = _list_symbols(ctx, str(args.get("path") or target.path))
                elif tc.name == "read_code":
                    out = _read_code(
                        ctx,
                        str(args.get("path") or target.path),
                        int(args.get("start_line") or 1),
                        int(args.get("end_line") or 120),
                    )
                elif tc.name == "run_probe_test":
                    if probe_runs >= settings.probe_max_runs:
                        out = json.dumps({"status": "BUDGET_EXCEEDED", "error": "Max probe runs reached for this target."})
                    else:
                        probe_runs += 1
                        probe_counter += 1
                        pid = f"p{probe_counter}"
                        status, payload, vp = _execute_probe_pipeline(
                            ctx,
                            probe_id=pid,
                            target_path=target.path,
                            code=str(args.get("code") or ""),
                            req_ids=list(args.get("requirement_ids") or target.requirement_ids),
                            style=str(args.get("style") or "unit"),
                        )
                        if vp is not None:
                            verified_by_id[pid] = vp
                        out = json.dumps(payload)
                elif tc.name == "conclude":
                    status = str(args.get("status") or "UNKNOWN")
                    vpid = str(args.get("verified_probe_id") or "")
                    if status == "FALSIFIED" and vpid in verified_by_id:
                        vp = verified_by_id[vpid]
                        verified_all.append(vp)
                        summary = str(args.get("summary") or f"Probe test falsified {', '.join(vp.requirement_ids)} in {vp.path}.")
                        first_fail = next(
                            (ln.strip() for ln in vp.failure_output.splitlines() if "assert" in ln.lower() or "error" in ln.lower() or "did not raise" in ln.lower()),
                            vp.failure_output.splitlines()[0] if vp.failure_output else summary,
                        )
                        ctx.flag(
                            "probe_investigator",
                            A.CODE,
                            Q.BUSINESS_FIT,
                            K.REPRODUCIBLE,
                            "high",
                            summary,
                            quote=first_fail,
                            location=vp.path,
                            requirement_ids=vp.requirement_ids,
                            evidence_type="probe",
                            probe_code=vp.code,
                            probe_output=vp.failure_output,
                        )
                    elif status == "UNKNOWN":
                        unknown_count += 1
                    concluded = True
                    out = json.dumps({"recorded": status})
                else:
                    out = json.dumps({"error": f"Unknown tool: {tc.name}"})

                messages.append({"role": "tool", "tool_call_id": tc.id, "content": out[:4000]})
                if concluded:
                    break

            if concluded:
                break

        # If the agent verified a probe but ran out of steps before calling conclude, still honor the verified proof.
        if not concluded:
            if verified_by_id:
                vp = next(iter(verified_by_id.values()))
                verified_all.append(vp)
                ctx.flag(
                    "probe_investigator",
                    A.CODE,
                    Q.BUSINESS_FIT,
                    K.REPRODUCIBLE,
                    "high",
                    f"Sandboxed probe test falsified {', '.join(vp.requirement_ids)} in {vp.path}.",
                    quote=vp.failure_output.splitlines()[0] if vp.failure_output else vp.path,
                    location=vp.path,
                    requirement_ids=vp.requirement_ids,
                    evidence_type="probe",
                    probe_code=vp.code,
                    probe_output=vp.failure_output,
                )
            else:
                unknown_count += 1

    # Record informational telemetry (K.LLM so it NEVER grants TRUST on its own; verified findings above are K.REPRODUCIBLE).
    ctx.record(
        "probe_investigator",
        A.MERGE_REQUEST,
        Q.BUSINESS_FIT,
        K.LLM,
        len(verified_all) == 0,
        f"Probe investigator: {len(targets)} target(s), {len(verified_all)} verified falsification(s), "
        f"{unknown_count} unknown" + (" (budget reached)." if budget_exhausted else "."),
        targets=len(targets),
        verified=len(verified_all),
        unknown=unknown_count,
        probe_runs=probe_counter,
        budget_exhausted=budget_exhausted,
        model=llm.check_model,
    )
    return {
        "ran": True,
        "targets": len(targets),
        "verified": len(verified_all),
        "unknown": unknown_count,
        "budget_exhausted": budget_exhausted,
    }
