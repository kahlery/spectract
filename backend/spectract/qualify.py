"""Model qualification: how well does a bring-your-own model do Spectract's LLM checks?

The configured model runs the full check pipeline (without executing any code) on a small, fixed slice of the
planted-defect set: two correct merge requests and six with a defect that the LLM checks are meant to catch
(business rule, scope creep, anti-pattern, documentation error). Measured:

* JSON/schema compliance: share of calls whose first answer followed the schema, and after the one repair retry
* quote validity: share of LLM findings whose verbatim quote was found in the artifact (others are discarded)
* catch rate: defective artifacts (answer key) that received at least one LLM finding
* false alarms: artifacts of the correct merge requests that received an LLM finding (any severity)
* latency per call and tokens (when the server reports usage)

From that a recommendation: the highest strictness level the model is recommended for. Levels 0-60 never require
LLM checks, so any model is acceptable there (a weak model can only add Judge or miss LLM-only catches; it can
never cause a Trust). Levels 80 and 100 require the LLM checks to have run and lean on their findings, so they
are only recommended when the model meets the thresholds below (documented in README, "Bring your own model").
"""

from __future__ import annotations

import json
import statistics
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from .config import settings
from .evaluation import ARTIFACTS

# Fixed slice of dataset/generated: 2 correct + 6 defects that LLM checks are meant to catch (7 defective artifacts).
QUALIFY_BUNDLES = [
    "T1-loyalty-discount__correct",
    "T2-coupon-codes__correct",
    "T1-loyalty-discount__business_rule",
    "T2-coupon-codes__scope_creep",
    "T1-loyalty-discount__anti_pattern",
    "T3-stock-reservation__anti_pattern",
    "T1-loyalty-discount__doc_error",
    "T2-coupon-codes__doc_error",
]
LLM_CHECKS = ("llm_spec_review", "llm_business_fit", "llm_antipatterns", "llm_doc_review")

# Recommendation thresholds. Rates are shares (0-1); a level is recommended only if every threshold is met.
THRESHOLDS: dict[int, dict[str, float]] = {
    80: {"compliance_after_repair": 0.90, "quote_validity": 0.70, "catch_rate": 0.50, "false_alarm_rate_max": 0.30},
    100: {"compliance_after_repair": 0.95, "first_try_compliance": 0.80, "quote_validity": 0.85, "catch_rate": 0.70,
          "false_alarm_rate_max": 0.20},
}
NOISY_FALSE_ALARMS = 0.50  # above this, levels 20-60 are still safe but expect extra Judge from LLM findings
LEVELS = (0, 20, 40, 60, 80, 100)

_LABELS = {"compliance_after_repair": "JSON/schema compliance after repair", "first_try_compliance":
           "JSON/schema compliance on the first try", "quote_validity": "valid quotes", "catch_rate":
           "planted defects caught by LLM findings", "false_alarm_rate_max": "false alarms on clean artifacts"}


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.0%}"


def recommend_level(m: dict[str, Any]) -> dict[str, Any]:
    """Per-level verdict and the maximum recommended strictness level for qualification metrics `m`."""
    levels: dict[str, dict[str, Any]] = {}
    fa = m.get("false_alarm_rate")
    for lvl in (0, 20, 40, 60):
        if lvl == 0:
            levels[str(lvl)] = {"status": "recommended", "reasons": ["LLM findings are not used at level 0."]}
        elif fa is not None and fa > NOISY_FALSE_ALARMS:
            levels[str(lvl)] = {"status": "noisy", "reasons": [
                f"Safe (LLM checks are not required), but {_pct(fa)} false alarms: expect extra Judge."]}
        else:
            levels[str(lvl)] = {"status": "recommended", "reasons": ["LLM checks are not required at this level."]}
    for lvl in (80, 100):
        failures = []
        for key, threshold in THRESHOLDS[lvl].items():
            if key == "false_alarm_rate_max":
                value = m.get("false_alarm_rate")
                if value is None or value > threshold:
                    failures.append(f"{_LABELS[key]} {_pct(value)} (at most {_pct(threshold)})")
            else:
                value = m.get(key)
                if value is None or value < threshold:
                    failures.append(f"{_LABELS[key]} {_pct(value)} (needs {_pct(threshold)})")
        levels[str(lvl)] = ({"status": "recommended", "reasons": ["All thresholds met."]} if not failures else
                            {"status": "not_recommended", "reasons": failures})
    max_level = 100 if levels["100"]["status"] == "recommended" else 80 if levels["80"]["status"] == "recommended" else 60
    if max_level == 100:
        summary = "Recommended for every strictness level, up to 100."
    elif max_level == 80:
        summary = "Recommended up to level 80. Level 100 is not recommended: " + "; ".join(levels["100"]["reasons"]) + "."
    else:
        summary = ("Recommended up to level 60. Levels 80 and 100 rely on LLM checks and are not recommended: "
                   + "; ".join(levels["80"]["reasons"]) + ".")
    return {"max_level": max_level, "levels": levels, "summary": summary}


