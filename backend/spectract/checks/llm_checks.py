"""LLM checks. They read natural language on both sides and point at the exact mismatch.

Guardrails:
* LLM findings can only send an artifact to JUDGE - they never count as evidence for TRUST.
* Every finding must quote the artifact verbatim; findings whose quote cannot be found are discarded.
* Structured outputs only; prompts, model and output are logged (see LLMClient._log).
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from ..models import ArtifactType as A
from ..models import EvidenceKind as K
from ..models import Question as Q
from .context import CheckContext

FINDINGS_SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "artifact": {"type": "string", "enum": [a.value for a in A if a != A.MERGE_REQUEST]},
                    "question": {"type": "string", "enum": [q.value for q in Q]},
                    "severity": {"type": "string", "enum": ["low", "medium", "high"]},
                    "message": {"type": "string"},
                    "quote": {"type": "string"},
                    "requirement_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["artifact", "question", "severity", "message", "quote", "requirement_ids"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["findings"],
    "additionalProperties": False,
}

SYSTEM = """You are Spectract, a strict reviewer of AI-generated merge requests. Humans decide whether each
artifact must be judged by a person or can be trusted. You can only raise concerns; you never approve.
Report only concrete problems you can point to. For every finding copy the exact text you refer to into
"quote" (one line or sentence, verbatim from the artifact you name; no paraphrasing, no ellipsis). If there is
no problem, return an empty list. Do not report style preferences."""


SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
    },
    "required": ["summary"],
    "additionalProperties": False,
}

SUMMARY_SYSTEM = """You are Spectract's AI review assistant. Write a concise summary (2-4 sentences) of this merge
request for the human reviewer, covering the main changes, any notable findings, and developer commit comments."""


def _section(title: str, body: str) -> str:
    return f"\n===== {title} =====\n{body.strip() or '(empty)'}\n"


def _materials(ctx: CheckContext) -> dict[str, str]:
    b = ctx.bundle
    changed = b.changed_files()
    code = "".join(_section(f"code diff {p}", b.unified_diff(p) if b.base_files else b.repo_files.get(p, ""))
                   for p in changed if b.is_source_file(p))
    tests = "".join(_section(f"test file {p}", b.repo_files.get(p, "")) for p in changed if b.is_test_file(p))
    docs = "".join(_section(f"documentation diff {p}", b.unified_diff(p) if b.base_files else b.repo_files.get(p, ""))
                   for p in changed if b.is_doc_file(p))
    comments = b.texts.get("commit_comments", "")
    return {
        "requirements": _section("business requirements (written by a human)", b.texts.get("requirements", "")),
        "spec": _section("specification", b.texts.get("spec", "")),
        "plan": _section("plan", b.texts.get("plan", "")) + _section("tasks", b.texts.get("tasks", "")),
        "code": code,
        "tests": tests,
        "docs": docs,
        "commit_comments": _section("commit comments", comments) if comments.strip() else "",
    }


CHECKS = {
    "llm_spec_review": (
        ["requirements", "spec", "plan"],
        "Compare the specification, plan and tasks with the business requirements. Report requirements that are "
        "missing, misread (different numbers, boundaries, conditions), ambiguous (cannot be tested unambiguously) "
        "or contradictory, and plan/task items that drop or change a requirement. Use artifact 'specification', "
        "'plan' or 'tasks' and question 'business_fit'.",
    ),
    "llm_business_fit": (
        ["requirements", "spec", "code", "tests"],
        "For every acceptance criterion: is it implemented exactly as specified by the changed code, and is it "
        "verified by a test that checks the specified outcome? Also report behaviour the code adds that no "
        "requirement asks for. Use artifact 'code' or 'tests' and question 'business_fit'.",
    ),
    "llm_antipatterns": (
        ["spec", "code", "tests"],
        "Look for typical AI shortcuts: tests that only mirror the implementation, weakened or skipped tests, "
        "assertions that cannot fail, values hard-coded to make a test pass, swallowed errors, changes outside the "
        "task's scope, and code that will be hard to change later. Use artifact 'code' or 'tests' and question "
        "'anti_patterns' or 'long_term_health'.",
    ),
    "llm_doc_review": (
        ["requirements", "spec", "code", "docs"],
        "Check every statement in the documentation changes against the code and the requirements. Report "
        "statements that contradict them or describe behaviour that does not exist. Use artifact 'documentation' "
        "and question 'business_fit'.",
    ),
}

ARTIFACT_TEXT_KEYS = {
    A.SPECIFICATION: ["spec"], A.PLAN: ["plan"], A.TASKS: ["plan"], A.CODE: ["code"], A.TESTS: ["tests"],
    A.DOCUMENTATION: ["docs"], A.TEST_RESULTS: ["tests"],
}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("`", "").replace("*", "")).strip().lower()


def _quote_ok(quote: str, artifact: A, materials: dict[str, str], ctx: CheckContext) -> bool:
    q = _norm(quote.strip(" .…").lstrip("+-"))
    if len(q) < 4:
        return False
    sources = [materials.get(k, "") for k in ARTIFACT_TEXT_KEYS.get(artifact, [])]
    if materials.get("commit_comments"):
        sources.append(materials["commit_comments"])
    if artifact in (A.CODE, A.TESTS, A.DOCUMENTATION):
        sources += list(ctx.bundle.repo_files.values())
    return any(q in _norm(s) for s in sources)


def _run_llm_summary(ctx: CheckContext, materials: dict[str, str]) -> None:
    llm = ctx.llm
    if llm is None or llm.recorder is not None:
        return
    findings_lines = [
        f"- [{f.severity}] ({f.artifact.value}/{f.check}) {f.message}"
        for f in ctx.findings[:15]
    ]
    user = (
        f"Merge request: {ctx.bundle.title}\n"
        f"Changed files: {', '.join(ctx.bundle.changed_files()) or '(none)'}\n"
        + _section("findings so far", "\n".join(findings_lines) or "(none)")
        + materials.get("requirements", "")[:2000]
        + materials.get("spec", "")[:2000]
        + materials.get("commit_comments", "")
    )
    try:
        res = llm.structured(SUMMARY_SYSTEM, user, SUMMARY_SCHEMA, purpose="llm_summary")
        summary = str(res.get("summary") or "").strip()
        if summary:
            ctx.results["llm_summary"] = summary
    except Exception:
        return


def run_llm_checks(ctx: CheckContext) -> bool:
    llm = ctx.llm
    if llm is None:
        for name, artifacts in (("llm_spec_review", [A.SPECIFICATION, A.PLAN, A.TASKS]),
                                ("llm_business_fit", [A.CODE, A.TESTS]),
                                ("llm_antipatterns", [A.CODE, A.TESTS]),
                                ("llm_doc_review", [A.DOCUMENTATION])):
            for a in artifacts:
                ctx.skip(a, name, "No LLM configured: semantic checks did not run.")
        return False
    materials = _materials(ctx)
    comments_block = materials.get("commit_comments", "")

    def _one(item):
        name, (keys, instruction) = item
        user = instruction + "\n" + "".join(materials[k] for k in keys) + comments_block
        try:
            return name, llm.structured(SYSTEM, user, FINDINGS_SCHEMA, purpose=name), None
        except Exception as exc:
            return name, None, str(exc)

    ran_all = True
    any_ok = False
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_one, CHECKS.items()))
    for name, result, error in results:
        if result is None:
            ran_all = False
            ctx.skip(A.CODE if "spec" not in name else A.SPECIFICATION, name, f"LLM check failed: {error}")
            continue
        any_ok = True
        kept = dropped = 0
        for f in result.get("findings", []):
            try:
                artifact = A(f["artifact"])
                question = Q(f["question"])
            except (KeyError, ValueError):
                dropped += 1
                continue
            if not _quote_ok(f.get("quote", ""), artifact, materials, ctx):
                dropped += 1
                continue
            kept += 1
            ctx.flag(name, artifact, question, K.LLM, f.get("severity", "medium"), f.get("message", ""),
                     quote=f.get("quote"), requirement_ids=f.get("requirement_ids") or [], evidence_type="quote")
        ctx.record(name, A.MERGE_REQUEST, Q.BUSINESS_FIT, K.LLM, kept == 0,
                   f"{name}: {kept} finding(s) kept, {dropped} discarded (no verifiable quote).",
                   kept=kept, dropped=dropped, model=llm.check_model)
    if any_ok:
        _run_llm_summary(ctx, materials)
    return ran_all


BASELINE_SCHEMA = {
    "type": "object",
    "properties": {
        "artifacts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "artifact": {"type": "string", "enum": [a.value for a in A if a != A.MERGE_REQUEST]},
                    "approve": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["artifact", "approve", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["artifacts"],
    "additionalProperties": False,
}


def single_ai_review(bundle, llm) -> dict[str, str]:
    """Baseline: one AI reviews the whole merge request and approves or rejects each artifact."""
    ctx = CheckContext(bundle=bundle, llm=llm)
    m = _materials(ctx)
    report = bundle.meta.get("agent_report") or {}
    user = ("Review this AI-generated merge request. For each artifact (specification, plan, tasks, code, tests, "
            "test_results, documentation) decide whether it can be approved without human review.\n"
            + "".join(m.values()) + _section("agent test report", str(report)))
    res = llm.structured("You are a senior code reviewer.", user, BASELINE_SCHEMA, purpose="baseline_single_ai")
    out = {}
    for item in res.get("artifacts", []):
        out[item["artifact"]] = "TRUST" if item["approve"] else "JUDGE"
    return out
