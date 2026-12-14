"""The check pipeline as an explicit LangGraph graph (ingest -> link -> checks -> LLM checks -> report).

The graph only produces the profile-independent CheckReport; `decision.decide` applies a profile afterwards,
so switching profiles never re-runs the checks.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Callable, TypedDict

from .bundle import Bundle, load_bundle
from .checks.antipatterns import run_antipattern_checks
from .checks.business import run_business_checks
from .checks.context import CheckContext
from .checks.docs import run_doc_checks
from .checks.impact import run_impact_checks
from .checks.investigator import run_investigator
from .checks.llm_checks import run_llm_checks
from .checks.mutation import run_mutation
from .checks.spec import run_spec_checks
from .checks.static import run_static
from .checks.swebench_exec import DockerLimits, run_mutation_docker, run_tests_docker, uses_docker
from .checks.tests_run import run_tests
from .config import settings
from .linking import build_trace
from .llm import get_llm
from .models import CheckReport

PIPELINE_VERSION = "1"


class State(TypedDict, total=False):
    ctx: CheckContext
    timings: dict[str, float]
    llm_ran: bool


def _timed(name: str, fn: Callable[[State], Any]) -> Callable[[State], State]:
    def node(state: State) -> State:
        start = time.time()
        out = fn(state) or {}
        timings = dict(state.get("timings", {}))
        timings[name] = round(time.time() - start, 3)
        return {**out, "timings": timings}

    node.__name__ = name
    return node


def _link(state: State):
    ctx = state["ctx"]
    ctx.trace = build_trace(ctx.bundle, ctx.llm)


def _spec(state: State):
    run_spec_checks(state["ctx"])


NO_EXEC = "No code from the merge request is run on this server; the evidence is static and AI-based."


def _tests(state: State):
    ctx = state["ctx"]
    if not ctx.results.get("execute_code", True):
        from .models import ArtifactType as A

        for artifact, check in ((A.TEST_RESULTS, "test_rerun"), (A.CODE, "coverage"), (A.CODE, "regression")):
            ctx.skip(artifact, check, NO_EXEC)
        return
    if uses_docker(ctx.bundle):
        run_tests_docker(ctx)  # SWE-bench bundle: tests run in the official instance image
        return
    run_tests(ctx)


def _impact(state: State):
    run_impact_checks(state["ctx"])


def _mutation(state: State):
    ctx = state["ctx"]
    if not ctx.results.get("execute_code", True):
        from .models import ArtifactType as A

        ctx.skip(A.TESTS, "mutation", NO_EXEC)
        return
    if uses_docker(ctx.bundle):
        run_mutation_docker(ctx)
        return
    run_mutation(ctx)


def _static(state: State):
    run_static(state["ctx"])


def _business(state: State):
    run_business_checks(state["ctx"])


def _antipatterns(state: State):
    run_antipattern_checks(state["ctx"])


def _docs(state: State):
    run_doc_checks(state["ctx"])


def _llm(state: State):
    return {"llm_ran": run_llm_checks(state["ctx"])}


def _investigate(state: State):
    run_investigator(state["ctx"])


STEPS: list[tuple[str, Callable]] = [
    ("link", _link), ("spec", _spec), ("tests", _tests), ("impact", _impact), ("mutation", _mutation), ("static", _static),
    ("business_fit", _business), ("antipatterns", _antipatterns), ("docs", _docs), ("llm_checks", _llm),
    ("investigate", _investigate),
]


def _build_graph():
    try:
        from langgraph.graph import END, START, StateGraph
    except ImportError:  # pragma: no cover - LangGraph is a declared dependency
        return None
    graph = StateGraph(State)
    previous = START
    for name, fn in STEPS:
        graph.add_node(name, _timed(name, fn))
        graph.add_edge(previous, name)
        previous = name
    graph.add_edge(previous, END)
    return graph.compile()


_graph = None


def _run_graph(state: State) -> State:
    global _graph
    if _graph is None:
        _graph = _build_graph() or False
    if _graph:
        return _graph.invoke(state)
    for name, fn in STEPS:  # sequential fallback with identical semantics
        state = {**state, **_timed(name, fn)(state)}
    return state


def _code_version() -> str:
    """Hash of Spectract's own check code, so cached reports are invalidated when a check changes."""
    h = hashlib.sha256(PIPELINE_VERSION.encode())
    for path in sorted(Path(__file__).parent.rglob("*.py")):
        h.update(path.read_bytes())
    h.update((Path(__file__).parent / "profiles.yaml").read_bytes())
    return h.hexdigest()[:12]