def qualify(llm, dataset_dir: Path | None = None, bundles: list[str] | None = None,
            progress: Callable[[int, int, str], None] | None = None) -> dict[str, Any]:
    """Run `llm` on the qualification slice and score it. No code from the bundles is executed."""
    from .pipeline import analyze

    dataset_dir = Path(dataset_dir or settings.dataset_dir)
    names = [n for n in (bundles or QUALIFY_BUNDLES) if (dataset_dir / n / "ground_truth.yaml").exists()]
    if not names:
        raise FileNotFoundError(f"qualification bundles not found in {dataset_dir} (run dataset/build_dataset.py)")
    calls: list[dict] = []
    lock = threading.Lock()

    def record(c: dict) -> None:
        with lock:
            calls.append(c)

    previous = llm.recorder
    llm.recorder = record
    rows = []
    kept = dropped = checks_run = checks_total = 0
    caught = defective_total = clean_total = false_alarms = 0
    try:
        for i, name in enumerate(names):
            if progress:
                progress(i, len(names), name)
            path = dataset_dir / name
            truth = yaml.safe_load((path / "ground_truth.yaml").read_text())
            report = analyze(path, llm=llm, use_cache=False, execute_code=False)
            llm_findings: dict[str, int] = {}
            for f in report.findings:
                if f.kind.value == "llm":
                    llm_findings[f.artifact.value] = llm_findings.get(f.artifact.value, 0) + 1
            for e in report.evidence:
                if e.check in LLM_CHECKS:
                    kept += int(e.metrics.get("kept", 0))
                    dropped += int(e.metrics.get("dropped", 0))
            ran = {e.check for e in report.evidence if e.check in LLM_CHECKS}
            checks_run += len(ran)
            checks_total += len(LLM_CHECKS)
            defective = set(truth.get("defective") or [])
            hit = sorted(a for a in defective if llm_findings.get(a))
            caught += len(hit)
            defective_total += len(defective)
            alarms: list[str] = []
            if not defective:
                alarms = sorted(a for a in ARTIFACTS if llm_findings.get(a))
                clean_total += len(ARTIFACTS)
                false_alarms += len(alarms)
            rows.append({"bundle": name, "defect_type": truth.get("defect_type"), "defective": sorted(defective),
                         "caught": hit, "false_alarms": alarms, "llm_findings": llm_findings,
                         "llm_checks_ran": sorted(ran),
                         "not_run": {n.check: n.reason[:300] for n in report.not_checked if n.check in LLM_CHECKS}})
        if progress:
            progress(len(names), len(names), "")
    finally:
        llm.recorder = previous

    seconds = sorted(c["seconds"] for c in calls)
    prompt_tokens = [c["prompt_tokens"] for c in calls if isinstance(c.get("prompt_tokens"), int)]
    completion_tokens = [c["completion_tokens"] for c in calls if isinstance(c.get("completion_tokens"), int)]
    n = len(calls)
    metrics = {
        "calls": n,
        "first_try_compliance": _rate(sum(c["first_try_ok"] for c in calls), n),
        "compliance_after_repair": _rate(sum(c["ok"] for c in calls), n),
        "repaired_calls": sum(c["repaired"] for c in calls),
        "invalid_after_repair": sum(1 for c in calls if not c["ok"] and c.get("invalid_output")),
        "request_errors": sum(1 for c in calls if not c["ok"] and not c.get("invalid_output")),
        "quotes_kept": kept, "quotes_dropped": dropped, "quote_validity": _rate(kept, kept + dropped),
        "llm_checks_ran": checks_run, "llm_checks_total": checks_total,
        "defective_artifacts": defective_total, "caught": caught, "catch_rate": _rate(caught, defective_total),
        "clean_artifacts": clean_total, "false_alarms": false_alarms, "false_alarm_rate": _rate(false_alarms, clean_total),
        "latency": {"mean": round(statistics.fmean(seconds), 2) if seconds else None,
                    "median": round(statistics.median(seconds), 2) if seconds else None,
                    "p95": round(seconds[min(len(seconds) - 1, int(0.95 * len(seconds)))], 2) if seconds else None,
                    "max": round(seconds[-1], 2) if seconds else None},
        "tokens": ({"prompt": sum(prompt_tokens), "completion": sum(completion_tokens), "calls_reporting": len(prompt_tokens)}
                   if prompt_tokens or completion_tokens else None),
    }
    errors = [c["error"] for c in calls if c.get("error")]
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "provider": llm.name, "check_model": llm.check_model, "link_model": llm.link_model,
        "bundles": names, "metrics": metrics, "rows": rows, "thresholds": {str(k): v for k, v in THRESHOLDS.items()},
        "recommendation": recommend_level(metrics),
        "sample_errors": list(dict.fromkeys(e[:300] for e in errors))[:5],
    }


