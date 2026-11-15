import { useCallback, useEffect, useState } from "react";
import { api, setAccessToken } from "./api";
import type { Settings as SettingsT } from "./types";
import Landing from "./pages/Landing";
import MRList from "./pages/MRList";
import Review from "./pages/Review";
import Evaluation from "./pages/Evaluation";
import Settings from "./pages/Settings";
import ProjectPicker from "./components/ProjectPicker";
import TeamDialog from "./components/TeamDialog";
import { IconChart, IconPullRequest, IconSliders } from "./components/icons";
import { ProjectProvider } from "./project";

function useHash(): string {
  const [hash, setHash] = useState(window.location.hash || "#/");
  useEffect(() => {
    const on = () => {
      setHash(window.location.hash || "#/");
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return hash;
}

export default function App() {
  const hash = useHash();
  const [needsToken, setNeedsToken] = useState(false);
  const [teamOpen, setTeamOpen] = useState(false);
  const [llm, setLlm] = useState<SettingsT["llm"] | null>(null);

  const loadSettings = useCallback(() => {
    api
      .settings()
      .then((s) => setLlm(s.llm))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    const onAuth = () => setNeedsToken(true);
    window.addEventListener("spectract:auth", onAuth);
    api
      .authCheck()
      .then((r) => {
        if (r.required && !r.ok) setNeedsToken(true);
        else loadSettings();
      })
      .catch(() => undefined);
    return () => window.removeEventListener("spectract:auth", onAuth);
  }, [loadSettings]);

  useEffect(() => {
    if (hash.startsWith("#/settings") === false) loadSettings();
  }, [hash, loadSettings]);

  const toggleLLM = async () => {
    if (!llm) return;
    if (!llm.has_key) {
      window.location.hash = "#/settings";
      return;
    }
    const next = await api.saveLLM({ enabled: !llm.enabled, provider: llm.provider, check_model: llm.check_model, link_model: llm.link_model });
    setLlm({ ...llm, ...next });
  };

  if (needsToken) return <TokenGate onDone={() => window.location.reload()} />;

  let page = <Landing />;
  let section = "home";
  const mr = hash.match(/^#\/mr\/(.+)$/);
  if (mr) {
    page = <Review id={decodeURIComponent(mr[1])} />;
    section = "mrs";
  } else if (hash.startsWith("#/mrs")) {
    page = <MRList />;
    section = "mrs";
  } else if (hash.startsWith("#/eval")) {
    page = <Evaluation />;
    section = "eval";
  } else if (hash.startsWith("#/settings")) {
    page = <Settings />;
    section = "settings";
  }

  const llmLabel = !llm ? "LLM" : !llm.has_key ? "LLM: add key" : llm.enabled ? "LLM: on" : "LLM: off";

  return (
    <ProjectProvider>
      <header className="navbar">
        <div className="column">
          <a href="#/" className="brand">
            <img src="/icon.svg" alt="" width={22} height={22} />
            <span>spectract</span>
          </a>
          <nav className="nav">
            <a href="#/mrs" className={section === "mrs" ? "active" : ""}>
              <IconPullRequest />
              <span>Merge requests</span>
            </a>
            <a href="#/eval" className={section === "eval" ? "active" : ""}>
              <IconChart />
              <span>Evaluation</span>
            </a>
            <a href="#/settings" className={section === "settings" ? "active" : ""}>
              <IconSliders />
              <span>Settings</span>
            </a>
          </nav>
          <div className="nav-end">
          <button
            className={`nav-toggle ${llm?.enabled && llm.has_key ? "on" : ""}`}
            onClick={toggleLLM}
            title={llm?.has_key ? `${llmLabel} - click to switch the LLM checks on or off` : "Add an API key in Settings"}
            aria-label={llmLabel}
          >
            <span className="dot" />
            <span className="nav-toggle-label">{llmLabel}</span>
          </button>
          <ProjectPicker />
          </div>
        </div>
      </header>
      {page}
      <footer className="footer">
        <div className="column">
          <button className="footer-link" onClick={() => setTeamOpen(true)}>
            Spectract Group
          </button>
          <span>Industry Project 05 · Siemens AG</span>
          <span className="spacer" />
          <span>MIT licence</span>
        </div>
      </footer>
      {teamOpen && <TeamDialog onClose={() => setTeamOpen(false)} />}
    </ProjectProvider>
  );
}

function TokenGate({ onDone }: { onDone: () => void }) {
  const [token, setToken] = useState("");
  const [error, setError] = useState("");
  const submit = async () => {
    setAccessToken(token);
    try {
      const r = await api.authCheck();
      if (r.ok) onDone();
      else setError("That token is not right.");
    } catch (e) {
      setError(String(e));
    }
  };
  return (
    <main className="landing stack">
      <h1>spectract</h1>
      <p className="soft">This workspace is protected. Enter the access token you got from its administrator.</p>
      <div className="row">
        <input type="password" style={{ flex: 1 }} value={token} onChange={(e) => setToken(e.target.value)} onKeyDown={(e) => e.key === "Enter" && submit()} placeholder="access token" />
        <button className="primary" onClick={submit} disabled={!token}>
          Continue
        </button>
      </div>
      {error && <div className="error small">{error}</div>}
    </main>
  );
}
