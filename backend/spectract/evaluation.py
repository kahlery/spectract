"""Planted-defect evaluation: every strictness level (0-100) and baseline on the whole test set, with the proposal's KPIs."""

from __future__ import annotations

import json
import time
from collections import defaultdict
from pathlib import Path

import yaml

from .bundle import load_bundle
from .config import settings
from .decision import LEVELS, decide, level_aliases, load_profiles
from .models import DECIDED_ARTIFACTS, SEVERITY_ORDER

ARTIFACTS = [a.value for a in DECIDED_ARTIFACTS]
KPI4_TYPES = ("business_rule", "regression")


def _bundles(dataset_dir: Path) -> list[Path]:
    return sorted(p for p in dataset_dir.iterdir() if (p / "ground_truth.yaml").exists())


def _trust_if_tests_pass(bundle_path: Path) -> dict[str, str]:
    report = (load_bundle(bundle_path).meta.get("agent_report") or {})
    ok = report.get("tests_failed", 1) == 0
    return {a: "TRUST" if ok else "JUDGE" for a in ARTIFACTS}


RERUN_BASELINES = ("trust_if_rerun_passes", "trust_if_existing_tests_pass")
LEAN, STRICT = "20", "100"  # KPI 2 is measured at level 20 (formerly Lean), KPI 4 at level 100 (formerly Strict)


def method_label(method: str) -> str:
    return f"level {method}" if method.isdigit() else method


def normalize_result(data: dict) -> dict:
    """Results stored before strictness levels used the profile names lean/balanced/strict: rename them to 20/60/100."""
    aliases = {k: str(v) for k, v in level_aliases().items()}

    def rename(d):
        return {aliases.get(k, k): v for k, v in d.items()} if isinstance(d, dict) else d

    if not any(p in aliases for p in data.get("profiles", [])):
        return data
    data["profiles"] = [aliases.get(p, p) for p in data["profiles"]]
    data["scores"] = rename(data.get("scores", {}))
    for row in data.get("rows", []):
        row["methods"] = rename(row.get("methods", {}))
    kpis = data.get("kpis") or {}
    if "kpi1_missed_defects_vs_tests_pass_baseline" in kpis:
        kpis["kpi1_missed_defects_vs_tests_pass_baseline"] = rename(kpis["kpi1_missed_defects_vs_tests_pass_baseline"])
    if "kpi3_tradeoff_measured" in kpis:
        kpis["kpi3_tradeoff_measured"] = rename(kpis["kpi3_tradeoff_measured"])
    return data


def _rerun_baselines(report) -> dict[str, dict[str, str]]:
    """Trivial baselines from Spectract's own test execution (SWE-bench bundles, where the agent reports nothing):
    trust everything iff the re-run tests pass / iff the existing (PASS_TO_PASS) tests still pass."""
    def passed(check: str) -> bool:
        return any(e.check == check and e.passed for e in report.evidence)

    out = {}
    for name, ok in (("trust_if_rerun_passes", passed("test_rerun")),
                     ("trust_if_existing_tests_pass", passed("regression"))):
        out[name] = {a: "TRUST" if ok else "JUDGE" for a in ARTIFACTS}
    return out


