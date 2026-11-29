import { useEffect, useState } from "react";
import { api } from "../api";
import type { EvalResult, LiveEval, Profile, Recommendation } from "../types";
import { ARTIFACT_LABEL } from "../components/common";
import { BarList, C, Heatmap, Legend, Scatter, Skeleton, StackedBar, StatTile, VerdictStrip, useTooltip } from "../components/charts";
import { useProject } from "../project";
import type { MRSummary, Project } from "../types";

const METHOD_LABEL: Record<string, string> = {
  strict: "Strict",
  balanced: "Balanced",
  lean: "Lean",
  trust_if_tests_pass: "Trust if tests pass",
  single_ai: "One AI reviews",
};
const METHOD_COLOR: Record<string, string> = {
  strict: C.series[0],
  balanced: C.series[1],
  lean: C.series[2],
  trust_if_tests_pass: C.series[3],
  single_ai: "#aa32be",
};
const ARTIFACTS = ["specification", "plan", "tasks", "code", "tests", "test_results", "documentation"];

type ReviewSummary = Awaited<ReturnType<typeof api.reviewSummary>>;

function rateColor(rate: number): { color: string; ink: string } {
  // one-hue sequential ramp (green) for "share detected"; 0 is a pale neutral
  if (rate >= 0.999) return { color: "#2c8500", ink: "#fff" };
  if (rate >= 0.66) return { color: "#8bbc73", ink: "#0f2e00" };
  if (rate >= 0.33) return { color: "#cae0bf", ink: "#0f2e00" };
  if (rate > 0) return { color: "#eaf3e5", ink: "#0f2e00" };
  return { color: "#f5e6d9", ink: "#7a3b00" };
}

export default function Evaluation() {
  const { project } = useProject();
  if (project?.kind === "github") return <ProjectInsights project={project} />;
  return <DemoEvaluation />;
}

const CHECK_LABEL: Record<string, string> = {
  test_rerun: "Tests fail on re-run",
  regression: "Earlier requirement broken",
  mutation: "Tests miss broken code",
  coverage: "Changed lines untested",
  ac_tested: "Acceptance criterion untested",
  ac_implemented: "Criterion not linked to code",
  test_expectation: "Test expects another outcome",
  business_constants: "Unexplained business value",
  boundaries: "Boundary reversed",
  time_units: "Wrong time unit",
  unrequested: "Unrequested code",
  swallowed_error: "Swallowed error",
  hardcoded_test_value: "Value hard-coded from a test",
  out_of_scope: "Change outside the task",
  skipped_test: "Skipped test",
  assertion_free: "Test without assertion",
  weak_assertion: "Weak assertion",
  mirroring_test: "Test mirrors implementation",
  weakened_test: "Test deleted or weakened",
  spec_ambiguity: "Ambiguous requirement",
  spec_coverage: "Requirement missing from spec",
  spec_numbers: "Requirement value changed",
  spec_contradiction: "Contradicting criteria",
  traceability: "Requirement missing from plan/tasks",
  doc_reference: "Docs name missing code",
  doc_numbers: "Docs state wrong value",
  doc_updated: "Docs not updated",
  agent_report: "Agent misreported tests",
  ruff: "Lint error",
  mypy: "Type error",
  llm_business_fit: "AI: business fit",
  llm_antipatterns: "AI: anti-pattern",
  llm_spec_review: "AI: spec issue",
  llm_doc_review: "AI: docs issue",
};

