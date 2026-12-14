import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import type { Analysis, AnswerKey, Artifacts, CommitComment, MRDetail, Profile, Verdict } from "../types";
import Overview from "../components/Overview";
import { useUser } from "../auth";
import { Skeleton, VerdictStrip } from "../components/charts";
import { ARTIFACT_LABEL, Diff, formatSeconds, KindTag, QUESTION_HINT, QUESTION_LABEL, VerdictBadge } from "../components/common";
import StrictnessSlider from "../components/StrictnessSlider";
import { atLevel, LEVEL_DESCRIPTION, levelName, useLevel } from "../levels";

const QUESTIONS = ["business_fit", "technical_soundness", "anti_patterns", "long_term_health"];
const TRACE_COLUMNS = ["specification", "plan", "tasks", "code", "tests", "documentation"];

type Mode = "with_spectract" | "without_spectract";

export default function Review({ id }: { id: string }) {
  const [level, setLevel] = useLevel();
  const [mode, setMode] = useState<Mode>("with_spectract");
  const [detail, setDetail] = useState<MRDetail | null>(null);
  const [artifacts, setArtifacts] = useState<Artifacts | null>(null);
  const [profiles, setProfiles] = useState<Record<string, Profile>>({});
  const [selected, setSelected] = useState<string>("");
  const [tab, setTab] = useState<"overview" | "artifacts" | "trace" | "summary" | "search">("overview");
  const [error, setError] = useState("");
  const [tick, setTick] = useState(0);

  useEffect(() => {
    api.profiles().then(setProfiles).catch(() => undefined);
    api.artifacts(id).then(setArtifacts).catch((e) => setError(String(e)));
  }, [id]);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    const load = () =>
      api
        .get(id, level)
        .then((d) => {
          setDetail(d);
          if (d.status !== "done" && d.status !== "error") timer = setTimeout(load, 2000);
        })
        .catch((e) => setError(String(e)));
    load();
    return () => clearTimeout(timer);
  }, [id, level, tick]);

  const analysis = detail?.analysis ?? null;
  const verdicts = useMemo(() => {
    if (!analysis) return [];
    return [...analysis.verdicts].sort((a, b) => (a.decision === b.decision ? 0 : a.decision === "JUDGE" ? -1 : 1));
  }, [analysis]);

  useEffect(() => {
    if (verdicts.length && !verdicts.find((v) => v.artifact === selected)) setSelected(verdicts[0].artifact);
  }, [verdicts, selected]);

  if (error) return <main className="page error">{error}</main>;
  if (!detail)
    return (
      <main className="page stack">
        <Skeleton lines={2} height={28} />
        <div className="card">
          <Skeleton lines={5} />
        </div>
      </main>
    );

  const verdict = verdicts.find((v) => v.artifact === selected);
  const allArtifacts = verdicts.length
    ? verdicts.map((v) => v.artifact)
    : ["specification", "plan", "tasks", "code", "tests", "test_results", "documentation"];

  return (
    <main className="page stack">
      <div className="row">
        <a href="#/mrs">← Merge requests</a>
      </div>
      <div className="row" style={{ alignItems: "flex-start" }}>
        <div>
          <h1>{detail.title}</h1>
          <div className="muted small title-sub row" style={{ gap: 12 }}>
            {detail.source === "github" && detail.pr_url ? (
              <a href={detail.pr_url} target="_blank" rel="noreferrer">
                {detail.repo} #{detail.pr_number} · {detail.head_sha?.slice(0, 7)}
              </a>
            ) : (
              <span>{detail.id}</span>
            )}
            {detail.analysis && <span>checks: {detail.analysis.report.llm_provider === "none" ? "deterministic only" : detail.analysis.report.llm_provider}</span>}
            {detail.status === "done" && (
              <button className="small" onClick={() => api.analyze(id).then(() => setTick((t) => t + 1))}>
                Re-run analysis
              </button>
            )}
          </div>
        </div>
        <div className="spacer" />
        <div className="stack" style={{ textAlign: "right" }}>
          <div className="row" style={{ justifyContent: "flex-end" }}>
            <span className="muted small">Review study</span>
            <div className="segmented">
              <button className={mode === "with_spectract" ? "on" : ""} onClick={() => setMode("with_spectract")}>
                With Spectract
              </button>
              <button className={mode === "without_spectract" ? "on" : ""} onClick={() => setMode("without_spectract")}>
                Without
              </button>
            </div>
          </div>
          {mode === "with_spectract" && (
            <div className="row" style={{ justifyContent: "flex-end" }}>
              <StrictnessSlider value={level} onChange={setLevel} profiles={profiles} />
            </div>
          )}
        </div>
      </div>

      {artifacts && <MRDescription text={artifacts.texts.mr ?? ""} title={detail.title} />}
      <CommitCommentsCard
        id={id}
        headSha={detail.head_sha}
        onReanalyze={() => api.analyze(id).then(() => setTick((t) => t + 1))}
      />
      <AnswerKeyCard id={id} answerKey={detail.answer_key ?? null} analysed={detail.status === "done"} onChange={() => setTick((t) => t + 1)} />

      {detail.status !== "done" && (
        <div className="card muted">
          {detail.status === "error" ? <span className="error">Analysis failed: {detail.error}</span> : `Status: ${detail.status}…`}
          {!["analyzing", "queued"].includes(detail.status) && (
            <button style={{ marginLeft: 12 }} onClick={() => api.analyze(id).then(() => setTick((t) => t + 1))}>
              Analyze
            </button>
          )}
        </div>
      )}

      {mode === "with_spectract" && analysis && (
        <>
          <MergeBanner analysis={analysis} level={level} profile={atLevel(profiles, level)} />
          <div className="tabs">
            {(["overview", "artifacts", "trace", "summary", "search"] as const).map((t) => (
              <button key={t} className={tab === t ? "on" : ""} onClick={() => setTab(t)}>
                {{ overview: "Overview", artifacts: "Artifacts", trace: "Requirement trace", summary: "Merge summary", search: "Search" }[t]}
              </button>
            ))}
          </div>
          {tab === "overview" && (
            <Overview
              analysis={analysis}
              profiles={profiles}
              onSelect={(a) => {
                setSelected(a);
                setTab("artifacts");
              }}
            />
          )}
          {tab === "artifacts" && (
            <div className="review-grid">
              <div className="artifact-list">
                {verdicts.map((v) => (
                  <button
                    key={v.artifact}
                    className={`artifact-item ${selected === v.artifact ? "selected" : ""}`}
                    onClick={() => setSelected(v.artifact)}
                  >
                    <div style={{ flex: 1 }}>
                      <div className="name">{ARTIFACT_LABEL[v.artifact]}</div>
                      <div className="sub">
                        {v.decision === "JUDGE"
                          ? `${v.reasons.length} reason(s) to judge`
                          : `${v.trust_basis.length} piece(s) of evidence`}
                      </div>
                    </div>
                    <VerdictBadge decision={v.decision} />
                  </button>
                ))}
              </div>
              {verdict && <ArtifactPanel verdict={verdict} artifacts={artifacts} analysis={analysis} />}
            </div>
          )}
          {tab === "trace" && <TraceMatrix analysis={analysis} />}
          {tab === "summary" && (
            <div className="card md">{analysis.summary_markdown}</div>
          )}
          {tab === "search" && <Search id={id} />}
        </>
      )}

      {mode === "without_spectract" && <PlainArtifacts artifacts={artifacts} />}

      <ReviewForm key={`${id}-${mode}`} id={id} mode={mode} level={level} artifacts={allArtifacts} verdicts={mode === "with_spectract" ? verdicts : []} />
    </main>
  );
}

