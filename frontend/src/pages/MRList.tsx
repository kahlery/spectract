import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { MRSummary } from "../types";
import { ARTIFACT_LABEL } from "../components/common";
import { BarList, C, Skeleton, StackedBar, StatTile, VerdictStrip } from "../components/charts";

const PROFILES = ["strict", "balanced", "lean"] as const;
const ARTIFACTS = ["specification", "plan", "tasks", "code", "tests", "test_results", "documentation"];
type Filter = "all" | "judge" | "trusted" | "pending";

type Counts = { judge: number; trust: number; verdicts: Record<string, string> };

function countsFor(m: MRSummary, profile: string): Counts | null {
  const c = (m.counts as unknown as Record<string, Counts>)[profile];
  return c && c.verdicts ? c : null;
}

export function StatusChip({ status, error }: { status: string; error?: string | null }) {
  if (status === "done") return <span className="chip ok">analysed</span>;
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
  const [mrs, setMrs] = useState<MRSummary[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [path, setPath] = useState("");
  const [profile, setProfile] = useState<(typeof PROFILES)[number]>("balanced");
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");

  const load = () =>
    api
      .list()
      .then(setMrs)
      .catch((e) => setError(String(e)));

  useEffect(() => {
    load();
  }, []);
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

  const pending = mrs?.filter((m) => m.status !== "done").length ?? 0;

  return (
    <main className="page stack">
      <div className="row" style={{ alignItems: "flex-end" }}>
        <div>
          <h1>Merge requests</h1>
          <p className="muted title-sub">What a human must judge, per merge request and artifact.</p>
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
          <h2>No merge requests yet</h2>
          <p className="soft">Connect a GitHub repository to pull its pull requests automatically, or try the demo test set.</p>
          <div className="row" style={{ justifyContent: "center" }}>
            <a className="btn primary" href="#/settings">
              Connect GitHub
            </a>
            <button onClick={importDataset} disabled={busy}>
              {busy ? "Importing…" : "Import demo test set"}
            </button>
          </div>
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

          <div className="grid-2">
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
              <BarList items={stats.byArtifact} max={Math.max(1, stats.analysed)} />
            </section>
          </div>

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
            <table>
              <thead>
                <tr>
                  <th>Merge request</th>
                  <th>Decision per artifact</th>
                  <th>Judge / trust</th>
                  <th>Findings</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {visible.length === 0 && (
                  <tr>
                    <td colSpan={5} className="muted">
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
                        <StatusChip status={m.status} error={m.error} />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div className="row">
            <input placeholder="/path/to/bundle" value={path} onChange={(e) => setPath(e.target.value)} style={{ width: 320 }} />
            <button onClick={importPath} disabled={!path}>
              Import bundle
            </button>
            <div className="spacer" />
            <button onClick={importDataset} disabled={busy}>
              {busy ? "Importing…" : "Import demo test set"}
            </button>
          </div>
        </>
      )}
    </main>
  );
}
