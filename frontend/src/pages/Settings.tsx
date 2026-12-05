import { useEffect, useState } from "react";
import { api } from "../api";
import type { Repo, Settings as SettingsT } from "../types";
import RepoSuggest from "../components/RepoSuggest";
import { THEMES, savedTheme, setTheme, type Theme } from "../theme";

export default function Settings() {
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

function LLMCard({ settings, onSaved }: { settings: SettingsT; onSaved: () => void }) {
  const llm = settings.llm;
  const [provider, setProvider] = useState(llm.provider);
  const [key, setKey] = useState("");
  const [checkModel, setCheckModel] = useState(llm.check_model);
  const [linkModel, setLinkModel] = useState(llm.link_model);
  const [status, setStatus] = useState("");
  const [statusKind, setStatusKind] = useState<"info" | "ok" | "error">("info");
  const [busy, setBusy] = useState(false);

  const switchProvider = (p: string) => {
    setProvider(p);
    setCheckModel(llm.providers[p].check_model);
    setLinkModel(llm.providers[p].link_model);
    setKey("");
    setStatus("");
  };
  const keyStoredForProvider = llm.has_key && llm.provider === provider;

  const save = async () => {
    setBusy(true);
    setStatus("");
    setStatusKind("info");
    try {
      await api.saveLLM({ enabled: true, provider, check_model: checkModel, link_model: linkModel, api_key: key ? key : null });
      setKey("");
      setStatus("Saved. Merge requests that were waiting for a key are being analysed now.");
      setStatusKind("ok");
      onSaved();
    } catch (e) {
      setStatus(String(e));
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
      const r = await api.testLLM({ provider, api_key: key || undefined, check_model: checkModel });
      setStatus(r.ok ? `Key works · ${r.model}` : `Test failed: ${r.error ?? "unexpected reply"}`);
      setStatusKind(r.ok ? "ok" : "error");
    } catch (e) {
      setStatus(String(e));
      setStatusKind("error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card stack">
      <div className="row">
        <h2>Your LLM</h2>
        <div className="spacer" />
        {llm.has_key ? <span className="chip ok">ready</span> : <span className="chip error">key needed</span>}
      </div>
      <p className="soft">
        Spectract reads the requirements, specification, code, tests and documentation of every merge request with your own model.
        Bring a key from OpenRouter, Claude, OpenAI, Gemini, Mistral, Groq, DeepSeek, xAI or Together AI; analyses start as soon as one is saved. The AI can only raise concerns, never approve.
      </p>
      <div className="stack-sm">
        <div className="small muted">Provider</div>
        <select value={provider} onChange={(e) => switchProvider(e.target.value)} style={{ maxWidth: 320, width: "100%" }} aria-label="Provider">
          {Object.entries(llm.providers).map(([p, info]) => (
            <option key={p} value={p}>
              {info.label}
            </option>
          ))}
        </select>
      </div>
      <div className="stack-sm">
        <div className="small muted">
          API key{" "}
          {keyStoredForProvider ? <span>· stored: {llm.key_hint}</span> : <span>· none stored for this provider</span>}
        </div>
        <div className="row">
          <SecretInput
            stored={keyStoredForProvider}
            placeholder={llm.providers[provider]?.key_prefix ?? "API key"}
            value={key}
            onChange={setKey}
          />
        </div>
        <div className="small muted">
          {llm.providers[provider]?.help ?? ""}
        </div>
      </div>
      <div className="row" style={{ alignItems: "flex-start" }}>
        <div className="stack-sm" style={{ flex: 1, minWidth: 260 }}>
          <div className="small muted">Model for the checks</div>
          <input style={{ width: "100%" }} value={checkModel} onChange={(e) => setCheckModel(e.target.value)} />
        </div>
        <div className="stack-sm" style={{ flex: 1, minWidth: 260 }}>
          <div className="small muted">Model for confirming requirement links</div>
          <input style={{ width: "100%" }} value={linkModel} onChange={(e) => setLinkModel(e.target.value)} />
        </div>
      </div>
      <div className="row">
        <button className="primary" onClick={save} disabled={busy || (!key && !keyStoredForProvider)}>
          Save
        </button>
        <button onClick={test} disabled={busy || (!key && !keyStoredForProvider)}>
          Test key
        </button>
        {!key && !keyStoredForProvider ? (
          <span className="small soft">Paste a key to get started.</span>
        ) : statusKind === "info" ? (
          <span className="small soft">{status}</span>
        ) : (
          <span className={`status-chip ${statusKind}`} role="status">
            {statusKind === "ok" ? <CheckIcon /> : <CrossIcon />}
            {status}
          </span>
        )}
      </div>
    </section>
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