function MergeBanner({ analysis, level, profile }: { analysis: Analysis; level: number; profile?: Profile }) {
  const judge = analysis.verdicts.filter((v) => v.decision === "JUDGE").length;
  const trust = analysis.verdicts.length - judge;
  const kind = analysis.merge_recommendation === "JUDGE" ? "judge" : "trust";
  const verdicts = Object.fromEntries(analysis.verdicts.map((v) => [v.artifact, v.decision]));
  return (
    <div className={`banner ${kind}`}>
      <div className="row">
        <VerdictBadge decision={analysis.merge_recommendation} />
        <strong style={{ fontSize: 15 }}>
          {judge === 0
            ? level === 0
              ? "No proven failure in any artifact."
              : "Every artifact is backed by reproducible evidence."
            : `${judge} of ${analysis.verdicts.length} artifacts need your judgment; ${trust} can be trusted.`}
        </strong>
        <div className="spacer" />
        <VerdictStrip verdicts={verdicts} size={18} />
      </div>
      <div className="small soft" style={{ marginTop: 8 }}>
        Strictness {level} ({profile?.name ?? levelName(level)}): {profile?.description ?? LEVEL_DESCRIPTION[level]} AI checks can only flag;{" "}
        {level === 0
          ? "at this level trust only means that no proven failure was found."
          : "trust always rests on evidence Spectract reproduced itself."}{" "}
        You make the merge decision.
      </div>
    </div>
  );
}

