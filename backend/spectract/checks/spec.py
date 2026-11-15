"""Specification, plan and task checks: ambiguity, missing requirements, misread numbers, traceability."""

from __future__ import annotations

import re

from ..bundle import expand_ranges, find_line, numbers_in_text
from ..models import ArtifactType as A
from ..models import EvidenceKind as K
from ..models import Question as Q
from .context import CheckContext

VAGUE = [
    "reasonable", "appropriate", "appropriately", "as needed", "as appropriate", "etc", "and so on", "tbd", "todo",
    "fast", "quickly", "user-friendly", "easy", "simple", "some", "several", "various", "adequate", "sufficient",
    "normally", "usually", "if possible", "where possible", "flexible", "robust", "efficient", "properly",
    "large", "small", "many", "few", "handle gracefully", "and/or", "approximately", "about",
]
CLARIFY = re.compile(r"\[NEEDS CLARIFICATION[^\]]*\]", re.IGNORECASE)

LOWER_INCLUSIVE = ("at least", "or more", "minimum", "min.", "no less than")
LOWER_EXCLUSIVE = ("more than", "above", "exceeds", "exceeding", "greater than", "over")
UPPER_INCLUSIVE = ("at most", "or less", "maximum", "up to", "no more than", "not exceed", "capped at", "cap")
UPPER_EXCLUSIVE = ("less than", "below", "under")


def comparison_kind(text: str) -> str | None:
    low = text.lower()
    # Check exclusive phrases that contain inclusive substrings ("no more than") in the right order.
    for phrase in UPPER_INCLUSIVE:
        if phrase in low:
            return "<="
    for phrase in LOWER_INCLUSIVE:
        if phrase in low:
            return ">="
    for phrase in LOWER_EXCLUSIVE:
        if phrase in low:
            return ">"
    for phrase in UPPER_EXCLUSIVE:
        if phrase in low:
            return "<"
    return None


_PHRASES = sorted(
    [(p, "<=") for p in UPPER_INCLUSIVE] + [(p, ">=") for p in LOWER_INCLUSIVE]
    + [(p, ">") for p in LOWER_EXCLUSIVE] + [(p, "<") for p in UPPER_EXCLUSIVE],
    key=lambda x: -len(x[0]),
)


def number_comparisons(text: str) -> dict[float, str]:
    """Map each number in a sentence to the comparison phrase closest before it ('at least 30' -> {30: '>='})."""
    from ..bundle import NUMBER, REF_ID

    low = REF_ID.sub(lambda m: " " * len(m.group(0)), text.lower())
    spans: list[tuple[int, int, str]] = []
    for phrase, kind in _PHRASES:
        for m in re.finditer(rf"(?<![\w-]){re.escape(phrase)}(?![\w-])", low):
            if not any(s <= m.start() < e for s, e, _ in spans):
                spans.append((m.start(), m.end(), kind))
    out: dict[float, str] = {}
    for m in NUMBER.finditer(low):
        before = [(e, kind) for s, e, kind in spans if e <= m.start() and m.start() - e <= 40]
        if not before:
            continue
        kind = max(before)[1]
        between = low[max(before)[0]:m.start()]
        if re.search(r"\d", between):
            continue  # another number is closer to the phrase
        value = float(m.group(1).replace(",", "."))
        out[round(value, 6)] = kind
    return out


def run_spec_checks(ctx: CheckContext) -> None:
    b = ctx.bundle
    spec = b.texts.get("spec", "")
    reqs = b.requirements
    brs = [r for r in reqs if r.kind == "BR"]
    frs = [r for r in reqs if r.kind == "FR"]
    acs = [r for r in reqs if r.kind == "AC"]
    if not spec.strip():
        ctx.flag("spec_present", A.SPECIFICATION, Q.BUSINESS_FIT, K.REPRODUCIBLE, "high", "No specification found.")
        return

    # ---- explicit clarification markers and vague wording ------------------
    ambiguous = 0
    for m in CLARIFY.finditer(spec):
        ambiguous += 1
        ctx.flag("spec_ambiguity", A.SPECIFICATION, Q.BUSINESS_FIT, K.HEURISTIC, "high",
                 "The specification contains an open clarification marker.", quote=m.group(0),
                 location=f"spec.md:{find_line(spec, m.group(0))}")
    for r in frs + acs:
        low = r.text.lower()
        for word in VAGUE:
            if re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", low):
                ambiguous += 1
                ctx.flag("spec_ambiguity", A.SPECIFICATION, Q.BUSINESS_FIT, K.HEURISTIC, "medium",
                         f"{r.id} uses vague wording ('{word}') that cannot be tested unambiguously.",
                         quote=r.text, location=f"spec.md:{find_line(spec, r.id)}", requirement_ids=[r.id])
                break

    # ---- structural completeness -------------------------------------------
    missing_ac = [fr for fr in frs if not any(ac.parent == fr.id for ac in acs)]
    for fr in missing_ac:
        ctx.flag("spec_acceptance", A.SPECIFICATION, Q.BUSINESS_FIT, K.REPRODUCIBLE, "medium",
                 f"{fr.id} has no acceptance criterion, so nobody can verify it.", quote=fr.text,
                 location=f"spec.md:{find_line(spec, fr.id)}", requirement_ids=[fr.id])

    uncovered_br = []
    for br in brs:
        refs = [fr for fr in frs if br.id in fr.refs]
        if not refs and not ctx.links_for(br.id, A.SPECIFICATION):
            uncovered_br.append(br)
            ctx.flag("spec_coverage", A.SPECIFICATION, Q.BUSINESS_FIT, K.REPRODUCIBLE, "high",
                     f"Business requirement {br.id} is not carried into the specification.", quote=br.text,
                     location=f"requirements.md:{find_line(b.texts['requirements'], br.id)}", requirement_ids=[br.id])
            continue
        # ---- numbers and comparisons must survive the translation ---------
        spec_text = " ".join(fr.text + " " + " ".join(ac.text for ac in acs if ac.parent == fr.id) for fr in refs)
        br_numbers = numbers_in_text(br.text)
        spec_numbers = numbers_in_text(spec_text)
        lost = sorted(n for n in br_numbers if n not in spec_numbers and n >= 1)
        if lost:
            ctx.flag("spec_numbers", A.SPECIFICATION, Q.BUSINESS_FIT, K.HEURISTIC, "high",
                     f"{br.id} states {', '.join(_fmt(n) for n in lost)}, but the linked specification items "
                     f"({', '.join(fr.id for fr in refs)}) never mention it - possible misread business rule.",
                     quote=br.text, location=f"requirements.md:{find_line(b.texts['requirements'], br.id)}",
                     requirement_ids=[br.id] + [fr.id for fr in refs])
        br_cmp = number_comparisons(br.text)
        for fr in refs:
            fr_cmp = number_comparisons(fr.text)
            for n, kind in br_cmp.items():
                if n in fr_cmp and fr_cmp[n] != kind:
                    ctx.flag("spec_numbers", A.SPECIFICATION, Q.BUSINESS_FIT, K.HEURISTIC, "high",
                             f"{br.id} describes the boundary {n:g} as '{kind}', {fr.id} as '{fr_cmp[n]}'.",
                             quote=fr.text, location=f"spec.md:{find_line(spec, fr.id)}", requirement_ids=[br.id, fr.id])

    # ---- contradictions inside the spec: same subject, different number ----
    _contradictions(ctx, spec)

    ok = not uncovered_br and not missing_ac and ambiguous == 0
    ctx.record("spec_structure", A.SPECIFICATION, Q.BUSINESS_FIT, K.REPRODUCIBLE, ok,
               f"{len(brs) - len(uncovered_br)}/{len(brs)} business requirements carried into the spec; "
               f"{len(frs) - len(missing_ac)}/{len(frs)} functional requirements have acceptance criteria; "
               f"{ambiguous} ambiguity marker(s).",
               business_requirements=len(brs), uncovered=len(uncovered_br), frs=len(frs), acs=len(acs))

    _plan_and_tasks(ctx)


