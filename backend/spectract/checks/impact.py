"""Change impact radius and undeclared impact checks (hybrid per-test coverage + static AST graph)."""

from __future__ import annotations

from ..impact import compute_impact_radius
from ..models import ArtifactType as A
from ..models import EvidenceKind as K
from ..models import Question as Q
from .context import CheckContext


def run_impact_checks(ctx: CheckContext) -> None:
    b = ctx.bundle
    relevant = [p for p in b.changed_files() if b.is_source_file(p) or b.is_config_file(p)]
    if not relevant:
        ctx.skip(A.CODE, "impact_radius", "No changed source or configuration files.")
        return

    impact = compute_impact_radius(
        b,
        ctx.trace,
        repo_run=ctx.results.get("test_run"),
        regression_run=ctx.results.get("regression_run"),
    )
    ctx.results["impact"] = impact

    for u in impact.undeclared_impacts:
        out_of_scope = bool(b.scope_patterns()) and not b.in_scope(u.path)
        if u.reason == "untraced_symbol_hits_earlier_requirement":
            sev = "high" if out_of_scope else ("medium" if u.evidence_kind == K.REPRODUCIBLE else "low")
            reqs = ", ".join(u.impacted_requirements) or "earlier requirements"
            ctx.flag(
                "undeclared_impact",
                A.CODE,
                Q.LONG_TERM,
                u.evidence_kind,
                sev,
                f"Undeclared impact: {u.path}:{u.symbol} is not declared in the spec/tasks, "
                f"but affects earlier requirement(s) {reqs} ({len(u.impacted_tests)} regression test(s)).",
                quote=", ".join(u.impacted_tests[:5]),
                location=f"{u.path}:{u.symbol}",
                requirement_ids=u.impacted_requirements,
                evidence_type="execution" if u.evidence_kind == K.REPRODUCIBLE else "static",
            )
        elif u.reason == "untraced_symbol_hits_existing_tests":
            sev = "medium" if u.evidence_kind == K.REPRODUCIBLE else "low"
            ctx.flag(
                "undeclared_impact",
                A.CODE,
                Q.LONG_TERM,
                u.evidence_kind,
                sev,
                f"Undeclared impact: {u.path}:{u.symbol} is not declared in the spec/tasks, "
                f"but affects {len(u.impacted_tests)} existing test(s).",
                quote=", ".join(u.impacted_tests[:5]),
                location=f"{u.path}:{u.symbol}",
                evidence_type="execution" if u.evidence_kind == K.REPRODUCIBLE else "static",
            )
        elif u.reason == "deleted_symbol_still_referenced":
            ctx.flag(
                "undeclared_impact",
                A.CODE,
                Q.TECHNICAL,
                K.REPRODUCIBLE,
                "high",
                f"Deleted symbol {u.path}:{u.symbol} is still referenced by {', '.join(u.downstream_modules[:5])}.",
                quote=", ".join(u.downstream_modules[:5]),
                location=f"{u.path}:{u.symbol}",
                evidence_type="static",
            )
        elif u.reason == "changed_config_with_consumers":
            ctx.flag(
                "undeclared_impact",
                A.CODE,
                Q.LONG_TERM,
                K.HEURISTIC,
                "low",
                f"Changed config {u.path} is referenced by {', '.join(u.downstream_modules[:5])}; "
                "dynamic coverage cannot trace config changes.",
                quote=", ".join(u.downstream_modules[:5]),
                location=u.path,
                evidence_type="static",
            )

    # Record summary evidence (REPRODUCIBLE in hybrid mode, HEURISTIC in static-only mode).
    ev_kind = K.REPRODUCIBLE if impact.mode == "hybrid" else K.HEURISTIC
    summary = (
        f"Impact radius ({impact.mode}): {len(impact.changed_symbols)} changed symbol(s), "
        f"{len(impact.impacted_tests)} impacted test(s), "
        f"{len(impact.undeclared_impacts)} undeclared impact(s)."
    )
    ctx.record(
        "impact_radius",
        A.CODE,
        Q.LONG_TERM,
        ev_kind,
        len(impact.undeclared_impacts) == 0,
        summary,
        mode=impact.mode,
        changed_symbols=len(impact.changed_symbols),
        impacted_tests=len(impact.impacted_tests),
        recommended_tests=impact.recommended_tests[:50],
        impacted_earlier_requirements=impact.impacted_earlier_requirements,
        declared_earlier_requirements=impact.declared_earlier_requirements,
        undeclared_count=len(impact.undeclared_impacts),
        downstream_modules=impact.downstream_modules[:20],
        blind_spots=impact.blind_spots,
    )
