import { useEffect, useState, type ReactNode } from "react";
import { api, type LLMSettingsBody } from "../api";
import type { LevelStatus, LLMConfig, ProjectLLM, Qualification, Repo, Settings as SettingsT } from "../types";
import { StatTile } from "../components/charts";
import { useProject } from "../project";
import RepoSuggest from "../components/RepoSuggest";
import { THEMES, savedTheme, setTheme, type Theme } from "../theme";
import { useUser } from "../auth";

export default function Settings() {
  const user = useUser();
  if (user?.is_demo) return <DemoSettings />;
  return <AccountSettings />;
}

/** The shared demo account cannot change keys, models or repositories: it borrows the owner's LLM. */
function DemoSettings() {
  const [usage, setUsage] = useState<NonNullable<ReturnType<typeof useUser>>["demo_usage"]>();
  useEffect(() => {
    api
      .me()
      .then((u) => setUsage(u.demo_usage))
      .catch(() => undefined);
  }, []);
  const signOut = async () => {
    await api.logout().catch(() => undefined);
    window.location.hash = "#/";
    window.location.reload();
  };
  return (
    <main className="page stack">
      <div>
        <h1>Demo account</h1>
        <p className="muted title-sub">A shared account for trying Spectract. Everyone who signs in with demo / demo uses it.</p>
      </div>
      <AppearanceCard />
      <section className="card stack">
        <h2>What the demo can do</h2>
        <p className="small soft">
          Browse the demo merge requests, switch strictness levels, run analyses again and record reviews. Analyses use the
          owner's LLM, so you need no key. LLM settings, GitHub repositories and workspace reset are available with your own
          account.
        </p>
        {usage && (
          <p className="small soft">
            Analyses today: <b>{usage.used}</b> of {usage.limit} (shared by everyone using the demo, renewed daily).
          </p>
        )}
        <div className="row">
          <button className="primary" onClick={signOut}>
            Sign out and create my own account
          </button>
        </div>
      </section>
    </main>
  );
}

function AccountSettings() {
  const [settings, setSettings] = useState<SettingsT | null>(null);
  const [error, setError] = useState("");
  const reload = () =>
    api
      .settings()
      .then(setSettings)
      .catch((e) => setError(String(e)));
  useEffect(() => {
    reload();
  }, []);

  if (error) return <main className="page error">{error}</main>;
  if (!settings) return <main className="page muted">Loading…</main>;
  return (
    <main className="page stack">
      <div>
        <h1>Settings</h1>
        <p className="muted title-sub">Bring your own keys. They are stored encrypted on this server, never shown again and never given to the code under test.</p>
      </div>
      <AppearanceCard />
      <LLMCard settings={settings} onSaved={reload} />
      <ProjectLLMCard settings={settings} />
      <GitHubCard settings={settings} onSaved={reload} />
      <ResetCard onDone={reload} />
    </main>
  );
}

const THEME_LABEL: Record<Theme, string> = { system: "System", light: "Light", dark: "Dark" };

/** Light / dark mode; stored in this browser only. */
function AppearanceCard() {
  const [theme, setThemeState] = useState<Theme>(savedTheme());
  const choose = (t: Theme) => {
    setTheme(t);
    setThemeState(t);
  };
  return (
    <section className="card stack">
      <div className="row">
        <div>
          <h2>Appearance</h2>
          <p className="small muted title-sub">Light or dark. System follows your device setting. Saved in this browser.</p>
        </div>
        <div className="spacer" />
        <div className="segmented" role="radiogroup" aria-label="Theme">
          {THEMES.map((t) => (
            <button key={t} role="radio" aria-checked={theme === t} className={theme === t ? "on" : ""} onClick={() => choose(t)}>
              {THEME_LABEL[t]}
            </button>
          ))}
        </div>
      </div>
    </section>
  );
}

type ProvidersT = SettingsT["llm"]["providers"];

/** "Name: value" lines -> header object (empty input = no change). */
function parseHeaders(text: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const line of text.split("\n")) {
    const i = line.indexOf(":");
    if (i <= 0) continue;
    out[line.slice(0, i).trim()] = line.slice(i + 1).trim();
  }
  return out;
}

