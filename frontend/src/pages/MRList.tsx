import { useEffect, useMemo, useState } from "react";
import { api, type QueueState } from "../api";
import type { MRSummary } from "../types";
import { ARTIFACT_LABEL } from "../components/common";

const SHORT_LABEL: Record<string, string> = {
  specification: "Spec",
  plan: "Plan",
  tasks: "Tasks",
  code: "Code",
  tests: "Tests",
  test_results: "Results",
  documentation: "Docs",
};
import { C, ColumnChart, Skeleton, StackedBar, StatTile, VerdictStrip } from "../components/charts";
import { useProject } from "../project";
import { useUser } from "../auth";
import ProjectPicker from "../components/ProjectPicker";

const PROFILES = ["strict", "balanced", "lean"] as const;
const ARTIFACTS = ["specification", "plan", "tasks", "code", "tests", "test_results", "documentation"];
type Filter = "all" | "judge" | "trusted" | "pending";

type Counts = { judge: number; trust: number; verdicts: Record<string, string> };

function countsFor(m: MRSummary, profile: string): Counts | null {
  const c = (m.counts as unknown as Record<string, Counts>)[profile];
  return c && c.verdicts ? c : null;
}

/** "24 Nov 2026, 14:05" in the viewer's locale and time zone. */
export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

/** 8.4 s, 1 min 12 s */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null) return "";
  if (seconds < 60) return `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} s`;
  const m = Math.floor(seconds / 60);
  return `${m} min ${Math.round(seconds - m * 60)} s`;
}

export function StatusChip({ status, error, duration }: { status: string; error?: string | null; duration?: number | null }) {
  if (status === "done")
    return (
      <span className="chip ok" title={duration != null ? `Analysis took ${formatDuration(duration)}` : undefined}>
        analysed{duration != null ? ` · ${formatDuration(duration)}` : ""}
      </span>
    );
  if (status === "paused") return <span className="chip" title="Analysis is paused. Resume to continue.">paused</span>;
  if (status === "needs_llm")
    return (
      <span className="chip warn" title={error ?? ""}>
        needs LLM key
      </span>
    );
  if (status === "error")
    return (
      <span className="chip error" title={error ?? ""}>
        failed
      </span>
    );
  return (
    <span className="chip live">
      <span className="dot" />
      {status === "analyzing" ? "analysing" : status}
    </span>
  );
}