function ArtifactPanel({ verdict, artifacts, analysis }: { verdict: Verdict; artifacts: Artifacts | null; analysis: Analysis }) {
  return (
    <div className="stack">
      <div className="card stack">
        <div className="row">
          <h2>{ARTIFACT_LABEL[verdict.artifact]}</h2>
          <VerdictBadge decision={verdict.decision} />
        </div>
        {verdict.reasons.length > 0 && (
          <div>
            <h3 style={{ marginBottom: 4 }}>Why a human must judge it</h3>
            <ul style={{ margin: 0, paddingLeft: 18 }}>
              {verdict.reasons.map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
          </div>
        )}
        {verdict.trust_basis.length > 0 && (
          <div>
            <h3 style={{ marginBottom: 4 }}>Reproducible evidence</h3>
            <ul style={{ margin: 0, paddingLeft: 18 }}>
              {verdict.trust_basis.map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
          </div>
        )}
      </div>

      <div className="questions">
        {QUESTIONS.map((q) => {
          const ev = verdict.evidence.filter((e) => e.question === q);
          const fs = verdict.findings.filter((f) => f.question === q);
          return (
            <div key={q} className="card question">
              <h3>
                {QUESTION_LABEL[q]}
                {(ev.length > 0 || fs.length > 0) &&
                  (fs.some((f) => f.severity === "high") || ev.some((e) => !e.passed) ? (
                    <span className="badge judge">concerns</span>
                  ) : (
                    <span className="badge trust">ok</span>
                  ))}
              </h3>
              <div className="muted small" style={{ marginBottom: 6 }}>
                {QUESTION_HINT[q]}
              </div>
              {ev.length === 0 && fs.length === 0 && <div className="muted small">No check covers this question for this artifact.</div>}
              {ev.map((e, i) => (
                <div className="ev" key={i}>
                  <span className={`icon ${e.passed ? "ok" : "bad"}`}>{e.passed ? "✓" : "!"}</span>
                  <span>
                    {e.summary} <KindTag kind={e.kind} />
                  </span>
                </div>
              ))}
              {fs.map((f, i) => (
                <div key={i} className={`finding ${f.severity}`}>
                  <div className="row" style={{ gap: 6 }}>
                    <span className={`sev ${f.severity}`}>{f.severity}</span>
                    <KindTag kind={f.kind} />
                    {f.evidence_type === "probe" && <span className="kind">failing probe</span>}
                    {f.location && <span className="mono small muted">{f.location}</span>}
                  </div>
                  <div>{f.message}</div>
                  {f.quote && <div className="quote">{f.quote}</div>}
                  {f.probe_code && (
                    <details style={{ marginTop: 6 }}>
                      <summary className="small" style={{ cursor: "pointer" }}>View failing probe test</summary>
                      <pre className="code" style={{ marginTop: 6, overflowX: "auto" }}>{f.probe_code}</pre>
                      {f.probe_output && (
                        <pre className="code" style={{ marginTop: 6, overflowX: "auto" }}>{f.probe_output}</pre>
                      )}
                    </details>
                  )}
                </div>
              ))}
            </div>
          );
        })}
      </div>

      {verdict.not_checked.length > 0 && (
        <div className="card">
          <h3 style={{ marginBottom: 6 }}>Not checked</h3>
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            {verdict.not_checked.map((n, i) => (
              <li key={i}>
                <span className="mono small">{n.check}</span>: {n.reason}
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="card">
        <h3 style={{ marginBottom: 8 }}>Content</h3>
        <ArtifactContent artifact={verdict.artifact} artifacts={artifacts} analysis={analysis} />
      </div>
    </div>
  );
}

function ArtifactContent({ artifact, artifacts, analysis }: { artifact: string; artifacts: Artifacts | null; analysis?: Analysis }) {
  if (!artifacts) return <div className="muted">Loading…</div>;
  const files = Object.entries(artifacts.files);
  const textFor: Record<string, string> = { specification: "spec", plan: "plan", tasks: "tasks" };
  if (textFor[artifact]) {
    return (
      <div className="stack">
        {artifact === "specification" && (
          <>
            <div className="muted small">Business requirements (written by a human)</div>
            <pre className="code">{artifacts.texts.requirements}</pre>
            <div className="muted small">Generated specification</div>
          </>
        )}
        <pre className="code">{artifacts.texts[textFor[artifact]] || "(empty)"}</pre>
      </div>
    );
  }
  if (artifact === "test_results") {
    const rerun = analysis?.report.evidence.find((e) => e.check === "test_rerun");
    return (
      <div className="stack">
        <div>
          <strong>Reported by the agent:</strong> <span className="mono">{JSON.stringify(artifacts.agent_report)}</span>
        </div>
        {rerun && (
          <div>
            <strong>Re-run by Spectract:</strong> {rerun.summary}
          </div>
        )}
        <div className="muted small">Tests of earlier requirements re-run by the verification gate: {artifacts.regression_tests.join(", ") || "none"}</div>
      </div>
    );
  }
  const kind = artifact === "code" ? "source" : artifact === "tests" ? "test" : artifact === "documentation" ? "doc" : "";
  const selected = files.filter(([, f]) => f.kind === kind);
  if (artifact === "merge_request") return <pre className="code">{artifacts.texts.mr}</pre>;
  if (!selected.length) return <div className="muted">No changed files of this kind.</div>;
  return (
    <div className="stack">
      {selected.map(([path, f]) => (
        <div key={path}>
          <div className="mono small" style={{ marginBottom: 4 }}>
            {path} {f.base === null && <span className="badge neutral">new</span>}
          </div>
          <Diff text={f.diff || f.head || ""} />
        </div>
      ))}
    </div>
  );
}

function PlainArtifacts({ artifacts }: { artifacts: Artifacts | null }) {
  const [tab, setTab] = useState("specification");
  const tabs = ["specification", "plan", "tasks", "code", "tests", "test_results", "documentation", "merge_request"];
  return (
    <div className="card">
      <div className="muted small" style={{ marginBottom: 8 }}>
        Study mode without Spectract: the raw artifacts only, as a reviewer would see them in a merge request.
      </div>
      <div className="tabs">
        {tabs.map((t) => (
          <button key={t} className={tab === t ? "on" : ""} onClick={() => setTab(t)}>
            {ARTIFACT_LABEL[t]}
          </button>
        ))}
      </div>
      <ArtifactContent artifact={tab} artifacts={artifacts} />
    </div>
  );
}

function TraceMatrix({ analysis }: { analysis: Analysis }) {
  const reqs = analysis.report.requirements;
  const cell = (rid: string, col: string) => {
    const links = analysis.report.trace.filter((t) => t.requirement_id === rid && t.artifact === col && t.confirmed !== false);
    if (links.some((l) => l.method === "explicit" || l.method === "llm"))
      return <span className="yes" title={links.map((l) => `${l.method}: ${l.location}`).join("\n")}>✓</span>;
    if (links.length)
      return (
        <span className="soft" title={links.map((l) => `similarity ${l.score}: ${l.location}`).join("\n")}>
          ≈
        </span>
      );
    return <span className="no">✗</span>;
  };
  return (
    <div className="card table-wrap">
      <div className="muted small" style={{ marginBottom: 8 }}>
        ✓ explicit or AI-confirmed link · ≈ semantic similarity only · ✗ no link. Hover a cell for locations. Product owners: this is
        what was asked for, and where it is implemented and tested.
      </div>
      <table className="matrix">
        <thead>
          <tr>
            <th>Requirement</th>
            {TRACE_COLUMNS.map((c) => (
              <th key={c}>{ARTIFACT_LABEL[c]}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {reqs.map((r) => (
            <tr key={r.id}>
              <td style={{ paddingLeft: r.kind === "AC" ? 24 : r.kind === "FR" ? 12 : 6 }}>
                <span className="mono">{r.id}</span> <span className="small">{r.text}</span>
              </td>
              {TRACE_COLUMNS.map((c) => (
                <td key={c}>{r.kind !== "BR" && c === "specification" ? <span className="muted">def.</span> : cell(r.id, c)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Search({ id }: { id: string }) {
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<{ artifact: string; location: string; content: string; score: number }[]>([]);
  const run = () => q && api.search(id, q).then(setHits);
  return (
    <div className="card stack">
      <div className="row">
        <input style={{ flex: 1 }} value={q} placeholder="e.g. gift cards, discount cap, expiry" onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && run()} />
        <button onClick={run}>Search artifacts</button>
      </div>
      {hits.map((h, i) => (
        <div key={i} className="finding">
          <div className="row small">
            <strong>{ARTIFACT_LABEL[h.artifact]}</strong>
            <span className="mono muted">{h.location}</span>
            <span className="muted">similarity {h.score}</span>
          </div>
          <div className="quote">{h.content.slice(0, 400)}</div>
        </div>
      ))}
    </div>
  );
}

function ReviewForm({ id, mode, level, artifacts, verdicts }: { id: string; mode: Mode; level: number; artifacts: string[]; verdicts: Verdict[] }) {
  const start = useRef(Date.now());
  const [now, setNow] = useState(Date.now());
  const account = useUser();
  const [reviewer, setReviewer] = useState(() => localStorageGet("spectract.reviewer") || account?.name || "");
  const [decisions, setDecisions] = useState<Record<string, { decision: "approve" | "reject" | "skipped"; note: string }>>({});
  const [merge, setMerge] = useState<"approve" | "request_changes">("request_changes");
  const [defects, setDefects] = useState("");
  const [saved, setSaved] = useState<string>("");

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);

  const seconds = (now - start.current) / 1000;
  const submit = async () => {
    localStorageSet("spectract.reviewer", reviewer);
    const body = {
      reviewer,
      mode,
      profile: level,
      merge_decision: merge,
      defects_found: defects,
      seconds: (Date.now() - start.current) / 1000,
      decisions: Object.fromEntries(
        artifacts.map((a) => [a, { decision: decisions[a]?.decision ?? "skipped", note: decisions[a]?.note ?? "", seconds: 0 }]),
      ),
    };
    try {
      const res = await api.review(id, body);
      setSaved(`Saved review #${res.id} after ${formatSeconds(body.seconds)}.`);
    } catch (e) {
      setSaved(String(e));
    }
  };

  return (
    <div className="card stack">
      <div className="row">
        <h2>Your decision</h2>
        <span className="muted small">
          time on this review: <span className="timer">{formatSeconds(seconds)}</span>
        </span>
        <div className="spacer" />
        <input placeholder="reviewer name or id" value={reviewer} onChange={(e) => setReviewer(e.target.value)} />
      </div>
      <div className="table-wrap">
        <table className="stack-mobile decision-table">
          <thead>
            <tr>
              <th>Artifact</th>
              {verdicts.length > 0 && <th>Spectract</th>}
              <th>Your decision</th>
              <th>Note</th>
            </tr>
          </thead>
          <tbody>
            {artifacts.map((a) => (
              <tr key={a}>
                <td>{ARTIFACT_LABEL[a]}</td>
                {verdicts.length > 0 && (
                  <td>
                    <VerdictBadge decision={verdicts.find((v) => v.artifact === a)?.decision ?? null} />
                  </td>
                )}
                <td>
                  <select
                    value={decisions[a]?.decision ?? "skipped"}
                    onChange={(e) => setDecisions({ ...decisions, [a]: { note: decisions[a]?.note ?? "", decision: e.target.value as "approve" } })}
                  >
                    <option value="skipped">not reviewed</option>
                    <option value="approve">approve</option>
                    <option value="reject">reject (defect)</option>
                  </select>
                </td>
                <td>
                  <input
                    style={{ width: "100%" }}
                    value={decisions[a]?.note ?? ""}
                    onChange={(e) => setDecisions({ ...decisions, [a]: { decision: decisions[a]?.decision ?? "skipped", note: e.target.value } })}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <textarea placeholder="Defects you found (one per line)" value={defects} onChange={(e) => setDefects(e.target.value)} />
      <div className="row">
        <span>Merge decision:</span>
        <div className="segmented">
          <button className={merge === "approve" ? "on" : ""} onClick={() => setMerge("approve")}>
            Approve merge
          </button>
          <button className={merge === "request_changes" ? "on" : ""} onClick={() => setMerge("request_changes")}>
            Request changes
          </button>
        </div>
        <div className="spacer" />
        <span className="muted small">{saved}</span>
        <button className="primary" onClick={submit} disabled={!reviewer}>
          Record decision
        </button>
      </div>
    </div>
  );
}

function localStorageGet(key: string): string {
  try {
    return window.localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

function localStorageSet(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    /* ignore */
  }
}

/**
 * The merge request's own description (mr.md, or the PR body for GitHub pull requests), shown under the title.
 * A light Markdown subset is rendered as React elements (headings, bullet lists, `code`, **bold**); nothing is
 * injected as HTML. Long descriptions start collapsed.
 */
function MRDescription({ text, title }: { text: string; title: string }) {
  const [expanded, setExpanded] = useState(false);
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  // the first heading usually repeats the title shown above
  if (lines.length && /^#\s+/.test(lines[0]) && lines[0].replace(/^#\s+/, "").trim() === title.trim()) lines.shift();
  while (lines.length && !lines[0].trim()) lines.shift();
  while (lines.length && !lines[lines.length - 1].trim()) lines.pop();
  if (!lines.length) {
    return (
      <section className="card mr-description">
        <h3>Description</h3>
        <p className="muted small">This merge request has no description.</p>
      </section>
    );
  }
  const LIMIT = 10;
  const long = lines.length > LIMIT + 2;
  const shown = long && !expanded ? lines.slice(0, LIMIT) : lines;

  const blocks: JSX.Element[] = [];
  let list: string[] = [];
  let para: string[] = [];
  const flush = () => {
    if (para.length) blocks.push(<p key={`p${blocks.length}`}>{inline(para.join(" "))}</p>);
    if (list.length) blocks.push(<ul key={`u${blocks.length}`}>{list.map((li, i) => <li key={i}>{inline(li)}</li>)}</ul>);
    para = [];
    list = [];
  };
  for (const raw of shown) {
    const line = raw.trimEnd();
    const bullet = line.match(/^\s*[-*+]\s+(.*)$/);
    const heading = line.match(/^#{1,6}\s+(.*)$/);
    if (!line.trim()) flush();
    else if (heading) { flush(); blocks.push(<h4 key={`h${blocks.length}`}>{inline(heading[1])}</h4>); }
    else if (bullet) { if (para.length) flush(); list.push(bullet[1]); }
    else { if (list.length) flush(); para.push(line.trim()); }
  }
  flush();

  return (
    <section className="card mr-description">
      <h3>Description</h3>
      <div className={`mr-description-body${long && !expanded ? " clipped" : ""}`}>{blocks}</div>
      {long && (
        <button className="linklike small" onClick={() => setExpanded((v) => !v)}>
          {expanded ? "Show less" : `Show all ${lines.length} lines`}
        </button>
      )}
    </section>
  );
}

/** `code` and **bold** inside one line, as React elements. */
function inline(text: string): (string | JSX.Element)[] {
  const out: (string | JSX.Element)[] = [];
  const re = /(`[^`]+`|\*\*[^*]+\*\*)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const tok = m[0];
    out.push(tok.startsWith("`") ? <code key={m.index}>{tok.slice(1, -1)}</code> : <b key={m.index}>{tok.slice(2, -2)}</b>);
    last = m.index + tok.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

const DECIDED = ["specification", "plan", "tasks", "code", "tests", "test_results", "documentation"];
const DEFECT_TYPES: Record<string, string> = {
  none: "No defect",
  business_rule: "Misread business rule",
  ambiguous_spec: "Ambiguous specification",
  weak_test: "Weak tests",
  anti_pattern: "AI anti-pattern",
  regression: "Broken earlier requirement",
  code_bug: "Code bug",
  doc_error: "Documentation error",
  scope_creep: "Scope creep",
  false_report: "False test report",
  other: "Other",
};

/**
 * The answer key the evaluation scores Spectract against. The user's LLM proposes it (every defect quoted from
 * the artifacts); only a human-confirmed key counts, so AI never grades AI on its own.
 */
function AnswerKeyCard({ id, answerKey, analysed, onChange }: { id: string; answerKey: AnswerKey | null; analysed: boolean; onChange: () => void }) {
  const [editing, setEditing] = useState(false);
  const [defective, setDefective] = useState<string[]>(answerKey?.defective ?? []);
  const [type, setType] = useState(answerKey?.defect_type ?? "none");
  const [desc, setDesc] = useState(answerKey?.description ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    setDefective(answerKey?.defective ?? []);
    setType(answerKey?.defect_type ?? "none");
    setDesc(answerKey?.description ?? "");
  }, [answerKey]);

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      setEditing(false);
      onChange();
    } catch (e) {
      setError(String(e).replace(/^Error: \d+: /, ""));
    } finally {
      setBusy(false);
    }
  };
  const toggle = (a: string) => setDefective((d) => (d.includes(a) ? d.filter((x) => x !== a) : [...d, a]));
  const confirm = () => run(() => api.confirmAnswerKey(id, { defective, defect_type: defective.length ? (type === "none" ? "other" : type) : "none", description: desc }));

  if (answerKey?.status === "test_set")
    return (
      <section className="card answer-key">
        <div className="row">
          <h3>Answer key</h3>
          <span className="chip">from the planted test set</span>
        </div>
        <AnswerSummary k={answerKey} />
      </section>
    );

  const showForm = editing || answerKey?.status === "proposed";
  return (
    <section className="card answer-key stack-sm">
      <div className="row">
        <h3>Answer key</h3>
        {answerKey?.status === "confirmed" && <span className="chip ok">confirmed{answerKey.confirmed_by ? ` by ${answerKey.confirmed_by}` : ""}</span>}
        {answerKey?.status === "proposed" && <span className="chip warn">proposed by {answerKey.model ?? "your LLM"} · check and confirm</span>}
        <span className="spacer" />
        {!answerKey && !editing && (
          <>
            <button onClick={() => setEditing(true)} disabled={busy}>
              Label manually
            </button>
            <button className="primary" disabled={busy || !analysed} onClick={() => run(() => api.proposeAnswerKey(id))} title={analysed ? "" : "Analyse this merge request first"}>
              {busy ? "Asking your LLM…" : "Propose with LLM"}
            </button>
          </>
        )}
        {answerKey?.status === "confirmed" && !editing && (
          <button onClick={() => setEditing(true)} disabled={busy}>
            Edit
          </button>
        )}
      </div>
      {!answerKey && !editing && (
        <p className="soft small">
          Which artifacts of this pull request are really defective? Your LLM drafts the answer, quoting each defect; you confirm or correct it.
          Confirmed pull requests count in the Evaluation and set the recommended strictness level and KPI targets.
        </p>
      )}
      {answerKey?.status === "confirmed" && !editing && <AnswerSummary k={answerKey} />}
      {showForm && (
        <>
          <div className="small muted">Defective artifacts (none checked = this pull request is correct)</div>
          <div className="ak-artifacts">
            {DECIDED.map((a) => (
              <label key={a} className={`ak-artifact${defective.includes(a) ? " on" : ""}`}>
                <input type="checkbox" checked={defective.includes(a)} onChange={() => toggle(a)} />
                {ARTIFACT_LABEL[a]}
              </label>
            ))}
          </div>
          <div className="row">
            <select value={defective.length ? type : "none"} onChange={(e) => setType(e.target.value)} disabled={!defective.length} aria-label="Defect type">
              {Object.entries(DEFECT_TYPES)
                .filter(([k]) => (defective.length ? k !== "none" : k === "none"))
                .map(([k, label]) => (
                  <option key={k} value={k}>
                    {label}
                  </option>
                ))}
            </select>
            <input style={{ flex: 1, minWidth: 220 }} value={desc} onChange={(e) => setDesc(e.target.value)} placeholder="What is wrong, in one sentence" />
          </div>
          {(answerKey?.evidence?.length ?? 0) > 0 && (
            <div className="stack-sm">
              <div className="small muted">Evidence quoted by the LLM</div>
              {answerKey!.evidence!.map((e, i) => (
                <div key={i} className="finding">
                  <b>{ARTIFACT_LABEL[e.artifact] ?? e.artifact}</b> · <span className="soft">{e.reason}</span>
                  <div className="quote">{e.quote}</div>
                </div>
              ))}
              {(answerKey?.dropped_without_quote ?? 0) > 0 && (
                <div className="muted small">{answerKey!.dropped_without_quote} proposed defect(s) dropped: their quote was not found in the pull request.</div>
              )}
            </div>
          )}
          <div className="row">
            <button className="primary" onClick={confirm} disabled={busy}>
              Confirm answer key
            </button>
            {answerKey?.status === "proposed" && (
              <button onClick={() => run(() => api.proposeAnswerKey(id))} disabled={busy}>
                Propose again
              </button>
            )}
            {editing && (
              <button onClick={() => setEditing(false)} disabled={busy}>
                Cancel
              </button>
            )}
            {answerKey && (
              <button className="linklike small" onClick={() => run(() => api.clearAnswerKey(id))} disabled={busy}>
                Discard
              </button>
            )}
          </div>
        </>
      )}
      {error && <span className="status-chip error">{error}</span>}
    </section>
  );
}

function AnswerSummary({ k }: { k: AnswerKey }) {
  return (
    <div className="stack-sm">
      <div>
        {k.defective.length === 0 ? (
          <span className="badge trust">No defect</span>
        ) : (
          <span className="row" style={{ gap: 6 }}>
            <span className="badge judge">{DEFECT_TYPES[k.defect_type] ?? k.defect_type}</span>
            {k.defective.map((a) => (
              <span key={a} className="kind">
                {ARTIFACT_LABEL[a] ?? a}
              </span>
            ))}
          </span>
        )}
      </div>
      {k.description && <p className="soft small">{k.description}</p>}
    </div>
  );
}

function CommitCommentsCard({ id, headSha, onReanalyze }: { id: string; headSha: string | null; onReanalyze: () => Promise<void> }) {
  const user = useUser();
  const [comments, setComments] = useState<CommitComment[]>([]);
  const [commitRef, setCommitRef] = useState("");
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setError("");
    api
      .comments(id)
      .then(setComments)
      .catch((e) => setError(String(e).replace(/^Error: \d+: /, "")));
  }, [id]);

  const submit = async (reanalyze: boolean) => {
    if (!body.trim()) return;
    setBusy(true);
    setError("");
    try {
      const created = await api.addComment(id, {
        body: body.trim(),
        commit_ref: commitRef.trim() || (headSha ? headSha.slice(0, 7) : ""),
      });
      setComments((prev) => [...prev, created]);
      setBody("");
      if (reanalyze) await onReanalyze();
    } catch (e) {
      setError(String(e).replace(/^Error: \d+: /, ""));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (commentId: number) => {
    setBusy(true);
    setError("");
    try {
      await api.deleteComment(id, commentId);
      setComments((prev) => prev.filter((c) => c.id !== commentId));
    } catch (e) {
      setError(String(e).replace(/^Error: \d+: /, ""));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card stack-sm">
      <div className="row">
        <h3>Commit comments</h3>
        <span className="chip">{comments.length}</span>
        <span className="spacer" />
        <span className="muted small">Included in LLM review checks &amp; summary on next analysis</span>
      </div>

      {comments.length === 0 ? (
        <p className="muted small" style={{ margin: 0 }}>
          No commit comments yet. Add a comment below to provide developer context for this merge request.
        </p>
      ) : (
        <div className="stack-sm">
          {comments.map((c) => (
            <div key={c.id} className="finding" style={{ margin: 0 }}>
              <div className="row small" style={{ gap: 8 }}>
                <strong>{c.author || "developer"}</strong>
                {c.commit_ref && <span className="mono kind">{c.commit_ref}</span>}
                {c.created_at && <span className="muted">{new Date(c.created_at).toLocaleString()}</span>}
                <span className="spacer" />
                <button className="linklike small" disabled={busy} onClick={() => remove(c.id)}>
                  Delete
                </button>
              </div>
              <div style={{ whiteSpace: "pre-wrap", marginTop: 4 }}>{c.body}</div>
            </div>
          ))}
        </div>
      )}

      <div className="stack-sm" style={{ marginTop: 4 }}>
        <div className="row" style={{ gap: 8 }}>
          <input
            value={commitRef}
            onChange={(e) => setCommitRef(e.target.value)}
            placeholder={headSha ? `Commit ref (default: ${headSha.slice(0, 7)})` : "Commit SHA or file ref (optional)"}
            style={{ width: 260 }}
            aria-label="Commit reference"
          />
          {user && <span className="muted small">Posting as {user.name || user.email}</span>}
        </div>
        <textarea
          value={body}
          onChange={(e) => setBody(e.target.value)}
          placeholder="Add a commit comment (included in LLM checks and AI summary)…"
          style={{ minHeight: 78, width: "100%" }}
          aria-label="Commit comment body"
        />
        <div className="row" style={{ gap: 8 }}>
          <button className="primary" disabled={busy || !body.trim()} onClick={() => submit(true)}>
            {busy ? "Saving…" : "Add & Re-run analysis"}
          </button>
          <button disabled={busy || !body.trim()} onClick={() => submit(false)}>
            Add comment
          </button>
          {error && <span className="status-chip error">{error}</span>}
        </div>
      </div>
    </section>
  );
}