def _score(rows: list[dict], method: str) -> dict:
    tp = fn = fp = tn = 0
    merge_missed = merge_caught = merge_false = merge_clean = 0
    per_type: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    per_type_specific: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for row in rows:
        verdicts = row["methods"].get(method)
        if verdicts is None:
            continue
        defective = set(row["defective"])
        not_applicable = set(row.get("not_applicable") or [])
        for a in ARTIFACTS:
            if a in not_applicable:
                continue  # e.g. SWE-bench bundles have no spec/plan/tasks: no label to score against
            judged = verdicts[a] == "JUDGE"
            if a in defective:
                tp += judged
                fn += not judged
            else:
                fp += judged
                tn += not judged
        merge = "JUDGE" if any(verdicts[a] == "JUDGE" for a in ARTIFACTS if a not in not_applicable) else "TRUST"
        if defective:
            detected = all(verdicts[a] == "JUDGE" for a in defective)
            per_type[row["defect_type"]][0] += detected
            per_type[row["defect_type"]][1] += 1
            specific = detected and all(row["findings_per_artifact"].get(a, 0) > 0 for a in defective)
            per_type_specific[row["defect_type"]][0] += specific if method not in ("trust_if_tests_pass", "single_ai", *RERUN_BASELINES) else detected
            per_type_specific[row["defect_type"]][1] += 1
            merge_caught += merge == "JUDGE"
            merge_missed += merge == "TRUST"
        else:
            merge_false += merge == "JUDGE"
            merge_clean += 1
    total = tp + fn + fp + tn
    kpi4_hits = sum(per_type[t][0] for t in KPI4_TYPES)
    kpi4_total = sum(per_type[t][1] for t in KPI4_TYPES)
    return {
        "defective_artifacts": tp + fn,
        "missed_defects": fn,  # defective artifacts marked TRUST (KPI 1)
        "caught_defects": tp,
        "false_alarms": fp,  # clean artifacts marked JUDGE
        "clean_artifacts": fp + tn,
        "trusted_artifacts": fn + tn,
        "trust_rate": round((fn + tn) / total, 4) if total else 0,  # KPI 2
        "miss_rate": round(fn / (tp + fn), 4) if tp + fn else 0,
        "false_alarm_rate": round(fp / (fp + tn), 4) if fp + tn else 0,
        "merge_requests_missed": merge_missed,
        "merge_requests_caught": merge_caught,
        "correct_merge_requests_flagged": merge_false,
        "correct_merge_requests": merge_clean,
        "detection_by_type": {k: f"{v[0]}/{v[1]}" for k, v in sorted(per_type.items())},
        "detection_with_specific_finding_by_type": {k: f"{v[0]}/{v[1]}" for k, v in sorted(per_type_specific.items())},
        "kpi4_detection_rate": round(kpi4_hits / kpi4_total, 4) if kpi4_total else None,
    }


def bundle_row(path: Path, truth: dict, report, profiles: list[str]) -> dict:
    """One scored row: the verdicts of every strictness level for a bundle with a known answer key."""
    methods: dict[str, dict[str, str]] = {}
    for p in profiles:
        methods[p] = {v.artifact.value: v.decision for v in decide(report, p).verdicts}
    findings_per_artifact: dict[str, int] = defaultdict(int)
    for f in report.findings:
        findings_per_artifact[f.artifact.value] += 1
    return {
        "bundle": path.name, "task": truth["task"], "variant": truth["variant"],
        "defect_type": truth["defect_type"], "defective": truth["defective"],
        "not_applicable": truth.get("not_applicable", []),
        "description": truth["description"], "methods": methods,
        "findings_per_artifact": dict(findings_per_artifact),
        "max_severity": {a: max((SEVERITY_ORDER[f.severity] for f in report.findings if f.artifact.value == a), default=-1)
                         for a in ARTIFACTS},
        "llm": report.llm_provider,
        "evidence": {f"{e.check}/{e.artifact.value}": e.passed for e in report.evidence},
        "not_checked": {f"{n.check}/{n.artifact.value}": n.reason for n in report.not_checked},
        "timings": report.timings,
    }