function ProjectInsights({ project }: { project: Project }) {
  const [mrs, setMrs] = useState<MRSummary[] | null>(null);
  const [profile, setProfile] = useState("balanced");
  useEffect(() => {
    setMrs(null);
    api.list(project.id).then(setMrs).catch(() => setMrs([]));
  }, [project.id]);
  if (!mrs)
    return (
      <main className="page stack">
        <Skeleton lines={2} height={28} />
      </main>
    );
  type Cnt = { judge: number; trust: number; verdicts: Record<string, string> };
  const done = mrs.filter((m) => m.status === "done");
  const counts = (m: MRSummary, p: string) => (m.counts as unknown as Record<string, Cnt>)[p];
  const totals = (p: string) =>
    done.reduce((a, m) => ({ judge: a.judge + (counts(m, p)?.judge ?? 0), trust: a.trust + (counts(m, p)?.trust ?? 0) }), { judge: 0, trust: 0 });
  const checks: Record<string, number> = {};
  done.forEach((m) => {
    const c = (m.counts as unknown as Record<string, Record<string, number>>)._checks ?? {};
    Object.entries(c).forEach(([k, v]) => (checks[k] = (checks[k] ?? 0) + v));
  });
  const topChecks = Object.entries(checks)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 8)
    .map(([k, v]) => ({ label: CHECK_LABEL[k] ?? k, value: v, color: C.judge }));
  const t = totals(profile);
  const ready = done.filter((m) => counts(m, profile)?.judge === 0).length;
  const byArtifact = ARTIFACTS.map((a) => ({
    label: ARTIFACT_LABEL[a],
    value: done.filter((m) => counts(m, profile)?.verdicts[a] === "JUDGE").length,
    color: C.judge,
  }));

  return (
    <main className="page stack">
      <div className="row" style={{ alignItems: "flex-end" }}>
        <div>
          <h1>{project.name}</h1>
          <p className="muted title-sub">
            Project insights across {done.length} analysed pull request{done.length === 1 ? "" : "s"}. Accuracy is measured on the pull requests
            whose answer key you confirmed: open a pull request, let your LLM propose the answer key, then confirm or correct it.
          </p>
        </div>
        <div className="spacer" />
        <div className="segmented">
          {["strict", "balanced", "lean"].map((p) => (
            <button key={p} className={profile === p ? "on" : ""} onClick={() => setProfile(p)} style={{ textTransform: "capitalize" }}>
              {p}
            </button>
          ))}
        </div>
      </div>

      <LiveEvaluation project={project.id} />

      {done.length === 0 ? (
        <div className="card soft">No analysed pull requests yet. They appear here as soon as the first one is analysed.</div>
      ) : (
        <>
          <div className="kpis">
            <StatTile label="Pull requests analysed" value={done.length} sub={`${mrs.length - done.length} in progress`} />
            <StatTile label="Artifacts to judge" value={t.judge} sub={`of ${t.judge + t.trust}`} />
            <StatTile label="Review effort saved" value={`${t.judge + t.trust ? Math.round((t.trust / (t.judge + t.trust)) * 100) : 0}%`} sub={`${profile} profile`} />
            <StatTile label="Ready to merge" value={ready} sub="nothing to judge" />
          </div>
          <div className="grid-2">
            <section className="card stack">
              <div className="section-title" style={{ marginBottom: 0 }}>
                <h2>Judge or trust, per profile</h2>
                <p>how strictness moves the work</p>
              </div>
              {["strict", "balanced", "lean"].map((p) => {
                const x = totals(p);
                return (
                  <div key={p} className="stack-sm">
                    <div className="small soft" style={{ textTransform: "capitalize" }}>
                      {p}
                    </div>
                    <StackedBar
                      segments={[
                        { label: "Judge", value: x.judge, color: C.judge },
                        { label: "Trust", value: x.trust, color: C.trust },
                      ]}
                    />
                  </div>
                );
              })}
            </section>
            <section className="card">
              <div className="section-title">
                <h2>Most frequent concerns</h2>
                <p>medium and high findings</p>
              </div>
              {topChecks.length ? <BarList items={topChecks} /> : <div className="soft">No medium or high findings so far.</div>}
            </section>
          </div>
          <div className="grid-2">
            <section className="card">
              <div className="section-title">
                <h2>Where judgment is needed</h2>
                <p>pull requests in which each artifact goes to Judge</p>
              </div>
              <BarList items={byArtifact} max={Math.max(1, done.length)} />
            </section>
            <section className="card">
              <div className="section-title">
                <h2>Pull requests</h2>
                <p>most work first</p>
              </div>
              <div className="stack-sm">
                {[...done]
                  .sort((a, b) => (counts(b, profile)?.judge ?? 0) - (counts(a, profile)?.judge ?? 0))
                  .slice(0, 10)
                  .map((m) => (
                    <a key={m.id} href={`#/mr/${encodeURIComponent(m.id)}`} className="row pr-row">
                      <span style={{ flex: 1, minWidth: 0 }} className="popover-name">
                        {m.title}
                      </span>
                      <VerdictStrip verdicts={counts(m, profile)?.verdicts} size={12} />
                    </a>
                  ))}
              </div>
            </section>
          </div>
        </>
      )}
    </main>
  );
}

