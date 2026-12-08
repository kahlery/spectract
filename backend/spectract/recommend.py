"""Recommended strictness level and KPI targets, derived from evaluation scores instead of being written by hand.

The rule is deliberately simple and shown to the user:

* Recommended level: the one with the lowest review cost, where one missed defect (a defective artifact marked
  Trust) costs as much as reviewing MISS_COST clean artifacts by hand (a false alarm costs 1). Ties go to the
  level that misses fewer defects. A missed defect reaches production; a false alarm costs a few minutes.
* Suggested targets: what the recommended level achieved, minus a generalisation margin, rounded to 5 %. The
  margin exists because the checks were tuned on the planted set; on new code the results will be lower, and a
  target that only the tuning set can meet is not useful.
"""

from __future__ import annotations

import math

MISS_COST = 10  # one missed defect ~ reviewing ten clean artifacts
MARGIN = 0.20  # generalisation margin for "higher is better" rates
MISS_MARGIN = 0.05  # extra miss rate allowed on new code (5 percentage points)
SUS_AVERAGE = 68  # System Usability Scale: published average score across studies


def _floor5(x: float) -> float:
    return math.floor(x * 20) / 20  # to the 5 % below


def _ceil5(x: float) -> float:
    return math.ceil(x * 20 - 1e-9) / 20  # to the 5 % above


def _label(method: str) -> str:
    return f"Level {method}" if method.isdigit() else method.capitalize()


def review_cost(score: dict, miss_cost: int = MISS_COST) -> int:
    return score["missed_defects"] * miss_cost + score["false_alarms"]


def recommend(scores: dict, profiles: list[str], miss_cost: int = MISS_COST) -> dict:
    available = [p for p in profiles if p in scores and scores[p].get("defective_artifacts", 0) + scores[p].get("clean_artifacts", 0)]
    if not available:
        return {"profile": None, "reason": "No evaluation data yet.", "costs": {}, "targets": []}
    costs = {p: review_cost(scores[p], miss_cost) for p in available}
    best = min(available, key=lambda p: (costs[p], scores[p]["missed_defects"], -scores[p]["trust_rate"]))
    s = scores[best]
    baseline = scores.get("trust_if_tests_pass")

    targets = []
    # KPI 1: missed defects, as a share of the defective artifacts (lower is better)
    miss_target = min(1.0, _ceil5(s["miss_rate"] + MISS_MARGIN))
    targets.append({
        "kpi": "kpi1", "label": "Defective artifacts wrongly trusted", "profile": best,
        "kickoff": "fewer than the “trust if tests pass” baseline",
        "suggested": f"≤ {round(miss_target * 100)} % of defective artifacts"
                     + (f" (baseline: {round(baseline['miss_rate'] * 100)} %)" if baseline else ""),
        "value": f"{round(s['miss_rate'] * 100)} % ({s['missed_defects']}/{s['defective_artifacts']})",
        "met": s["miss_rate"] <= miss_target and (baseline is None or s["missed_defects"] < baseline["missed_defects"]
                                                  or baseline["missed_defects"] == 0),
        "why": f"{_label(best)} missed {round(s['miss_rate'] * 100)} %; allow 5 points more on unseen code.",
    })
    # KPI 2: artifacts trusted = review effort saved (higher is better)
    trust_target = max(0.05, _floor5(s["trust_rate"] * (1 - MARGIN)))
    targets.append({
        "kpi": "kpi2", "label": "Artifacts marked Trust (review effort saved)", "profile": best,
        "kickoff": "≥ 30 % (level 20)", "suggested": f"≥ {round(trust_target * 100)} %",
        "value": f"{round(s['trust_rate'] * 100)} %", "met": s["trust_rate"] >= trust_target,
        "why": f"{_label(best)} trusted {round(s['trust_rate'] * 100)} %; 20 % margin for unseen code.",
    })
    # KPI 4: business-rule gaps and broken earlier requirements caught (higher is better)
    k4 = s.get("kpi4_detection_rate")
    if k4 is not None:
        k4_target = max(0.5, _floor5(k4 * (1 - MARGIN / 2)))
        targets.append({
            "kpi": "kpi4", "label": "Business-rule gaps and regressions caught", "profile": best,
            "kickoff": "≥ 80 % (level 100)", "suggested": f"≥ {round(k4_target * 100)} %",
            "value": f"{round(k4 * 100)} %", "met": k4 >= k4_target,
            "why": "These are the defects the project exists to catch, so the margin is halved (10 %).",
        })
    # KPI 3 is "measured and shown"; KPI 5 cannot be derived from code, only from people
    targets.append({
        "kpi": "kpi5", "label": "Usability (System Usability Scale)", "profile": None,
        "kickoff": "SUS ≥ 70", "suggested": f"SUS ≥ {SUS_AVERAGE + 2}", "value": "not measured yet", "met": None,
        "why": f"{SUS_AVERAGE} is the published average SUS score; a review tool should be above average.",
    })

    others = ", ".join(f"{_label(p)} {costs[p]}" for p in available if p != best)
    return {
        "profile": best,
        "miss_cost": miss_cost,
        "costs": costs,
        "reason": (f"Lowest review cost: {_label(best)} {costs[best]}" + (f" vs {others}" if others else "")
                   + f". Cost = missed defects × {miss_cost} + false alarms."),
        "targets": targets,
    }
