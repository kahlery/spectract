import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { useUser } from "../auth";
import { useProject } from "../project";
import RepoSuggest from "./RepoSuggest";

export function GitHubMark({ size = 14 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" aria-hidden="true">
      <path
        fill="currentColor"
        d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0016 8c0-4.42-3.58-8-8-8z"
      />
    </svg>
  );
}

function IconFolder({ size = 16 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" aria-hidden="true">
      <path d="M1.5 4.5v8h13v-7H7.5L6 4H1.5z" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
    </svg>
  );
}

/**
 * `side`: icon in the navigation rail. `title`: the page heading on the merge request list, so the repository
 * name itself switches the project. Otherwise: the compact button in the phone header.
 */
export default function ProjectPicker({ side = false, title = false }: { side?: boolean; title?: boolean }) {
  const { project, projects, select, refresh } = useProject();
  const demo = !!useUser()?.is_demo; // the demo account cannot connect repositories
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [forks, setForks] = useState(false);
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const choose = (id: string) => {
    select(id);
    setOpen(false);
    if (!window.location.hash.startsWith("#/eval") && !window.location.hash.startsWith("#/settings")) window.location.hash = "#/mrs";
  };

  const connect = async (fullName = name) => {
    if (!fullName.trim()) return;
    setBusy(true);
    setStatus("Connecting…");
    try {
      const repo = await api.addRepo(fullName, forks);
      setName("");
      await refresh();
      setStatus("");
      choose(repo.full_name);
    } catch (e) {
      setStatus(String(e).replace(/^Error: \d+: /, ""));
    } finally {
      setBusy(false);
    }
  };

  const label = project ? (project.kind === "local" ? "Demo & local" : project.name.split("/")[1]) : "Select project";

  return (
    <div className={`picker${title ? " title-picker" : ""}`} ref={ref}>
      {title ? (
        <h1>
          <button className={`title-picker-button ${open ? "open" : ""}`} onClick={() => setOpen(!open)} aria-expanded={open} aria-haspopup="dialog" title="Switch repository">
            {project?.kind === "github" ? <GitHubMark size={26} /> : <IconFolder size={26} />}
            <span>{project ? (project.kind === "github" ? project.name : "Demo & local") : "Select project"}</span>
            <span aria-hidden="true" className="chev">
              ▾
            </span>
          </button>
        </h1>
      ) : side ? (
        <button className={`side-item ${open ? "open" : ""}`} onClick={() => setOpen(!open)} aria-expanded={open} aria-label={`Project: ${project?.name ?? "none"}`} title={`Project: ${project?.name ?? "none"}`}>
          <span className="side-icon">{project?.kind === "github" ? <GitHubMark /> : <IconFolder />}</span>
          <span className="side-name">Project</span>
        </button>
      ) : (
      <button className={`nav-toggle picker-button ${open ? "open" : ""}`} onClick={() => setOpen(!open)} aria-expanded={open} title={project?.name}>
          {project?.kind === "github" ? <GitHubMark /> : <span className="dot" style={{ color: "var(--md-sys-color-outline)" }} />}
          <span className="nav-toggle-label picker-name">{label}</span>
          <span aria-hidden="true" className="chev">
            ▾
          </span>
        </button>
      )}
      {open && (
        <div className={`popover${side ? " side-pop" : ""}`} role="dialog" aria-label="Projects">
          <div className="small muted popover-title">Projects</div>
          <div className="popover-list">
            {projects.map((p) => (
              <button key={p.id} className={`popover-item ${project?.id === p.id ? "on" : ""}`} onClick={() => choose(p.id)}>
                <span className="popover-icon">{p.kind === "github" ? <GitHubMark /> : <span className="dot" />}</span>
                <span style={{ flex: 1, minWidth: 0 }}>
                  <span className="popover-name">{p.name}</span>
                  <span className="popover-sub">
                    {p.kind === "github"
                      ? `${p.merge_requests} open PR${p.merge_requests === 1 ? "" : "s"}${p.enabled === false ? " · paused" : ""}${p.last_error ? " · sync error" : ""}`
                      : `${p.merge_requests} merge request${p.merge_requests === 1 ? "" : "s"}`}
                  </span>
                </span>
                {project?.id === p.id && <span className="popover-check">✓</span>}
              </button>
            ))}
          </div>
          {!demo && <div className="popover-connect">
            <div className="small muted">Connect a GitHub repository</div>
            <div className="row" style={{ gap: 6 }}>
              <RepoSuggest value={name} onChange={setName} onPick={(n) => !busy && connect(n)} disabled={busy} />
              <button className="primary" onClick={() => connect()} disabled={!name || busy}>
                Connect
              </button>
            </div>
            <label className="small soft row" style={{ gap: 8, cursor: "pointer" }}>
              <input type="checkbox" checked={forks} onChange={(e) => setForks(e.target.checked)} style={{ padding: 0 }} />
              also analyse pull requests from forks
            </label>
            {status && <div className="small error">{status}</div>}
            <a className="small" href="#/settings" onClick={() => setOpen(false)}>
              Tokens and repository settings →
            </a>
          </div>}
        </div>
      )}
    </div>
  );
}
