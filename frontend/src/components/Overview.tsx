import type { Analysis, Profile } from "../types";
import { ARTIFACT_LABEL, QUESTION_LABEL } from "./common";
import { BarList, C, Heatmap, Meter, StackedBar } from "./charts";
import { atLevel, LEVELS } from "../levels";

const ARTIFACTS = ["specification", "plan", "tasks", "code", "tests", "test_results", "documentation"];
const QUESTIONS = ["business_fit", "technical_soundness", "anti_patterns", "long_term_health"];
const SEV_RANK: Record<string, number> = { info: 0, low: 1, medium: 2, high: 3 };
const STEP_LABEL: Record<string, string> = {
  link: "Tracing",
  spec: "Spec checks",
  tests: "Test re-run",
  impact: "Impact radius",
  mutation: "Mutation testing",
  static: "Static analysis",
  business_fit: "Business fit",
  antipatterns: "Anti-patterns",
  docs: "Docs",
  llm_checks: "LLM checks",
  investigate: "Probe investigator",
};

function metric(analysis: Analysis, check: string, artifact: string, key: string): number | null {
  const e = analysis.report.evidence.find((x) => x.check === check && x.artifact === artifact);
  const v = e?.metrics?.[key];
  return typeof v === "number" ? v : null;
}

export default function Overview({ analysis, profiles, onSelect }: { analysis: Analysis; profiles: Record<string, Profile>; onSelect: (a: string) => void }) {
  const r = analysis.report;
  const verdict = Object.fromEntries(analysis.verdicts.map((v) => [v.artifact, v.decision]));

  // ---- heatmap: worst finding per artifact and question
  const cell = (artifact: string, question: string) => {
    const fs = r.findings.filter((f) => f.artifact === artifact && f.question === question);
    const ev = r.evidence.filter((e) => e.artifact === artifact && e.question === question);
    const worst = fs.reduce((m, f) => Math.max(m, SEV_RANK[f.severity]), -1);
    const failedEv = ev.some((e) => !e.passed);
    if (!fs.length && !ev.length) return { color: "var(--heat-none)", text: "", tip: `${ARTIFACT_LABEL[artifact]} · ${QUESTION_LABEL[question]}: no check covers this` };
    const color = worst === 3 ? "var(--heat-high)" : worst === 2 || failedEv ? "var(--heat-med)" : worst >= 0 ? "var(--heat-low)" : "var(--heat-clean)";
    const text = fs.length ? String(fs.length) : "✓";
    const tip = (
      <span>
        {ARTIFACT_LABEL[artifact]} · {QUESTION_LABEL[question]}: <b>{fs.length} finding(s)</b>
        {worst >= 0 ? `, worst ${["info", "low", "medium", "high"][worst]}` : ""} · {ev.filter((e) => e.passed).length}/{ev.length} checks passed
      </span>
    );
    return { color, text, tip };
  };

  // ---- metrics
  const mutation = metric(analysis, "mutation", "tests", "score");
  const coverage = metric(analysis, "coverage", "code", "changed_line_coverage");
  const regTotal = metric(analysis, "regression", "code", "total");
  const regBroken = metric(analysis, "regression", "code", "broken");
  const acTraced = metric(analysis, "ac_tested", "tests", "traced");
  const acTotal = metric(analysis, "ac_tested", "tests", "total");
  const passed = metric(analysis, "test_rerun", "test_results", "n_passed") ?? 0;
  const failed = (metric(analysis, "test_rerun", "test_results", "n_failed") ?? 0) + (metric(analysis, "test_rerun", "test_results", "n_error") ?? 0);
  const skipped = metric(analysis, "test_rerun", "test_results", "n_skipped") ?? 0;
  const thresholds = (key: "min_mutation_score" | "min_changed_line_coverage") =>
    LEVELS.map((l) => ({ label: String(l), p: atLevel(profiles, l) }))
      .filter(({ p }) => p && p[key] > 0)
      .map(({ label, p }) => ({ label, value: p![key] }));

  const sev = ["high", "medium", "low"].map((s) => ({
    label: s,
    value: r.findings.filter((f) => f.severity === s || (s === "low" && f.severity === "info")).length,
    color: s === "high" ? C.critical : s === "medium" ? C.warn : C.low,
  }));
  const kinds = [
    { label: "Verified", value: r.findings.filter((f) => f.kind === "reproducible").length, color: C.series[0] },
    { label: "Heuristic", value: r.findings.filter((f) => f.kind === "heuristic").length, color: C.series[3] },
    { label: "AI check", value: r.findings.filter((f) => f.kind === "llm").length, color: C.series[1] },
  ];
  const steps = Object.entries(r.timings)
    .filter(([, s]) => s > 0.05)
    .map(([k, s], i) => ({ label: STEP_LABEL[k] ?? k, value: Math.round(s * 10) / 10, color: C.series[i % 6] }));
  const totalSeconds = Object.values(r.timings).reduce((a, b) => a + b, 0);

  return (
    <div className="stack">
      <div className="grid-2">
        <section className="card">
          <div className="section-title">
            <h2>Four questions × artifacts</h2>
            <p>number of findings · click a row to open it</p>
          </div>
          <Heatmap
            rows={ARTIFACTS}
            cols={QUESTIONS}
            rowLabel={(a) => (
              <span className="row" style={{ gap: 8 }}>
                <span className="dot" style={{ color: verdict[a] === "JUDGE" ? C.judge : C.trust }} />
                {ARTIFACT_LABEL[a]}
              </span>
            )}
            colLabel={(q) => QUESTION_LABEL[q].split(" ")[0]}
            cell={cell}
            onRowClick={onSelect}
          />
          <div className="legend" style={{ marginTop: 12 }}>
            <span><i style={{ background: "var(--heat-high)" }} />high finding</span>
            <span><i style={{ background: "var(--heat-med)" }} />medium or failed check</span>
            <span><i style={{ background: "var(--heat-low)" }} />low only</span>
            <span><i style={{ background: "var(--heat-clean)" }} />checked, clean</span>
          </div>
        </section>

        <section className="card stack">
          <div className="section-title" style={{ marginBottom: 0 }}>
            <h2>Evidence strength</h2>
            <p>{r.code_executed === false ? "measurements that need running code are not taken on this server" : "markers show what each strictness level requires"}</p>
          </div>
          <Meter
            label="Mutation score: tests notice broken code"
            value={mutation}
            thresholds={thresholds("min_mutation_score")}
            hint={`${metric(analysis, "mutation", "tests", "killed") ?? "?"} of ${metric(analysis, "mutation", "tests", "total") ?? "?"} deliberately broken versions detected`}
          />
          <Meter label="Changed lines covered by tests" value={coverage} thresholds={thresholds("min_changed_line_coverage")} />
          <Meter
            label="Acceptance criteria with a traced test"
            value={acTotal ? (acTraced ?? 0) / acTotal : null}
            display={acTotal ? `${acTraced}/${acTotal}` : undefined}
            color={acTotal && acTraced === acTotal ? C.trust : C.judge}
          />
          <Meter
            label="Earlier requirements still working"
            value={regTotal ? (regTotal - (regBroken ?? 0)) / regTotal : null}
            display={regTotal ? `${regTotal - (regBroken ?? 0)}/${regTotal}` : r.code_executed === false ? "not run" : "not registered"}
            color={regBroken ? C.judge : C.trust}
          />
        </section>
      </div>

      <div className="grid-3">
        <section className="card">
          <div className="section-title">
            <h2>Test re-run</h2>
            <p>by Spectract, not the agent</p>
          </div>
          {r.code_executed === false ? (
            <p className="soft small">
              Not run: this server never executes merge-request code. Test strength comes from reading the tests (traced acceptance criteria,
              assertions, anti-patterns) and from the LLM checks.
            </p>
          ) : (
            <StackedBar
              segments={[
                { label: "passed", value: passed, color: C.trust },
                { label: "failed", value: failed, color: C.critical },
                { label: "skipped", value: skipped, color: C.neutral },
              ]}
            />
          )}
        </section>
        <section className="card">
          <div className="section-title">
            <h2>Findings</h2>
            <p>{r.findings.length} in total</p>
          </div>
          <BarList items={sev} />
          <div style={{ marginTop: 14 }}>
            <StackedBar segments={kinds} height={10} />
          </div>
        </section>
        <section className="card">
          <div className="section-title">
            <h2>Analysis time</h2>
            <p>{totalSeconds.toFixed(1)} s per step</p>
          </div>
          <StackedBar segments={steps} format={(v) => `${v}s`} />
          {r.llm_usage && r.llm_usage.calls > 0 && (
            <div className="muted small" style={{ marginTop: 10 }}>
              LLM usage: {r.llm_usage.total_tokens.toLocaleString()} tokens ({r.llm_usage.calls} calls
              {r.llm_usage.reasoning_tokens > 0 ? `, ${r.llm_usage.reasoning_tokens.toLocaleString()} reasoning` : ""}
              {r.llm_usage.estimated_cost_usd > 0 ? ` · ~$${r.llm_usage.estimated_cost_usd.toFixed(4)}` : ""})
            </div>
          )}
        </section>
      </div>

      {r.impact && (
        <section className="card stack-sm">
          <div className="row">
            <div className="section-title" style={{ marginBottom: 0 }}>
              <h2>Change impact radius ({r.impact.mode})</h2>
              <p>
                {r.impact.changed_symbols.length} changed symbol(s) · {r.impact.impacted_tests.length} impacted test(s) ·{" "}
                {r.impact.undeclared_impacts.length} undeclared impact(s)
              </p>
            </div>
            <div className="spacer" />
            <span className={`badge ${r.impact.undeclared_impacts.length ? "judge" : "trust"}`}>
              {r.impact.undeclared_impacts.length ? `${r.impact.undeclared_impacts.length} undeclared` : "scoped"}
            </span>
          </div>
          {r.impact.undeclared_impacts.length > 0 && (
            <div className="stack-sm">
              {r.impact.undeclared_impacts.map((u, i) => (
                <div key={i} className="finding medium">
                  <div className="row small" style={{ gap: 8 }}>
                    <span className="mono bold">{u.path}:{u.symbol}</span>
                    <span className="kind">{u.evidence_kind}</span>
                    {u.impacted_requirements.length > 0 && (
                      <span>earlier reqs: <span className="mono">{u.impacted_requirements.join(", ")}</span></span>
                    )}
                  </div>
                  <div className="small soft">
                    Impacted tests ({u.impacted_tests.length}): <span className="mono">{u.impacted_tests.slice(0, 4).join(", ")}{u.impacted_tests.length > 4 ? ` +${u.impacted_tests.length - 4} more` : ""}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
          {r.impact.recommended_tests.length > 0 && (
            <div className="small soft">
              <strong>Recommended tests to run ({r.impact.recommended_tests.length}):</strong>{" "}
              <span className="mono">
                {r.impact.recommended_tests.slice(0, 6).join(", ")}
                {r.impact.recommended_tests.length > 6 ? ` (+${r.impact.recommended_tests.length - 6} more)` : ""}
              </span>
            </div>
          )}
          {r.impact.blind_spots.length > 0 && (
            <div className="small muted">
              Blind spots: {r.impact.blind_spots.join(" · ")}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