def bundle_fingerprint(bundle: Bundle, llm_name: str) -> str:
    h = hashlib.sha256()
    h.update(_code_version().encode() + llm_name.encode())
    for name in sorted(bundle.texts):
        h.update(bundle.texts[name].encode())
    for files in (bundle.repo_files, bundle.base_files or {}, bundle.regression_files):
        for k in sorted(files):
            h.update(k.encode() + files[k].encode())
    h.update(json.dumps(bundle.meta, sort_keys=True, default=str).encode())
    if bundle.harness is not None:
        h.update(json.dumps(bundle.harness, sort_keys=True, default=str).encode())
        patch = bundle.root / "agent.patch"
        if patch.exists():
            h.update(patch.read_bytes())
    return h.hexdigest()[:24]


_NO_LLM = object()


def _format_commit_comments(commit_comments: list[dict[str, Any]] | None) -> str:
    if not commit_comments:
        return ""
    blocks: list[str] = []
    for i, c in enumerate(commit_comments, start=1):
        body = str(c.get("body") or "").strip()
        if not body:
            continue
        author = str(c.get("author") or "developer").strip()
        ref = str(c.get("commit_ref") or "").strip()
        header = f"[Comment #{i} by {author}" + (f" on {ref}" if ref else "") + "]"
        blocks.append(f"{header}\n{body}")
    return "\n\n".join(blocks)


def analyze(path: str | Path, llm_provider: str | None = None, use_cache: bool = True, llm=_NO_LLM,
            execute_code: bool = True, commit_comments: list[dict[str, Any]] | None = None) -> CheckReport:
    """Run all checks. `llm` passes a ready client (or None for no LLM); otherwise `llm_provider` / the environment decide.

    execute_code=False never runs the merge request's code (no tests, coverage, mutation or regression runs).
    """
    bundle = load_bundle(path)
    comments_text = _format_commit_comments(commit_comments)
    if comments_text:
        bundle.texts["commit_comments"] = comments_text
    if llm is _NO_LLM:
        llm = get_llm(llm_provider)
    llm_name = f"{llm.name}:{llm.check_model}" if llm else "none"
    if not execute_code:
        llm_name += ":noexec"
    elif uses_docker(bundle):
        llm_name += ":" + DockerLimits.from_env().cache_key()
    cache_file = settings.cache_dir / f"{bundle.id}-{bundle_fingerprint(bundle, llm_name)}.json"
    use_cache = use_cache and getattr(llm, "cacheable", True)
    if use_cache and cache_file.exists():
        return CheckReport.model_validate_json(cache_file.read_text())

    if llm is not None:
        llm.reset_usage()
    ctx = CheckContext(bundle=bundle, llm=llm)
    ctx.results["execute_code"] = execute_code
    state = _run_graph({"ctx": ctx, "timings": {}})
    usage = llm.usage_summary() if llm is not None else None
    report = CheckReport(
        mr_id=bundle.id, title=bundle.title, requirements=bundle.requirements, trace=ctx.trace,
        findings=ctx.findings, evidence=ctx.evidence, not_checked=ctx.not_checked,
        changed_files=bundle.changed_files(), llm_provider=llm_name.split(":noexec")[0].split(":docker")[0],
        llm_checks_ran=bool(state.get("llm_ran")), code_executed=execute_code,
        timings=state.get("timings", {}),
        llm_summary=ctx.results.get("llm_summary"),
        impact=ctx.results.get("impact"),
        llm_usage=usage,
    )
    if use_cache:
        settings.cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(report.model_dump_json())
    return report