def run_evaluation(llm_provider: str | None = None, baseline_ai: bool = False, use_cache: bool = True,
                   dataset_dir: Path | None = None, execute_code: bool = True, results_name: str = "latest") -> dict:
    from .llm import get_llm
    from .pipeline import analyze

    dataset_dir = dataset_dir or settings.dataset_dir
    profiles = list(load_profiles())
    rows = []
    llm = get_llm(llm_provider) if baseline_ai else None
    started = time.time()
    for path in _bundles(dataset_dir):
        truth = yaml.safe_load((path / "ground_truth.yaml").read_text())
        report = analyze(path, llm_provider=llm_provider, use_cache=use_cache, execute_code=execute_code)
        row = bundle_row(path, truth, report, profiles)
        methods = row["methods"]
        swebench = (path / "swebench.yaml").exists()
        if not swebench:  # SWE-bench submissions carry no agent test report: the baseline is undefined there
            methods["trust_if_tests_pass"] = _trust_if_tests_pass(path)
        elif report.code_executed:
            methods.update(_rerun_baselines(report))
        if llm is not None:
            from .checks.llm_checks import single_ai_review

            try:
                ai = single_ai_review(load_bundle(path), llm)
                methods["single_ai"] = {a: ai.get(a, "JUDGE") for a in ARTIFACTS}
            except Exception as exc:  # noqa: BLE001 - recorded, not fatal
                methods["single_ai_error"] = {"error": str(exc)}  # type: ignore[dict-item]
        rows.append(row)
    extra = [m for m in ("trust_if_tests_pass", *RERUN_BASELINES, "single_ai")
             if any(m in r["methods"] for r in rows)]
    method_names = profiles + extra
    scores = {m: _score(rows, m) for m in method_names}
    baseline = scores.get("trust_if_tests_pass") or _score([], "trust_if_tests_pass")
    kpis = {
        "kpi1_missed_defects_vs_tests_pass_baseline": {
            p: {"missed": scores[p]["missed_defects"], "baseline_missed": baseline["missed_defects"],
                "met": scores[p]["missed_defects"] < baseline["missed_defects"]} for p in profiles},
        "kpi2_lean_trust_rate": {"value": scores[LEAN]["trust_rate"], "target": 0.30, "level": int(LEAN),
                                 "met": scores[LEAN]["trust_rate"] >= 0.30},
        "kpi3_tradeoff_measured": {p: {"missed_defects": scores[p]["missed_defects"],
                                       "false_alarms": scores[p]["false_alarms"]} for p in profiles},
        "kpi4_strict_business_rule_and_regression_detection": {
            "value": scores[STRICT]["kpi4_detection_rate"], "target": 0.80, "level": int(STRICT),
            "met": (scores[STRICT]["kpi4_detection_rate"] or 0) >= 0.80},
        "kpi5_review_test": "Measured with the review screen (study mode); see /api/reviews/export.",
    }
    result = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": round(time.time() - started, 1),
        "dataset": str(dataset_dir), "bundles": len(rows), "llm": rows[0]["llm"] if rows else "none",
        "profiles": profiles, "levels": list(LEVELS), "scores": scores, "kpis": kpis, "rows": rows,
    }
    result["markdown"] = to_markdown(result)
    settings.eval_dir.mkdir(parents=True, exist_ok=True)
    (settings.eval_dir / f"{results_name}.json").write_text(json.dumps(result, indent=2))
    (settings.eval_dir / f"{results_name}.md").write_text(result["markdown"])
    return result


