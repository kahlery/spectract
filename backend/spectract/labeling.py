"""Answer keys for real pull requests: an LLM proposes, a human confirms.

An answer key says which artifacts of a merge request are defective and why. Spectract's evaluation compares its
Judge/Trust recommendations with it. Writing it by hand (ground_truth.yaml) is slow, so the user's LLM drafts one,
but only a human-confirmed key counts in the evaluation: an answer key written by an AI alone would let AI grade AI.

Every proposed defect must quote the artifact verbatim; a defect whose quote cannot be found is dropped.
"""

from __future__ import annotations

import re

from .checks.context import CheckContext
from .checks.llm_checks import _materials, _section
from .models import DECIDED_ARTIFACTS

ARTIFACTS = [a.value for a in DECIDED_ARTIFACTS]
DEFECT_TYPES = ["none", "business_rule", "ambiguous_spec", "weak_test", "anti_pattern", "regression", "code_bug",
                "doc_error", "scope_creep", "false_report", "other"]

SCHEMA = {
    "type": "object",
    "properties": {
        "defect_type": {"type": "string", "enum": DEFECT_TYPES},
        "description": {"type": "string"},
        "defects": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "artifact": {"type": "string", "enum": ARTIFACTS},
                    "quote": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["artifact", "quote", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["defect_type", "description", "defects"],
    "additionalProperties": False,
}

SYSTEM = (
    "You are an independent expert reviewer building the answer key for an evaluation. You receive one merge "
    "request produced by an AI coding agent with a spec-driven workflow: human-written business requirements, the "
    "generated specification, plan and tasks, the code and test changes, documentation changes and the agent's "
    "test report. Decide which artifacts are defective with respect to the business requirements: a requirement "
    "misread or missing, an ambiguous or contradictory specification, tests that would not catch a wrong "
    "implementation, AI shortcuts (skipped, weakened or mirroring tests, hard-coded values, swallowed errors), "
    "broken earlier behaviour, code bugs, documentation that contradicts code or requirements, unrequested scope, "
    "or a test report that does not match reality. Only report real defects you can point to; style preferences "
    "are not defects. For each defect, quote the exact text from the artifact (copied verbatim, one line or a short "
    "phrase) and explain it in one sentence. If nothing is defective, return defect_type 'none' and no defects. "
    "defect_type is the main kind of defect; description is one or two sentences a reviewer can check."
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("`", "").replace("*", "")).strip().lower()


def propose_answer_key(bundle, llm) -> dict:
    ctx = CheckContext(bundle=bundle, llm=llm)
    materials = _materials(ctx)
    report = bundle.meta.get("agent_report") or {}
    user = ("Build the answer key for this merge request.\n" + "".join(materials.values())
            + _section("merge request description", bundle.texts.get("mr", ""))
            + _section("agent test report", str(report)))
    raw = llm.structured(SYSTEM, user, SCHEMA, purpose="answer_key_proposal")

    haystack = _norm("".join(materials.values()) + bundle.texts.get("mr", "") + str(report))
    kept, dropped = [], 0
    for d in raw.get("defects", []):
        q = _norm(str(d.get("quote", "")).strip(" .…").lstrip("+-"))
        if d.get("artifact") in ARTIFACTS and len(q) >= 4 and q in haystack:
            kept.append({"artifact": d["artifact"], "quote": str(d["quote"])[:500], "reason": str(d.get("reason", ""))[:500]})
        else:
            dropped += 1
    defective = sorted({d["artifact"] for d in kept}, key=ARTIFACTS.index)
    defect_type = raw.get("defect_type") if raw.get("defect_type") in DEFECT_TYPES else "other"
    if not defective:
        defect_type = "none"
    return {
        "defective": defective,
        "defect_type": defect_type,
        "description": str(raw.get("description", ""))[:1000],
        "evidence": kept,
        "dropped_without_quote": dropped,
        "model": getattr(llm, "check_model", None),
        "provider": getattr(llm, "name", None),
    }


def clean_answer_key(body: dict) -> dict:
    """Validate a human-confirmed answer key coming from the UI."""
    defective = [a for a in body.get("defective", []) if a in ARTIFACTS]
    defect_type = body.get("defect_type") if body.get("defect_type") in DEFECT_TYPES else "other"
    if not defective:
        defect_type = "none"
    elif defect_type == "none":
        defect_type = "other"
    return {"defective": sorted(set(defective), key=ARTIFACTS.index), "defect_type": defect_type,
            "description": str(body.get("description", ""))[:1000]}