def to_markdown(r: dict[str, Any]) -> str:
    m, rec = r["metrics"], r["recommendation"]
    lat = m["latency"]
    out = [f"# Model qualification: {r['provider']} · {r['check_model']}", "",
           f"{len(r['bundles'])} planted-defect merge requests, {m['calls']} LLM calls, code not executed.", "",
           "| Metric | Value |", "|---|---|",
           f"| JSON/schema compliance, first try | {_pct(m['first_try_compliance'])} |",
           f"| JSON/schema compliance, after repair | {_pct(m['compliance_after_repair'])} ({m['repaired_calls']} repaired) |",
           f"| Request errors | {m['request_errors']} |",
           f"| Valid quotes | {_pct(m['quote_validity'])} ({m['quotes_kept']} kept, {m['quotes_dropped']} dropped) |",
           f"| Planted defects caught by LLM findings | {m['caught']}/{m['defective_artifacts']} ({_pct(m['catch_rate'])}) |",
           f"| False alarms on clean artifacts | {m['false_alarms']}/{m['clean_artifacts']} ({_pct(m['false_alarm_rate'])}) |",
           f"| Latency per call (mean / p95) | {lat['mean']} s / {lat['p95']} s |",
           f"| Tokens (prompt / completion) | {(m['tokens'] or {}).get('prompt', 'n/a')} / {(m['tokens'] or {}).get('completion', 'n/a')} |",
           "", f"**Recommendation:** {rec['summary']}", "", "| Level | Status | Why |", "|---|---|---|"]
    for lvl in LEVELS:
        v = rec["levels"][str(lvl)]
        out.append(f"| {lvl} | {v['status'].replace('_', ' ')} | {'; '.join(v['reasons'])} |")
    return "\n".join(out)


# ------------------------------------------------------------------ background job (web app)
def start_qualification(config_key: str, cfg: dict[str, Any], user_id: int | None,
                        dataset_dir: Path | None = None) -> int:
    """Start a qualification run in a background thread; returns its id. One run per configuration at a time."""
    from .db import LLMQualificationRow, session
    from .llm.base import client_from_config
    from .workspace import config_fingerprint

    llm = client_from_config(cfg)  # raises for an endpoint the SSRF guard rejects
    if llm is None:
        raise ValueError("this LLM configuration is incomplete (key, base URL or model missing)")
    with session() as db:
        running = db.query(LLMQualificationRow).filter(LLMQualificationRow.config_key == config_key,
                                                       LLMQualificationRow.status == "running").first()
        if running is not None:
            return running.id
        row = LLMQualificationRow(config_key=config_key, fingerprint=config_fingerprint(cfg), model=cfg["check_model"],
                                  user_id=user_id, status="running",
                                  progress={"done": 0, "total": len(QUALIFY_BUNDLES), "current": ""})
        db.add(row)
        db.commit()
        qid = row.id

    def on_progress(done: int, total: int, current: str) -> None:
        with session() as db:
            r = db.get(LLMQualificationRow, qid)
            if r is not None:
                r.progress = {"done": done, "total": total, "current": current}
                db.commit()

    def run() -> None:
        try:
            result = qualify(llm, dataset_dir=dataset_dir, progress=on_progress)
            status, error, payload = "done", None, json.dumps(result)
        except Exception as exc:
            status, error, payload = "error", f"{type(exc).__name__}: {exc}"[:1000], None
        with session() as db:
            r = db.get(LLMQualificationRow, qid)
            if r is not None:
                r.status, r.error, r.result_json = status, error, payload
                r.finished_at = datetime.now(UTC)
                db.commit()

    threading.Thread(target=run, daemon=True, name=f"spectract-qualify-{qid}").start()
    return qid