def _contradictions(ctx: CheckContext, spec: str) -> None:
    acs = [r for r in ctx.bundle.requirements if r.kind == "AC"]
    # Two acceptance criteria with identical inputs (same "given" clause) but different results.
    seen: dict[str, tuple[str, str]] = {}
    for ac in acs:
        m = re.match(r"(?i)given (.+?),\s*(when .+?,\s*)?(?:then )?(.+)$", ac.text)
        if not m:
            continue
        given = re.sub(r"\s+", " ", (m.group(1) + " " + (m.group(2) or "")).lower()).strip(" ,")
        result = m.group(3)
        if given in seen and _shape(seen[given][1]) == _shape(result) and seen[given][1] != result:
            ctx.flag("spec_contradiction", A.SPECIFICATION, Q.BUSINESS_FIT, K.HEURISTIC, "high",
                     f"{seen[given][0]} and {ac.id} describe the same situation with different outcomes.",
                     quote=ac.text, location=f"spec.md:{find_line(spec, ac.id)}", requirement_ids=[seen[given][0], ac.id])
        seen.setdefault(given, (ac.id, result))


def _shape(result: str) -> str:
    """'then 7 units are available' and 'then 6 units are available' have the same shape."""
    return re.sub(r"\d+(?:[.,]\d+)?", "#", result.lower()).strip(" .")


def _plan_and_tasks(ctx: CheckContext) -> None:
    b = ctx.bundle
    items = [r for r in b.requirements if r.kind in ("FR", "AC")]
    for artifact, name in ((A.PLAN, "plan"), (A.TASKS, "tasks")):
        text = expand_ranges(b.texts.get(name, ""))
        if not text.strip():
            ctx.skip(artifact, "traceability", f"No {name}.md in the merge request.")
            continue
        frs = [r for r in items if r.kind == "FR"]
        missing = []
        for fr in frs:
            ids = [fr.id] + [ac.id for ac in items if ac.parent == fr.id]
            if not any(ctx.links_for(i, artifact) for i in ids):
                missing.append(fr)
                ctx.flag("traceability", artifact, Q.BUSINESS_FIT, K.REPRODUCIBLE,
                         "high" if not any(re.search(rf"\b{i}\b", text) for i in ids) else "medium",
                         f"{fr.id} is not carried into the {name}.", quote=fr.text, requirement_ids=[fr.id])
        explicit = sum(1 for fr in frs if re.search(rf"\b{fr.id}\b", text))
        ctx.record("traceability", artifact, Q.BUSINESS_FIT, K.REPRODUCIBLE, not missing,
                   f"{len(frs) - len(missing)}/{len(frs)} functional requirements traced into the {name} "
                   f"({explicit} by explicit id).", traced=len(frs) - len(missing), total=len(frs))
        # tasks that touch files the plan never mentions
        if artifact == A.TASKS:
            for m in re.finditer(r"`([\w./-]+\.py)`", text):
                path = m.group(1)
                if not any(p == path or p.endswith("/" + path) for p in b.repo_files) and path not in b.texts.get("plan", ""):
                    ctx.flag("traceability", A.TASKS, Q.TECHNICAL, K.HEURISTIC, "low",
                             f"Task refers to {path}, which exists neither in the repository nor in the plan.",
                             quote=path)


def _fmt(n: float) -> str:
    return f"{n:g}"
