import { useEffect, useState } from "react";
import { api } from "../api";
import type { Repo, Settings as SettingsT } from "../types";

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
      <LLMCard settings={settings} onSaved={reload} />
      <GitHubCard settings={settings} onSaved={reload} />
    </main>
  );
}

function LLMCard({ settings, onSaved }: { settings: SettingsT; onSaved: () => void }) {
  const llm = settings.llm;
  const [enabled, setEnabled] = useState(llm.enabled);
  const [provider, setProvider] = useState(llm.provider);
  const [key, setKey] = useState("");
  const [checkModel, setCheckModel] = useState(llm.check_model);
  const [linkModel, setLinkModel] = useState(llm.link_model);
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);

  const switchProvider = (p: "openrouter" | "anthropic") => {
    setProvider(p);
    setCheckModel(llm.providers[p].check_model);
    setLinkModel(llm.providers[p].link_model);
    setKey("");
  };
  const keyStoredForProvider = llm.has_key && llm.provider === provider;

  const save = async () => {
    setBusy(true);
    setStatus("");
    try {
      await api.saveLLM({ enabled, provider, check_model: checkModel, link_model: linkModel, api_key: key ? key : null });
      setKey("");
      setStatus("Saved. New analyses use these settings; use “Re-run analysis” on a merge request to refresh it.");
      onSaved();
    } catch (e) {
      setStatus(String(e));
    } finally {
      setBusy(false);
    }
  };

  const test = async () => {
    setBusy(true);
    setStatus("Testing…");
    try {
      const r = await api.testLLM({ provider, api_key: key || undefined, check_model: checkModel });
      setStatus(r.ok ? `Key works (${r.model}).` : `Test failed: ${r.error ?? "unexpected reply"}`);
    } catch (e) {
      setStatus(String(e));
    } finally {
      setBusy(false);
    }
  };

  const removeKey = async () => {
    await api.saveLLM({ enabled: false, provider, check_model: checkModel, link_model: linkModel, api_key: "" });
    setEnabled(false);
    setStatus("Key removed and LLM checks switched off.");
    onSaved();
  };

  return (
    <section className="card stack">
      <div className="row">
        <h2>LLM checks</h2>
        <div className="spacer" />
        <div className="segmented">
          <button className={enabled ? "on" : ""} onClick={() => setEnabled(true)}>
            On
          </button>
          <button className={!enabled ? "on" : ""} onClick={() => setEnabled(false)}>
            Off
          </button>
        </div>
      </div>
      <p className="soft">
        When off, Spectract runs only its deterministic checks. When on, four extra checks read the requirements, code, tests and
        docs. They can only raise concerns, never approve.
      </p>
      <div className="stack-sm">
        <div className="small muted">Provider</div>
        <div className="segmented">
          {(["openrouter", "anthropic"] as const).map((p) => (
            <button key={p} className={provider === p ? "on" : ""} onClick={() => switchProvider(p)}>
              {llm.providers[p].label}
            </button>
          ))}
        </div>
      </div>
      <div className="stack-sm">
        <div className="small muted">
          API key{" "}
          {keyStoredForProvider ? <span>· stored: {llm.key_hint}</span> : <span>· none stored for this provider</span>}
        </div>
        <div className="row">
          <input
            type="password"
            autoComplete="off"
            style={{ flex: 1, minWidth: 260 }}
            placeholder={provider === "openrouter" ? "sk-or-v1-…" : "sk-ant-…"}
            value={key}
            onChange={(e) => setKey(e.target.value)}
          />
          {keyStoredForProvider && <button onClick={removeKey}>Remove key</button>}
        </div>
        <div className="small muted">
          {provider === "openrouter"
            ? "Create one at openrouter.ai/keys. Models ending in :free cost nothing but are rate limited (about 50 requests per day without credits)."
            : "Create one in the Claude Console (platform.claude.com) under API keys."}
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
        <button className="primary" onClick={save} disabled={busy || (enabled && !key && !keyStoredForProvider)}>
          Save
        </button>
        <button onClick={test} disabled={busy || (!key && !keyStoredForProvider)}>
          Test key
        </button>
        <span className="small soft">{enabled && !key && !keyStoredForProvider ? "Enter a key to switch the LLM checks on." : status}</span>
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

  const add = async () => {
    setStatus("Connecting…");
    try {
      await api.addRepo(name, forks);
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
          <input
            type="password"
            autoComplete="off"
            style={{ flex: 1, minWidth: 260 }}
            placeholder="github_pat_… (read access to contents and pull requests)"
            value={token}
            onChange={(e) => setToken(e.target.value)}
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
        <input style={{ flex: 1, minWidth: 260 }} placeholder="owner/repository" value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === "Enter" && name && add()} />
        <div className="segmented" title="Pull requests from forks run code from people outside your team on this server.">
          <button className={!forks ? "on" : ""} onClick={() => setForks(false)}>
            Own branches
          </button>
          <button className={forks ? "on" : ""} onClick={() => setForks(true)}>
            + forks
          </button>
        </div>
        <button className="primary" disabled={!name} onClick={add}>
          Connect
        </button>
      </div>
      <p className="small muted">
        Spectract runs each pull request's tests on this server. Only connect repositories whose contributors you trust, and leave
        forks off unless the server is isolated.
      </p>
      {status && <div className="small soft">{status}</div>}
    </section>
  );
}