def to_markdown(r: dict) -> str:
    s = r["scores"]
    methods = list(s)
    out = [f"# Spectract evaluation ({r['generated_at']})", "",
           f"{r['bundles']} merge requests ({sum(1 for x in r['rows'] if not x['defective'])} correct, "
           f"{sum(1 for x in r['rows'] if x['defective'])} with one planted defect), "
           f"{len(ARTIFACTS)} artifacts each. LLM for checks: `{r['llm']}`.", "",
           "## Trade-off per strictness level and baselines (artifact level)", "",
           "| Method | Missed defects (defective → Trust) | False alarms (clean → Judge) | Trusted artifacts | MRs missed | Correct MRs flagged |",
           "|---|---|---|---|---|---|"]
    for m in methods:
        x = s[m]
        out.append(f"| {method_label(m)} | {x['missed_defects']}/{x['defective_artifacts']} ({x['miss_rate']:.0%}) | "
                   f"{x['false_alarms']}/{x['clean_artifacts']} ({x['false_alarm_rate']:.0%}) | "
                   f"{x['trusted_artifacts']} ({x['trust_rate']:.0%}) | {x['merge_requests_missed']} | "
                   f"{x['correct_merge_requests_flagged']}/{x['correct_merge_requests']} |")
    types = sorted({t for m in methods for t in s[m]["detection_by_type"]})
    out += ["", "## Detection by planted defect type (all defective artifacts sent to Judge)", "",
            "| Defect type | " + " | ".join(map(method_label, methods)) + " |", "|---|" + "---|" * len(methods)]
    for t in types:
        out.append(f"| {t} | " + " | ".join(s[m]["detection_by_type"].get(t, "-") for m in methods) + " |")
    out += ["", "Same, but the defective artifact must also carry at least one concrete finding "
            "(not only a missing-evidence or strictness rule):", "",
            "| Defect type | " + " | ".join(map(method_label, methods)) + " |", "|---|" + "---|" * len(methods)]
    for t in types:
        out.append(f"| {t} | " + " | ".join(s[m]["detection_with_specific_finding_by_type"].get(t, "-") for m in methods) + " |")
    k = r["kpis"]
    out += ["", "## KPIs", "",
            "| KPI | Target | Result | Met |", "|---|---|---|---|"]
    for p, v in k["kpi1_missed_defects_vs_tests_pass_baseline"].items():
        out.append(f"| 1 · planted defects wrongly trusted ({method_label(p)}) | < {v['baseline_missed']} (trust if tests pass) | "
                   f"{v['missed']} | {'yes' if v['met'] else 'no'} |")
    out.append(f"| 2 · artifacts trusted (level {LEAN}) | ≥ 30 % | {k['kpi2_lean_trust_rate']['value']:.0%} | "
               f"{'yes' if k['kpi2_lean_trust_rate']['met'] else 'no'} |")
    out.append("| 3 · trade-off per strictness level | measured for every level | see table above | yes |")
    v4 = k["kpi4_strict_business_rule_and_regression_detection"]
    out.append(f"| 4 · business-rule gaps & broken earlier requirements detected (level {STRICT}) | ≥ 80 % | "
               f"{(v4['value'] or 0):.0%} | {'yes' if v4['met'] else 'no'} |")
    out.append("| 5 · review test | more defects found, similar time | requires participants (study mode in UI) | open |")
    out += ["", "## Per merge request", "", "| Bundle | Defective | " + " | ".join(map(method_label, methods)) + " |",
            "|---|---|" + "---|" * len(methods)]
    for row in r["rows"]:
        cells = []
        for m in methods:
            v = row["methods"].get(m)
            if not v or "error" in v:
                cells.append("-")
                continue
            judged = [a for a in ARTIFACTS if v[a] == "JUDGE"]
            hit = all(a in judged for a in row["defective"]) if row["defective"] else not judged
            cells.append(f"{'✔' if hit else '✘'} {len(judged)}J")
        out.append(f"| {row['bundle']} | {', '.join(row['defective']) or '—'} | " + " | ".join(cells) + " |")
    out += ["", "✔ = all defective artifacts judged (or, for a correct MR, nothing judged); nJ = number of artifacts sent to Judge."]
    return "\n".join(out)


def live_evaluation(items: list[dict]) -> dict:
    """Score stored analyses against human-confirmed answer keys (real pull requests, no re-run).

    items: {"id", "title", "report_json", "bundle_path", "truth": {defective, defect_type, description}}
    """
    from .models import CheckReport
    from .recommend import recommend

    profiles = list(load_profiles())
    rows = []
    for it in items:
        report = CheckReport.model_validate_json(it["report_json"])
        methods: dict[str, dict[str, str]] = {}
        for p in profiles:
            methods[p] = {v.artifact.value: v.decision for v in decide(report, p).verdicts}
        try:  # the baseline needs the agent's own test report; GitHub pull requests usually have none
            if (load_bundle(it["bundle_path"]).meta.get("agent_report") or {}):
                methods["trust_if_tests_pass"] = _trust_if_tests_pass(Path(it["bundle_path"]))
        except Exception:  # noqa: BLE001 - bundle gone: score without the baseline
            pass
        findings_per_artifact: dict[str, int] = defaultdict(int)
        for f in report.findings:
            findings_per_artifact[f.artifact.value] += 1
        truth = it["truth"]
        rows.append({"bundle": it["id"], "title": it.get("title", ""), "task": it["id"], "variant": "real",
                     "defect_type": truth["defect_type"], "defective": truth["defective"],
            "not_applicable": truth.get("not_applicable", []),
                     "description": truth.get("description", ""), "methods": methods,
                     "findings_per_artifact": dict(findings_per_artifact), "llm": report.llm_provider})
    method_names = profiles + (["trust_if_tests_pass"] if any("trust_if_tests_pass" in r["methods"] for r in rows) else [])
    scores = {m: _score(rows, m) for m in method_names}
    return {"bundles": len(rows), "profiles": profiles, "scores": scores, "rows": rows,
            "defective_merge_requests": sum(1 for r in rows if r["defective"]),
            "recommendation": recommend(scores, profiles)}