/**
 * Editor for one LLM configuration: the user's own or a project's. Secrets never come back from the server; a
 * stored key or header is shown as a hint and only replaced when a new value is typed.
 */
function LLMEditor({
  config,
  providers,
  jsonModes,
  project,
  onSave,
  saveLabel = "Save",
  extraButtons,
}: {
  config: LLMConfig | null;
  providers: ProvidersT;
  jsonModes: Record<string, string>;
  project?: string;
  onSave: (body: LLMSettingsBody) => Promise<void>;
  saveLabel?: string;
  extraButtons?: ReactNode;
}) {
  const initialProvider = config?.provider ?? "openrouter";
  const [provider, setProvider] = useState(initialProvider);
  const [key, setKey] = useState("");
  const [checkModel, setCheckModel] = useState(config?.check_model ?? providers[initialProvider]?.check_model ?? "");
  const [linkModel, setLinkModel] = useState(config?.link_model ?? providers[initialProvider]?.link_model ?? "");
  const [baseUrl, setBaseUrl] = useState(config?.base_url ?? "");
  const [jsonMode, setJsonMode] = useState(config?.json_mode ?? "json_object");
  const [headers, setHeaders] = useState("");
  const [clearHeaders, setClearHeaders] = useState(false);
  const [status, setStatus] = useState("");
  const [statusKind, setStatusKind] = useState<"info" | "ok" | "error">("info");
  const [busy, setBusy] = useState(false);

  const custom = provider === "custom";
  const storedHere = config !== null && config.provider === provider;
  const keyStored = storedHere && config.has_key;
  const headerNames = storedHere && !clearHeaders ? config.header_names : [];

  const switchProvider = (p: string) => {
    setProvider(p);
    const back = config && config.provider === p;
    setCheckModel(back ? config.check_model : providers[p].check_model);
    setLinkModel(back ? config.link_model : providers[p].link_model);
    setKey("");
    setStatus("");
  };

  const canSave = custom ? baseUrl.trim() !== "" && checkModel.trim() !== "" : key !== "" || keyStored;

  const body = (): LLMSettingsBody => ({
    enabled: true,
    provider,
    check_model: checkModel,
    link_model: linkModel,
    api_key: key ? key : null,
    ...(custom
      ? {
          base_url: baseUrl,
          json_mode: jsonMode,
          headers: headers.trim() ? parseHeaders(headers) : clearHeaders ? {} : null,
        }
      : {}),
  });

  const save = async () => {
    setBusy(true);
    setStatus("");
    setStatusKind("info");
    try {
      await onSave(body());
      setKey("");
      setHeaders("");
      setClearHeaders(false);
      setStatus("Saved. Merge requests that were waiting for an LLM are being analysed now.");
      setStatusKind("ok");
    } catch (e) {
      setStatus(String(e).replace(/^Error: \d+: /, ""));
      setStatusKind("error");
    } finally {
      setBusy(false);
    }
  };

  const test = async () => {
    setBusy(true);
    setStatus("Testing…");
    setStatusKind("info");
    try {
      const r = await api.testLLM({
        provider,
        api_key: key || undefined,
        check_model: checkModel,
        project,
        ...(custom ? { base_url: baseUrl, json_mode: jsonMode, headers: headers.trim() ? parseHeaders(headers) : undefined } : {}),
      });
      setStatus(r.ok ? `Model answers · ${r.model}` : `Test failed: ${r.error ?? "unexpected reply"}`);
      setStatusKind(r.ok ? "ok" : "error");
    } catch (e) {
      setStatus(String(e).replace(/^Error: \d+: /, ""));
      setStatusKind("error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="stack">
      <div className="stack-sm">
        <div className="small muted">Provider</div>
        <select value={provider} onChange={(e) => switchProvider(e.target.value)} style={{ maxWidth: 360, width: "100%" }} aria-label="Provider">
          {Object.entries(providers).map(([p, info]) => (
            <option key={p} value={p}>
              {info.label}
            </option>
          ))}
        </select>
      </div>
      {custom && (
        <div className="stack-sm">
          <div className="small muted">Base URL</div>
          <input
            style={{ width: "100%" }}
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="http://gpu-server:8000/v1  or  https://gateway.example.com/v1/chat/completions"
            aria-label="Base URL"
          />
          <div className="small muted">
            The API root (…/v1) or the full chat completions URL. vLLM, TGI, Ollama (…:11434/v1), LM Studio (…:1234/v1) and
            OpenAI-compatible gateways work.
          </div>
        </div>
      )}
      <div className="stack-sm">
        <div className="small muted">
          API key{custom ? " (optional)" : ""}{" "}
          {keyStored ? <span>· stored: {config?.key_hint}</span> : <span>· none stored{custom ? "" : " for this provider"}</span>}
        </div>
        <div className="row">
          <SecretInput stored={keyStored} placeholder={providers[provider]?.key_prefix ?? "API key"} value={key} onChange={setKey} />
        </div>
        <div className="small muted">{providers[provider]?.help ?? ""}</div>
      </div>
      {custom && (
        <div className="row" style={{ alignItems: "flex-start" }}>
          <div className="stack-sm" style={{ flex: 1, minWidth: 260 }}>
            <div className="small muted">
              Extra headers (optional, stored encrypted)
              {headerNames.length > 0 && (
                <span>
                  {" "}· stored: {headerNames.join(", ")} ·{" "}
                  <button className="linklike small" onClick={() => setClearHeaders(true)}>
                    remove
                  </button>
                </span>
              )}
              {clearHeaders && <span> · will be removed on save</span>}
            </div>
            <textarea
              value={headers}
              onChange={(e) => setHeaders(e.target.value)}
              placeholder={headerNames.length ? "Type new headers to replace the stored ones" : "api-key: …\nX-Org-Id: …"}
              style={{ minHeight: 72 }}
              aria-label="Extra headers"
            />
          </div>
          <div className="stack-sm" style={{ minWidth: 260 }}>
            <div className="small muted">JSON mode</div>
            <div className="segmented" role="radiogroup" aria-label="JSON mode">
              {Object.entries(jsonModes).map(([m, label]) => (
                <button key={m} role="radio" aria-checked={jsonMode === m} className={jsonMode === m ? "on" : ""} onClick={() => setJsonMode(m)}>
                  {label}
                </button>
              ))}
            </div>
            <div className="small muted">
              JSON schema for vLLM, LM Studio and recent servers; JSON object for Ollama and TGI; prompt only if the server rejects both.
            </div>
          </div>
        </div>
      )}
      <div className="row" style={{ alignItems: "flex-start" }}>
        <div className="stack-sm" style={{ flex: 1, minWidth: 260 }}>
          <div className="small muted">Model for the checks</div>
          <input style={{ width: "100%" }} value={checkModel} onChange={(e) => setCheckModel(e.target.value)} placeholder={custom ? "e.g. Qwen/Qwen2.5-72B-Instruct" : ""} />
        </div>
        <div className="stack-sm" style={{ flex: 1, minWidth: 260 }}>
          <div className="small muted">Model for confirming requirement links</div>
          <input style={{ width: "100%" }} value={linkModel} onChange={(e) => setLinkModel(e.target.value)} placeholder={custom ? "defaults to the check model" : ""} />
        </div>
      </div>
      <div className="row">
        <button className="primary" onClick={save} disabled={busy || !canSave}>
          {saveLabel}
        </button>
        <button onClick={test} disabled={busy || !canSave}>
          {custom ? "Test connection" : "Test key"}
        </button>
        {extraButtons}
        {!canSave ? (
          <span className="small soft">{custom ? "Enter the base URL and the model name." : "Paste a key to get started."}</span>
        ) : statusKind === "info" ? (
          <span className="small soft">{status}</span>
        ) : (
          <span className={`status-chip ${statusKind}`} role="status">
            {statusKind === "ok" ? <CheckIcon /> : <CrossIcon />}
            {status}
          </span>
        )}
      </div>
    </div>
  );
}

function LLMCard({ settings, onSaved }: { settings: SettingsT; onSaved: () => void }) {
  const llm = settings.llm;
  return (
    <section className="card stack">
      <div className="row">
        <h2>Your LLM</h2>
        <div className="spacer" />
        {llm.ready ? <span className="chip ok">ready</span> : <span className="chip error">model needed</span>}
      </div>
      <p className="soft">
        Spectract reads the requirements, specification, code, tests and documentation of every merge request with your own model.
        Bring a key from OpenRouter, Claude, OpenAI, Gemini, Mistral, Groq, DeepSeek, xAI or Together AI, or point it at your own
        OpenAI-compatible server. The AI can only raise concerns, never approve: a weak model can add Judge or miss AI-only findings,
        it can never cause a Trust.
      </p>
      <LLMEditor
        key={`${llm.provider}:${llm.fingerprint}`}
        config={llm.configured ? llm : null}
        providers={llm.providers}
        jsonModes={llm.json_modes}
        onSave={async (body) => {
          await api.saveLLM(body);
          onSaved();
        }}
      />
      {llm.ready && <QualificationPanel config={llm} onChanged={onSaved} />}
    </section>
  );
}

/** Which LLM analyses the current project's merge requests, and a project-specific override set by a member. */
function ProjectLLMCard({ settings }: { settings: SettingsT }) {
  const { project } = useProject();
  const [state, setState] = useState<ProjectLLM | null>(null);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState(false);
  const load = () => {
    if (!project) return;
    api
      .projectLLM(project.id)
      .then((s) => {
        setState(s);
        setError("");
      })
      .catch((e) => setError(String(e)));
  };
  useEffect(() => {
    setEditing(false);
    load();
  }, [project?.id, settings.llm.fingerprint]);

  if (!project) return null;
  const config = state?.config ?? null;
  const eff = state?.effective;
  const remove = async () => {
    if (!project) return;
    setState(await api.deleteProjectLLM(project.id));
    setEditing(false);
  };

  return (
    <section className="card stack">
      <div className="row">
        <div>
          <h2>Project LLM</h2>
          <p className="small muted title-sub">{project.name}</p>
        </div>
        <div className="spacer" />
        {eff &&
          (eff.scope === "project" ? (
            <span className="chip ok">project model in effect</span>
          ) : eff.scope === "user" ? (
            <span className="chip">your own model in effect</span>
          ) : (
            <span className="chip error">no model</span>
          ))}
      </div>
      {error && <div className="small error">{error}</div>}
      {eff && (
        <p className="soft">
          Analyses of this project's merge requests use{" "}
          {eff.scope === "project" ? (
            <>
              <b>the project's model</b>, {eff.label}
              {config?.set_by ? `, set by ${config.set_by}` : ""}.
            </>
          ) : eff.scope === "user" ? (
            <>
              <b>your own model</b>, {eff.label}. A project member can set a model for the whole project; it then takes precedence.
            </>
          ) : (
            <>no model yet: set your own above{state?.can_manage ? " or one for this project" : ""}.</>
          )}
        </p>
      )}
      {state && !state.can_manage && (
        <div className="small muted">
          {project.kind === "local" ? "Only the administrator can set the model of the shared demo workspace." : "Only project members can change the project's model."}
        </div>
      )}
      {state?.can_manage && !config && !editing && (
        <div className="row">
          <button onClick={() => setEditing(true)}>Use a different model for this project</button>
        </div>
      )}
      {state?.can_manage && (config || editing) && (
        <LLMEditor
          key={`${project.id}:${config?.fingerprint ?? "new"}`}
          config={config}
          providers={settings.llm.providers}
          jsonModes={settings.llm.json_modes}
          project={project.id}
          saveLabel="Save for this project"
          onSave={async (body) => {
            setState(await api.saveProjectLLM(project.id, body));
            setEditing(false);
          }}
          extraButtons={
            config ? (
              <button onClick={remove}>Remove project model</button>
            ) : (
              <button onClick={() => setEditing(false)}>Cancel</button>
            )
          }
        />
      )}
      {config?.ready && state?.can_manage && <QualificationPanel config={config} project={project.id} onChanged={load} />}
    </section>
  );
}

const LEVEL_STATUS: Record<LevelStatus, { chip: string; label: string }> = {
  recommended: { chip: "ok", label: "recommended" },
  noisy: { chip: "warn", label: "noisy" },
  not_recommended: { chip: "error", label: "not recommended" },
};

const pct = (x: number | null | undefined) => (x === null || x === undefined ? "—" : `${Math.round(x * 100)}%`);

/** "Qualify this model": runs it on a fixed slice of the planted-defect set and recommends a strictness level. */
function QualificationPanel({ config, project, onChanged }: { config: LLMConfig; project?: string; onChanged: () => void }) {
  const [q, setQ] = useState<Qualification | null>(config.qualification);
  const [error, setError] = useState("");
  useEffect(() => setQ(config.qualification), [config.qualification?.id, config.qualification?.status]);

  useEffect(() => {
    if (!q || q.status !== "running") return;
    const t = setInterval(() => {
      api
        .qualification(q.id)
        .then((n) => {
          setQ(n);
          if (n.status !== "running") onChanged();
        })
        .catch((e) => setError(String(e)));
    }, 1500);
    return () => clearInterval(t);
  }, [q?.id, q?.status]);

  const start = async () => {
    setError("");
    try {
      setQ(await api.qualify(project));
    } catch (e) {
      setError(String(e).replace(/^Error: \d+: /, ""));
    }
  };

  const running = q?.status === "running";
  const r = q?.status === "done" ? q.result : null;
  const m = r?.metrics;
  const done = q?.progress?.done ?? 0;
  const total = q?.progress?.total ?? 8;

  return (
    <div className="stack" style={{ borderTop: "1px solid var(--md-sys-color-outline-variant)", paddingTop: 16 }}>
      <div className="row">
        <div>
          <h3 style={{ margin: 0 }}>Model qualification</h3>
          <div className="small muted">
            Runs {config.check_model} on 8 planted-defect merge requests (no code is executed) and recommends the highest strictness level for it.
          </div>
        </div>
        <div className="spacer" />
        {r && !q?.stale && (
          <span className={`chip ${r.recommendation.max_level >= 80 ? "ok" : "warn"}`}>up to level {r.recommendation.max_level}</span>
        )}
        <button className={q ? "" : "primary"} onClick={start} disabled={running}>
          {running ? "Qualifying…" : q ? "Qualify again" : "Qualify this model"}
        </button>
      </div>
      {error && <span className="status-chip error" role="status"><CrossIcon />{error}</span>}
      {running && (
        <div className="stack-sm">
          <div className="meter-track" role="progressbar" aria-valuemin={0} aria-valuemax={total} aria-valuenow={done}>
            <div className="meter-fill" style={{ width: `${Math.max(3, (done / total) * 100)}%`, background: "var(--md-sys-color-primary)" }} />
          </div>
          <div className="small muted">
            {done}/{total} merge requests{q?.progress?.current ? ` · ${q.progress.current}` : ""}
          </div>
        </div>
      )}
      {q?.status === "error" && <span className="status-chip error" role="status"><CrossIcon />Qualification failed: {q.error}</span>}
      {q?.stale && !running && (
        <div className="small muted">The last qualification ({q.model}) was for a different configuration; qualify again for this one.</div>
      )}
      {r && m && !q?.stale && (
        <>
          <p className="soft" style={{ margin: 0 }}>{r.recommendation.summary}</p>
          <div className="row" style={{ gap: 8 }}>
            {Object.entries(r.recommendation.levels).map(([lvl, v]) => (
              <span key={lvl} className={`chip ${LEVEL_STATUS[v.status].chip}`} title={v.reasons.join("\n")}>
                {lvl} · {LEVEL_STATUS[v.status].label}
              </span>
            ))}
          </div>
          <div className="kpis">
            <StatTile label="JSON / schema compliance" value={pct(m.compliance_after_repair)} sub={`first try ${pct(m.first_try_compliance)} · ${m.repaired_calls} repaired · ${m.calls} calls`} />
            <StatTile label="Valid quotes" value={pct(m.quote_validity)} sub={`${m.quotes_kept} kept · ${m.quotes_dropped} dropped`} />
            <StatTile label="Planted defects caught" value={`${m.caught}/${m.defective_artifacts}`} sub={`${pct(m.catch_rate)} by AI findings`} />
            <StatTile label="False alarms" value={`${m.false_alarms}/${m.clean_artifacts}`} sub={`${pct(m.false_alarm_rate)} of clean artifacts`} />
            <StatTile label="Latency per call" value={m.latency.mean === null ? "—" : `${m.latency.mean} s`} sub={`p95 ${m.latency.p95 ?? "—"} s`} />
            <StatTile
              label="Tokens"
              value={m.tokens ? (m.tokens.prompt + m.tokens.completion).toLocaleString() : "—"}
              sub={m.tokens ? `${m.tokens.prompt.toLocaleString()} in · ${m.tokens.completion.toLocaleString()} out` : "not reported by the server"}
            />
          </div>
          {r.sample_errors.length > 0 && <div className="small muted">Errors seen: {r.sample_errors.join(" · ")}</div>}
          <div className="small muted">
            Qualified {q?.finished_at ? new Date(q.finished_at).toLocaleString() : ""} · {m.llm_checks_ran}/{m.llm_checks_total} AI checks ran.
            Levels 0–60 never depend on AI checks; 80 and 100 need the thresholds described in the README.
          </div>
        </>
      )}
    </div>
  );
}

function GitHubCard({ settings, onSaved }: { settings: SettingsT; onSaved: () => void }) {
  const [token, setToken] = useState("");
  const [repos, setRepos] = useState<Repo[]>([]);
  const [name, setName] = useState("");
  const [forks, setForks] = useState(false);
  const [status, setStatus] = useState("");

  const load = () => api.repos().then(setRepos).catch((e) => setStatus(String(e)));
  useEffect(() => {
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, []);

  const saveToken = async (value: string | null) => {
    try {
      await api.saveGitHub(value);
      setToken("");
      setStatus(value ? "Token saved." : "Token removed.");
      onSaved();
    } catch (e) {
      setStatus(String(e));
    }
  };

  const add = async (fullName = name) => {
    if (!fullName.trim()) return;
    setStatus("Connecting…");
    try {
      await api.addRepo(fullName, forks);
      setName("");
      setStatus("Connected. Open pull requests are being pulled and analysed.");
      load();
    } catch (e) {
      setStatus(String(e));
    }
  };

  return (
    <section className="card stack">
      <div className="row">
        <h2>GitHub</h2>
      </div>
      <p className="soft">
        Spectract checks connected repositories every few minutes and analyses every new or updated open pull request. An optional
        <code> .spectract.yml </code>on the base branch tells it where sources, tests, Spec Kit folders and the tests of earlier
        requirements live.
      </p>
      <div className="stack-sm">
        <div className="small muted">
          Access token {settings.github.has_token ? <span>· stored: {settings.github.token_hint}</span> : <span>· none (public repositories only, 60 requests per hour)</span>}
        </div>
        <div className="row">
          <SecretInput
            stored={settings.github.has_token}
            placeholder="github_pat_… (read access to contents and pull requests)"
            value={token}
            onChange={setToken}
          />
          <button className="primary" disabled={!token} onClick={() => saveToken(token)}>
            Save token
          </button>
          {settings.github.has_token && <button onClick={() => saveToken(null)}>Remove</button>}
        </div>
      </div>

      <div className="stack-sm">
        <div className="small muted">Connected repositories</div>
        {repos.length === 0 && <div className="soft">None yet.</div>}
        {repos.map((r) => (
          <div key={r.id} className="finding row">
            <div style={{ flex: 1, minWidth: 220 }}>
              <a href={`https://github.com/${r.full_name}`} target="_blank" rel="noreferrer" className="bold">
                {r.full_name}
              </a>
              <div className="small muted">
                {r.pull_requests} open PR(s) tracked · {r.last_synced ? `last checked ${new Date(r.last_synced).toLocaleString()}` : "not checked yet"}
                {r.include_forks ? " · includes forks" : ""}
              </div>
              {r.last_error && <div className="small error">{r.last_error}</div>}
            </div>
            <div className="segmented">
              <button className={r.enabled ? "on" : ""} onClick={() => api.patchRepo(r.id, { enabled: true }).then(load)}>
                Auto
              </button>
              <button className={!r.enabled ? "on" : ""} onClick={() => api.patchRepo(r.id, { enabled: false }).then(load)}>
                Paused
              </button>
            </div>
            <button onClick={() => api.syncRepo(r.id).then(() => setStatus(`Checking ${r.full_name}…`))}>Check now</button>
            <button onClick={() => api.deleteRepo(r.id).then(load)}>Disconnect</button>
          </div>
        ))}
      </div>

      <div className="row">
        <div style={{ flex: 1, minWidth: 260 }}>
          <RepoSuggest value={name} onChange={setName} onPick={(n) => add(n)} />
        </div>
        <div className="segmented" title="Whether pull requests opened from forks of the repository are analysed too.">
          <button className={!forks ? "on" : ""} onClick={() => setForks(false)}>
            Own branches
          </button>
          <button className={forks ? "on" : ""} onClick={() => setForks(true)}>
            + forks
          </button>
        </div>
        <button className="primary" disabled={!name} onClick={() => add()}>
          Connect
        </button>
      </div>
      <p className="small muted">
        Spectract reads the pull requests; it never runs their code on this server.
      </p>
      {status && <div className="small soft">{status}</div>}
    </section>
  );
}

/**
 * Password field for a stored secret. While a secret is stored and nothing new is typed, it shows as filled
 * (masked dots; the real value never reaches the browser). Clicking it empties the field so a new secret can
 * be pasted; leaving it empty brings the dots back. The stored secret only changes when a new one is saved.
 */
const MASK = "••••••••••••••••••••••••";

function SecretInput({ stored, placeholder, value, onChange }: {
  stored: boolean;
  placeholder: string;
  value: string;
  onChange: (v: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const masked = stored && !editing && value === "";
  return (
    <input
      type="password"
      autoComplete="off"
      style={{ flex: 1, minWidth: 260 }}
      placeholder={placeholder}
      value={masked ? MASK : value}
      readOnly={masked}
      title={masked ? "A key is stored. Click to replace it." : undefined}
      onFocus={() => setEditing(true)}
      onMouseDown={() => setEditing(true)}
      onBlur={() => setEditing(false)}
      onChange={(e) => onChange(e.target.value)}
    />
  );
}

function CheckIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
      <circle cx="8" cy="8" r="8" fill="currentColor" />
      <path d="M4.5 8.2l2.3 2.3 4.7-4.8" fill="none" stroke="#fff" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function CrossIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
      <circle cx="8" cy="8" r="8" fill="currentColor" />
      <path d="M5.5 5.5l5 5M10.5 5.5l-5 5" fill="none" stroke="#fff" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  );
}

/** Delete everything in this workspace and start fresh. Confirmed by typing RESET (no browser dialogs). */
function ResetCard({ onDone }: { onDone: () => void }) {
  const [open, setOpen] = useState(false);
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const ready = confirm.trim().toUpperCase() === "RESET";

  const reset = async () => {
    setBusy(true);
    setResult(null);
    try {
      const r = await api.resetWorkspace(confirm);
      setResult({
        kind: "ok",
        text: `Workspace reset: ${r.merge_requests} merge request(s), ${r.repositories} repositor${r.repositories === 1 ? "y" : "ies"} and ${r.reviews} review(s) deleted, keys removed.`,
      });
      setConfirm("");
      setOpen(false);
      onDone();
    } catch (e) {
      setResult({ kind: "error", text: String(e).replace(/^Error: \d+: /, "") });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card stack danger-card">
      <div className="row">
        <h2>Start over</h2>
      </div>
      <p className="soft">
        Deletes everything in your workspace: connected repositories, their pull requests and analyses, your reviews, your LLM key
        and your GitHub token. Your account stays, and so does the shared demo test set. This cannot be undone.
      </p>
      {!open ? (
        <div className="row">
          <button className="danger" onClick={() => { setOpen(true); setResult(null); }}>
            Delete all my data…
          </button>
          {result && (
            <span className={`status-chip ${result.kind}`} role="status">
              {result.kind === "ok" ? <CheckIcon /> : <CrossIcon />}
              {result.text}
            </span>
          )}
        </div>
      ) : (
        <div className="stack-sm">
          <div className="small muted">Type RESET to confirm</div>
          <div className="row">
            <input
              autoFocus
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter" && ready && !busy) reset(); }}
              placeholder="RESET"
              style={{ width: 200 }}
            />
            <button className="danger primary" disabled={!ready || busy} onClick={reset}>
              {busy ? "Deleting…" : "Delete everything"}
            </button>
            <button onClick={() => { setOpen(false); setConfirm(""); }} disabled={busy}>
              Cancel
            </button>
          </div>
          {result?.kind === "error" && (
            <span className="status-chip error" role="status"><CrossIcon />{result.text}</span>
          )}
        </div>
      )}
    </section>
  );
}