function DemoEvaluation() {
  const [data, setData] = useState<EvalResult | null>(null);
  const [profiles, setProfiles] = useState<Record<string, Profile>>({});
  const [reviews, setReviews] = useState<ReviewSummary | null>(null);
  const [error, setError] = useState("");
  const [method, setMethod] = useState("balanced");
  useEffect(() => {
    api.evaluation().then(setData).catch((e) => setError(String(e)));
    api.profiles().then(setProfiles).catch(() => undefined);
    api.reviewSummary().then(setReviews).catch(() => undefined);
  }, []);

  if (error)
    return (
      <main className="page stack">
        <h1>Evaluation</h1>
        <div className="card">
          No evaluation yet ({error}). Run <code>spectract evaluate</code> in the backend.
        </div>
      </main>
    );
  if (!data)
    return (
      <main className="page stack">
        <Skeleton lines={2} height={28} />
        <div className="kpis">
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="card">
              <Skeleton lines={2} />
            </div>
          ))}
        </div>
      </main>
    );

  const methods = Object.keys(data.scores);
  const types = Array.from(new Set(methods.flatMap((m) => Object.keys(data.scores[m].detection_by_type)))).sort();
  const lean = data.scores.lean;
  const baseline = data.scores.trust_if_tests_pass;
  const k4 = data.kpis.kpi4_strict_business_rule_and_regression_detection;
  const correct = data.rows.filter((r) => r.defective.length === 0).length;

  return (
    <main className="page stack">
      <div>
        <h1>Evaluation</h1>
        <p className="muted title-sub">
          {data.bundles} merge requests ({correct} correct, {data.bundles - correct} with one planted defect) × 7 artifacts. The right answer is
          known by construction. Checks: {data.llm === "none" ? "deterministic only" : data.llm}. Run {data.generated_at}.
        </p>
      </div>

      {data.recommendation && <RecommendationCard rec={data.recommendation} />}

      <div className="kpis">
        <StatTile
          label="KPI 1 · defects wrongly trusted"
          value={
            <span>
              {data.scores.strict.missed_defects} · {data.scores.balanced.missed_defects} · {lean.missed_defects}
            </span>
          }
          sub={`strict · balanced · lean, vs ${baseline.missed_defects} when trusting passing tests`}
        />
        <StatTile label="KPI 2 · trusted under Lean" value={`${Math.round(lean.trust_rate * 100)}%`} sub="target ≥ 30%" />
        <StatTile label="KPI 4 · rule gaps & regressions caught" value={k4.value === null ? "—" : `${Math.round(k4.value * 100)}%`} sub="Strict profile, target ≥ 80%" />
        <StatTile
          label="KPI 5 · review test"
          value={reviews?.total ? `${reviews.total} reviews` : "not run"}
          sub={reviews?.total ? "see the review study below" : "record reviews in study mode"}
        />
      </div>

      <div className="grid-2">
        <section className="card">
          <div className="section-title">
            <h2>KPI 3 · The trade-off</h2>
            <p>each dot is one method; lower left is better</p>
          </div>
          <Scatter
            xLabel="False alarms (clean artifacts sent to Judge)"
            yLabel="Missed defects"
            points={methods.map((m) => ({
              label: METHOD_LABEL[m] ?? m,
              x: data.scores[m].false_alarm_rate,
              y: data.scores[m].miss_rate,
              color: METHOD_COLOR[m] ?? C.neutral,
            }))}
          />
        </section>
        <section className="card stack">
          <div className="section-title" style={{ marginBottom: 0 }}>
            <h2>Review effort saved</h2>
            <p>share of all artifacts trusted</p>
          </div>
          <BarList
            items={methods.map((m) => ({ label: METHOD_LABEL[m] ?? m, value: Math.round(data.scores[m].trust_rate * 100), color: METHOD_COLOR[m] }))}
            max={100}
            format={(v) => `${v}%`}
          />
          <div className="section-title" style={{ marginBottom: 0, marginTop: 8 }}>
            <h2>Defective merge requests let through</h2>
            <p>of {data.bundles - correct}</p>
          </div>
          <BarList
            items={methods.map((m) => ({ label: METHOD_LABEL[m] ?? m, value: data.scores[m].merge_requests_missed, color: METHOD_COLOR[m] }))}
            max={data.bundles - correct}
          />
        </section>
      </div>

      <section className="card">
        <div className="section-title">
          <h2>Detection by planted defect type</h2>
          <p>share of defects whose every affected artifact went to Judge</p>
        </div>
        <Heatmap
          rows={types}
          cols={methods}
          rowLabel={(t) => t.replace(/_/g, " ")}
          colLabel={(m) => METHOD_LABEL[m] ?? m}
          cell={(t, m) => {
            const [hit, total] = (data.scores[m].detection_by_type[t] ?? "0/0").split("/").map(Number);
            const rate = total ? hit / total : 0;
            const { color, ink } = rateColor(rate);
            return { color, ink, text: `${hit}/${total}`, tip: `${METHOD_LABEL[m] ?? m} · ${t.replace(/_/g, " ")}: ${hit} of ${total} detected` };
          }}
        />
      </section>

      <section className="card">
        <div className="section-title">
          <h2>Every merge request, every artifact</h2>
          <p>what one method decided; click a row to open it</p>
          <div className="spacer" />
          <div className="segmented">
            {methods.map((m) => (
              <button key={m} className={method === m ? "on" : ""} onClick={() => setMethod(m)}>
                {METHOD_LABEL[m] ?? m}
              </button>
            ))}
          </div>
        </div>
        <DecisionMatrix data={data} method={method} />
        <div style={{ marginTop: 12 }}>
          <Legend
            items={[
              { label: "defect caught (Judge)", color: C.trust },
              { label: "defect missed (Trust)", color: C.critical },
              { label: "false alarm (clean → Judge)", color: "#feefc3" },
              { label: "clean, trusted", color: "#e2e4e6" },
            ]}
          />
        </div>
      </section>

      <ReviewStudy reviews={reviews} />

      <section className="card flush table-wrap">
        <div className="section-title" style={{ margin: "12px 14px 4px" }}>
          <h2>Numbers</h2>
          <p>the table behind the charts</p>
        </div>
        <table className="nowrap">
          <thead>
            <tr>
              <th>Method</th>
              <th>Missed defects</th>
              <th>False alarms</th>
              <th>Artifacts trusted</th>
              <th>MRs missed</th>
              <th>Correct MRs flagged</th>
            </tr>
          </thead>
          <tbody>
            {methods.map((m) => {
              const s = data.scores[m];
              return (
                <tr key={m}>
                  <td>
                    <span className="row" style={{ gap: 8 }}>
                      <span className="dot" style={{ color: METHOD_COLOR[m] }} />
                      <strong>{METHOD_LABEL[m] ?? m}</strong>
                    </span>
                    {profiles[m] && <div className="muted small">{profiles[m].description}</div>}
                  </td>
                  <td>
                    {s.missed_defects}/{s.defective_artifacts} ({Math.round(s.miss_rate * 100)}%)
                  </td>
                  <td>
                    {s.false_alarms}/{s.clean_artifacts} ({Math.round(s.false_alarm_rate * 100)}%)
                  </td>
                  <td>
                    {s.trusted_artifacts} ({Math.round(s.trust_rate * 100)}%)
                  </td>
                  <td>{s.merge_requests_missed}</td>
                  <td>
                    {s.correct_merge_requests_flagged}/{s.correct_merge_requests}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>
    </main>
  );
}

function DecisionMatrix({ data, method }: { data: EvalResult; method: string }) {
  const { bind, node } = useTooltip();
  return (
    <div className="table-wrap">
      <div className="heatmap" style={{ gridTemplateColumns: `minmax(220px, max-content) repeat(${ARTIFACTS.length}, minmax(40px, 1fr))` }}>
        <span />
        {ARTIFACTS.map((a) => (
          <span key={a} className="heat-col small muted">
            {ARTIFACT_LABEL[a].replace("Specification", "Spec").replace("Documentation", "Docs").replace("Test results", "Results")}
          </span>
        ))}
        {data.rows.map((r) => {
          const v = r.methods[method];
          return (
            <div key={r.bundle} style={{ display: "contents" }}>
              <span className="heat-rowlabel small click" onClick={() => (window.location.hash = `#/mr/${encodeURIComponent(r.bundle)}`)}>
                {r.bundle.replace("-discount", "").replace("-codes", "").replace("-reservation", "").replace("__", " · ")}
              </span>
              {ARTIFACTS.map((a) => {
                const judged = v?.[a] === "JUDGE";
                const defective = r.defective.includes(a);
                const color = defective ? (judged ? C.trust : C.critical) : judged ? "#feefc3" : "#e2e4e6";
                const label = defective ? (judged ? "defect caught" : "defect missed") : judged ? "false alarm" : "clean, trusted";
                return (
                  <span
                    key={a}
                    className="heat-cell"
                    style={{ background: color, height: 22, color: defective ? "#fff" : "#7a3b00" }}
                    {...bind(
                      <span>
                        {r.bundle} · {ARTIFACT_LABEL[a]}: <b>{label}</b>
                        {defective ? ` (${r.description})` : ""}
                      </span>,
                    )}
                  >
                    {defective ? (judged ? "✓" : "✗") : judged ? "!" : ""}
                  </span>
                );
              })}
            </div>
          );
        })}
      </div>
      {node}
    </div>
  );
}

function ReviewStudy({ reviews }: { reviews: ReviewSummary | null }) {
  const w = reviews?.modes.with_spectract;
  const wo = reviews?.modes.without_spectract;
  return (
    <section className="card">
      <div className="section-title">
        <h2>KPI 5 · Review study</h2>
        <p>the same merge requests reviewed with and without Spectract</p>
      </div>
      {!reviews?.total ? (
        <p className="soft">
          No reviews recorded yet. Open a merge request, pick <b>With Spectract</b> or <b>Without</b>, and record a decision at the bottom; the
          time is measured automatically.
        </p>
      ) : (
        <div className="grid-2">
          <div className="stack-sm">
            <div className="small muted">Median time per review</div>
            <BarList
              items={[
                { label: "With Spectract", value: Math.round(w?.median_seconds ?? 0), color: C.series[0], sub: `${w?.reviews ?? 0} reviews` },
                { label: "Without", value: Math.round(wo?.median_seconds ?? 0), color: C.series[1], sub: `${wo?.reviews ?? 0} reviews` },
              ]}
              format={(v) => `${Math.floor(v / 60)}:${String(v % 60).padStart(2, "0")}`}
            />
          </div>
          <div className="stack-sm">
            <div className="small muted">Planted defects found (defective artifacts rejected)</div>
            <BarList
              items={[
                { label: "With Spectract", value: Math.round((w?.catch_rate ?? 0) * 100), color: C.series[0], sub: `${w?.defects_caught ?? 0}/${w?.defective_artifacts ?? 0}` },
                { label: "Without", value: Math.round((wo?.catch_rate ?? 0) * 100), color: C.series[1], sub: `${wo?.defects_caught ?? 0}/${wo?.defective_artifacts ?? 0}` },
              ]}
              max={100}
              format={(v) => `${v}%`}
            />
          </div>
        </div>
      )}
    </section>
  );
}

const pct = (x: number) => `${Math.round(x * 100)} %`;

/** Recommended profile and KPI targets, derived from the scores (never typed in by hand). */
function RecommendationCard({ rec, note }: { rec: Recommendation; note?: string }) {
  if (!rec.profile) return null;
  return (
    <section className="card stack recommendation">
      <div className="section-title" style={{ marginBottom: 0 }}>
        <h2>
          Recommended profile: <span className="rec-profile">{METHOD_LABEL[rec.profile] ?? rec.profile}</span>
        </h2>
        <p>{rec.reason}</p>
      </div>
      <div className="table-wrap">
        <table className="stack-mobile rec-table">
          <thead>
            <tr>
              <th>KPI</th>
              <th>Kick-off target</th>
              <th>Suggested target</th>
              <th>Result</th>
              <th>Why this target</th>
            </tr>
          </thead>
          <tbody>
            {rec.targets.map((t) => (
              <tr key={t.kpi}>
                <td>
                  <b>{t.kpi.toUpperCase().replace("KPI", "KPI ")}</b> · {t.label}
                </td>
                <td className="soft small">{t.kickoff}</td>
                <td>
                  <b>{t.suggested}</b>
                </td>
                <td>
                  {t.met === null ? (
                    <span className="muted small">{t.value}</span>
                  ) : (
                    <span className={`status-chip ${t.met ? "ok" : "error"}`}>
                      {t.met ? "met" : "not met"} · {t.value}
                    </span>
                  )}
                </td>
                <td className="soft small">{t.why}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="muted small">
        {note ?? "Targets are derived from these results: the recommended profile’s result minus a margin for unseen code, rounded to 5 %."}
      </p>
    </section>
  );
}

/** Accuracy on the user's own pull requests with a human-confirmed answer key. */
function LiveEvaluation({ project }: { project: string }) {
  const [live, setLive] = useState<LiveEval | null>(null);
  useEffect(() => {
    setLive(null);
    api.liveEvaluation(project).then(setLive).catch(() => setLive(null));
  }, [project]);
  if (!live) return null;
  if (live.bundles === 0)
    return (
      <section className="card stack">
        <h2>Accuracy on your pull requests</h2>
        <p className="soft">
          No confirmed answer keys yet. Open an analysed pull request, choose <b>Propose with LLM</b> under <i>Answer key</i>, then confirm or correct
          it. Confirmed pull requests are scored here, and the recommended profile and KPI targets follow from them.
        </p>
        <div className="row">
          <span className="chip">{live.unlabelled} analysed, not labelled</span>
          {live.proposed_waiting > 0 && <span className="chip warn">{live.proposed_waiting} proposal(s) waiting for you</span>}
        </div>
      </section>
    );
  const methods = Object.keys(live.scores);
  return (
    <>
      <section className="card stack">
        <div className="section-title" style={{ marginBottom: 0 }}>
          <h2>Accuracy on your pull requests</h2>
          <p>
            {live.bundles} pull request{live.bundles === 1 ? "" : "s"} with a confirmed answer key, {live.defective_merge_requests} of them defective
            {live.proposed_waiting > 0 ? ` · ${live.proposed_waiting} proposal(s) still to confirm` : ""}
          </p>
        </div>
        <div className="table-wrap">
          <table className="stack-mobile">
            <thead>
              <tr>
                <th>Method</th>
                <th>Missed defects</th>
                <th>False alarms</th>
                <th>Artifacts trusted</th>
              </tr>
            </thead>
            <tbody>
              {methods.map((m) => {
                const s = live.scores[m];
                return (
                  <tr key={m}>
                    <td>
                      <b>{METHOD_LABEL[m] ?? m}</b>
                    </td>
                    <td>
                      {s.missed_defects} / {s.defective_artifacts} ({pct(s.miss_rate)})
                    </td>
                    <td>
                      {s.false_alarms} / {s.clean_artifacts} ({pct(s.false_alarm_rate)})
                    </td>
                    <td>{pct(s.trust_rate)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
      <RecommendationCard
        rec={live.recommendation}
        note={
          live.bundles < 10
            ? `Only ${live.bundles} labelled pull request(s): treat these targets as a first estimate and label more for a stable recommendation.`
            : undefined
        }
      />
    </>
  );
}