export default function MRList() {
  const { project, refresh: refreshProjects } = useProject();
  const user = useUser();
  const [mrs, setMrs] = useState<MRSummary[] | null>(null);
  const [syncMsg, setSyncMsg] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [path, setPath] = useState("");
  const [profile, setProfile] = useState<(typeof PROFILES)[number]>("balanced");
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");

  const load = () =>
    project
      ? api
          .list(project.id)
          .then(setMrs)
          .catch((e) => setError(String(e)))
      : Promise.resolve();

  useEffect(() => {
    setMrs(null);
    setSyncMsg("");
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project?.id]);

  const checkNow = async () => {
    if (!project?.repo_id) return;
    await api.syncRepo(project.repo_id);
    setSyncMsg("Checking GitHub for open pull requests…");
    setTimeout(() => {
      load();
      refreshProjects();
    }, 6000);
  };
  const isGitHub = project?.kind === "github";
  useEffect(() => {
    if (!mrs?.some((m) => ["analyzing", "imported", "queued"].includes(m.status))) return;
    const t = setTimeout(load, 2000);
    return () => clearTimeout(t);
  }, [mrs]);

  const importDataset = async () => {
    setBusy(true);
    try {
      await api.importDataset();
      await load();
      refreshProjects();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const importPath = async () => {
    if (!path) return;
    try {
      await api.importPath(path);
      setPath("");
      load();
    } catch (e) {
      setError(String(e));
    }
  };

  const stats = useMemo(() => {
    const done = (mrs ?? []).map((m) => ({ m, c: countsFor(m, profile) })).filter((x) => x.c);
    const judge = done.reduce((a, x) => a + x.c!.judge, 0);
    const trust = done.reduce((a, x) => a + x.c!.trust, 0);
    const byArtifact = ARTIFACTS.map((a) => ({
      label: ARTIFACT_LABEL[a],
      short: SHORT_LABEL[a] ?? ARTIFACT_LABEL[a],
      value: done.filter((x) => x.c!.verdicts[a] === "JUDGE").length,
      color: C.judge,
      sub: `of ${done.length} merge requests`,
    }));
    const allTrusted = done.filter((x) => x.c!.judge === 0).length;
    return { analysed: done.length, judge, trust, byArtifact, allTrusted };
  }, [mrs, profile]);

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (mrs ?? []).filter((m) => {
      if (q && !`${m.title} ${m.id} ${m.repo ?? ""}`.toLowerCase().includes(q)) return false;
      const c = countsFor(m, profile);
      if (filter === "judge") return !!c && c.judge > 0;
      if (filter === "trusted") return !!c && c.judge === 0;
      if (filter === "pending") return m.status !== "done";
      return true;
    });
  }, [mrs, query, filter, profile]);

  const pending = mrs?.filter((m) => !["done", "needs_llm", "error"].includes(m.status)).length ?? 0;

  return (
    <main className="page stack">
      <div className="row" style={{ alignItems: "flex-end" }}>
        <div>
          <ProjectPicker title />
          <p className="muted title-sub">
            {isGitHub ? (
              <>
                Open pull requests, pulled automatically ·{" "}
                {project!.last_synced ? `last checked ${new Date(project!.last_synced).toLocaleTimeString()}` : "not checked yet"} ·{" "}
                <button className="linklike" onClick={checkNow}>
                  check now
                </button>
              </>
            ) : (
              "Demo test set and bundles imported by hand. What a human must judge, per merge request and artifact."
            )}
          </p>
          {syncMsg && <div className="small soft">{syncMsg}</div>}
          {isGitHub && project!.last_error && <div className="small error">{project!.last_error}</div>}
        </div>
        <div className="spacer" />
        <div className="stack-sm" style={{ textAlign: "right" }}>
          <div className="small muted">Strictness profile</div>
          <div className="segmented">
            {PROFILES.map((p) => (
              <button key={p} className={profile === p ? "on" : ""} onClick={() => setProfile(p)} style={{ textTransform: "capitalize" }}>
                {p}
              </button>
            ))}
          </div>
        </div>
      </div>

      {error && <div className="error">{error}</div>}

      {mrs === null ? (
        <div className="grid-3">
          {[0, 1, 2].map((i) => (
            <div key={i} className="card">
              <Skeleton lines={3} />
            </div>
          ))}
        </div>
      ) : mrs.length === 0 ? (
        <div className="card stack" style={{ textAlign: "center", padding: "48px 28px" }}>
          {isGitHub ? (
            <>
              <h2>No open pull requests yet</h2>
              <p className="soft">
                Spectract checks {project!.name} every few minutes and analyses every new or updated open pull request.
              </p>
              {!!project!.skipped_forks && !project!.include_forks && (
                <p className="soft">
                  <b>{project!.skipped_forks} open pull request{project!.skipped_forks === 1 ? " comes" : "s come"} from forks</b> and{" "}
                  {project!.skipped_forks === 1 ? "was" : "were"} skipped. Allow forks in Settings to analyse them too.
                </p>
              )}
              <div className="row" style={{ justifyContent: "center" }}>
                <button className="primary" onClick={checkNow}>
                  Check now
                </button>
                <a className="btn" href="#/settings">
                  Repository settings
                </a>
              </div>
            </>
          ) : (
            <>
              <h2>No merge requests yet</h2>
              <p className="soft">Import the demo test set, or connect a GitHub repository from the project menu at the top right.</p>
              <div className="row" style={{ justifyContent: "center" }}>
                <button className="primary" onClick={importDataset} disabled={busy}>
                  {busy ? "Importing…" : "Import demo test set"}
                </button>
              </div>
            </>
          )}
        </div>
      ) : (
        <>
          <div className="kpis">
            <StatTile label="Merge requests" value={mrs.length} sub={pending ? `${pending} still being analysed` : "all analysed"} />
            <StatTile label="Artifacts to judge" value={stats.judge} sub={`of ${stats.judge + stats.trust} artifacts in ${stats.analysed} analysed MRs`} />
            <StatTile
              label="Review effort saved"
              value={`${stats.judge + stats.trust ? Math.round((stats.trust / (stats.judge + stats.trust)) * 100) : 0}%`}
              sub="artifacts trusted on reproducible evidence"
            />
            <StatTile label="Ready to merge" value={stats.allTrusted} sub="merge requests with nothing to judge" />
          </div>

          <div className="grid-2 equal">
            <section className="card">
              <div className="section-title">
                <h2>Judge or trust</h2>
                <p>all artifacts · {profile}</p>
              </div>
              <StackedBar
                height={18}
                segments={[
                  { label: "Judge", value: stats.judge, color: C.judge },
                  { label: "Trust", value: stats.trust, color: C.trust },
                ]}
              />
              <div className="small muted" style={{ marginTop: 14 }}>
                Switch the profile above to see how strictness moves work between the two.
              </div>
            </section>
            <section className="card">
              <div className="section-title">
                <h2>Where judgment is needed</h2>
                <p>merge requests in which each artifact goes to Judge</p>
              </div>
              <ColumnChart items={stats.byArtifact} max={Math.max(1, stats.analysed)} />
            </section>
          </div>

          <QueueBar project={project?.id} onChange={load} />

          <div className="row">
            <input placeholder="Search title, id or repository" value={query} onChange={(e) => setQuery(e.target.value)} style={{ flex: 1, minWidth: 220 }} />
            <div className="segmented">
              {(
                [
                  ["all", "All"],
                  ["judge", "Needs judgment"],
                  ["trusted", "All trusted"],
                  ["pending", "In progress"],
                ] as [Filter, string][]
              ).map(([f, label]) => (
                <button key={f} className={filter === f ? "on" : ""} onClick={() => setFilter(f)}>
                  {label}
                </button>
              ))}
            </div>
          </div>

          <div className="card flush table-wrap">
            <table className="stack-mobile mr-table">
              <thead>
                <tr>
                  <th>Merge request</th>
                  <th>Received</th>
                  <th>Decision per artifact</th>
                  <th>Judge / trust</th>
                  <th title="Analysis is the same for every profile; this is where each profile sends the artifacts">Strictness</th>
                  <th>Findings</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {visible.length === 0 && (
                  <tr>
                    <td colSpan={7} className="muted">
                      Nothing matches this filter.
                    </td>
                  </tr>
                )}
                {visible.map((m) => {
                  const c = countsFor(m, profile);
                  const sev = (m.counts as unknown as Record<string, Record<string, number>>)._findings ?? {};
                  return (
                    <tr key={m.id} className="click" onClick={() => (window.location.hash = `#/mr/${encodeURIComponent(m.id)}`)}>
                      <td>
                        <div style={{ fontWeight: 600 }}>{m.title}</div>
                        <div className="muted small">
                          {m.source === "github" ? (
                            <>
                              {m.repo} · {m.pr_state === "closed" ? "closed" : "open"} ·{" "}
                              <a href={m.pr_url ?? "#"} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>
                                GitHub
                              </a>
                            </>
                          ) : (
                            m.id
                          )}
                        </div>
                      </td>
                      <td style={{ verticalAlign: "middle", whiteSpace: "nowrap" }} className="small soft">
                        <div title="When Spectract received this merge request">{formatDate(m.created_at)}</div>
                        {m.source === "github" && (
                          <div className="muted" title="When the pull request was opened on GitHub">
                            PR opened {m.pr_created_at ? formatDate(m.pr_created_at) : "—"}
                          </div>
                        )}
                      </td>
                      <td style={{ verticalAlign: "middle" }}>
                        <VerdictStrip verdicts={c?.verdicts} />
                      </td>
                      <td style={{ verticalAlign: "middle" }}>
                        {c ? (
                          <span className="row" style={{ gap: 6 }}>
                            <span className="badge judge">{c.judge}</span>
                            <span className="badge trust">{c.trust}</span>
                          </span>
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                      <td style={{ verticalAlign: "middle" }}>
                        <ProfileOutcome m={m} current={profile} />
                      </td>
                      <td style={{ verticalAlign: "middle" }} className="small">
                        {m.status === "done" ? (
                          <span className="row" style={{ gap: 10 }}>
                            <span className="sev high">{sev.high ?? 0} high</span>
                            <span className="sev medium">{sev.medium ?? 0} med</span>
                            <span className="sev low">{(sev.low ?? 0) + (sev.info ?? 0)} low</span>
                          </span>
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                      <td style={{ verticalAlign: "middle" }}>
                        <StatusChip status={m.status} error={m.error} duration={m.duration} />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {!isGitHub && (
          <div className="row">
            {user?.is_admin && (
              <>
                <input placeholder="/path/to/bundle on the server" value={path} onChange={(e) => setPath(e.target.value)} style={{ width: 320 }} />
                <button onClick={importPath} disabled={!path}>
                  Import bundle
                </button>
              </>
            )}
            <div className="spacer" />
            <button onClick={importDataset} disabled={busy}>
              {busy ? "Importing…" : "Import demo test set"}
            </button>
          </div>
          )}
        </>
      )}
    </main>
  );
}

/** For an analysed merge request: how many artifacts each strictness profile sends to Judge (current one highlighted). */
function ProfileOutcome({ m, current }: { m: MRSummary; current: string }) {
  const rows = PROFILES.map((p) => ({ p, c: countsFor(m, p) })).filter((x) => x.c);
  if (!rows.length) return <span className="muted">—</span>;
  return (
    <span className="profile-outcome">
      {rows.map(({ p, c }) => {
        const ready = c!.judge === 0;
        return (
          <span
            key={p}
            className={`po${p === current ? " current" : ""}${ready ? " ready" : ""}`}
            title={`${p[0].toUpperCase() + p.slice(1)}: ${ready ? "nothing to judge, ready to merge" : `${c!.judge} artifact(s) to judge`}`}
          >
            <span className="po-name">{p[0].toUpperCase()}</span>
            {ready ? "✓" : c!.judge}
          </span>
        );
      })}
    </span>
  );
}

/** Analysis queue for this workspace: what is waiting or running, plus Re-analyse all, Pause and Resume. */
function QueueBar({ project, onChange }: { project?: string; onChange: () => void }) {
  const [q, setQ] = useState<QueueState | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const refresh = () => api.queue(project).then(setQ).catch(() => undefined);
  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 4000);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project]);

  const act = async (fn: () => Promise<QueueState & { requeued?: number }>, done: (r: QueueState & { requeued?: number }) => string) => {
    setBusy(true);
    try {
      const r = await fn();
      setQ(r);
      setMsg(done(r));
      onChange();
    } catch (e) {
      setMsg(String(e).replace(/^Error: \d+: /, ""));
    } finally {
      setBusy(false);
    }
  };

  if (!q) return null;
  const working = q.queued + q.analyzing;
  return (
    <div className="queue-bar">
      <span className={`chip${q.paused ? "" : working ? " live" : " ok"}`}>
        <span className="dot" />
        {q.paused
          ? `Paused · ${q.parked + q.queued} waiting`
          : working
            ? `${q.analyzing} analysing · ${q.queued} queued`
            : "Idle"}
      </span>
      {q.needs_llm > 0 && <span className="chip warn">{q.needs_llm} need an LLM key</span>}
      {q.error > 0 && <span className="chip error">{q.error} failed</span>}
      <span className="spacer" />
      {msg && <span className="small soft">{msg}</span>}
      <button
        disabled={busy}
        onClick={() => act(() => api.reanalyzeAll(project), (r) => `${r.requeued ?? 0} merge request(s) queued for a new analysis.`)}
        title="Analyse every merge request in this project again"
      >
        Re-analyse all
      </button>
      {q.paused ? (
        <button className="primary" disabled={busy} onClick={() => act(() => api.resumeQueue(project), () => "Resumed.")}>
          Resume
        </button>
      ) : (
        <button disabled={busy} onClick={() => act(() => api.pauseQueue(project), () => "Paused: running analyses finish, nothing new starts.")}>
          Pause
        </button>
      )}
    </div>
  );
}
