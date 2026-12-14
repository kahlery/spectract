import { useCallback, useEffect, useState } from "react";
import { api, type User } from "./api";
import { UserContext } from "./auth";
import AuthPage from "./pages/AuthPage";
import UserMenu from "./components/UserMenu";
import type { Settings as SettingsT } from "./types";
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
  const [user, setUser] = useState<User | null | undefined>(undefined); // undefined = still checking
  const [teamOpen, setTeamOpen] = useState(false);
  const [llm, setLlm] = useState<SettingsT["llm"] | null>(null);

  const loadSettings = useCallback(() => {
    api
      .settings()
      .then((s) => setLlm(s.llm))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    const onAuth = () => setUser(null);
    window.addEventListener("spectract:auth", onAuth);
    api
      .me()
      .then(setUser)
      .catch(() => setUser(null));
    return () => window.removeEventListener("spectract:auth", onAuth);
  }, []);

  useEffect(() => {
    if (user && !hash.startsWith("#/settings")) loadSettings();
  }, [hash, user, loadSettings]);

  if (user === undefined) return null;
  if (user === null)
    return (
      <AuthPage
        onSignedIn={(u) => {
          setUser(u);
          loadSettings();
        }}
      />
    );

  // Signed-in users land directly on the merge requests of their project.
  let page = <MRList />;
  let section = "mrs";
  const mr = hash.match(/^#\/mr\/(.+)$/);
  if (mr) {
    page = <Review id={decodeURIComponent(mr[1])} />;
    section = "mrs";
  } else if (hash.startsWith("#/eval")) {
    page = <Evaluation />;
    section = "eval";
  } else if (hash.startsWith("#/settings")) {
    page = <Settings />;
    section = "settings";
  }

  // The LLM is not optional: the chip shows which model reads the merge requests, or asks for a key.
  // The demo account has no LLM of its own: its analyses use the owner's (and it cannot change that).
  const demo = !!user.is_demo;
  const model = llm?.check_model.split("/").pop()?.replace(":free", "") ?? "";
  const llmLabel = demo ? "Owner's LLM" : !llm ? "LLM" : !llm.ready ? "Add LLM key" : model;
  const llmReady = demo || !!llm?.ready;
  const llmTitle = demo
    ? "Demo account: merge requests are analysed with the owner's LLM"
    : llm?.ready
      ? `Merge requests are read by ${llm.check_model} (${llm.providers[llm.provider]?.label ?? llm.provider})`
      : "Add your LLM key";

  const NAV = [
    { id: "mrs", href: "#/mrs", label: "Merge requests", short: "MRs", icon: <IconPullRequest /> },
    { id: "eval", href: "#/eval", label: "Evaluation", short: "Evaluation", icon: <IconChart /> },
    { id: "settings", href: "#/settings", label: demo ? "Demo" : "Settings", short: demo ? "Demo" : "Settings", icon: <IconSliders /> },
  ];

  return (
    <UserContext.Provider value={user}>
    <ProjectProvider>
      <header className="navbar">
        <div className="bar">
          <a href="#/mrs" className="brand">
            <img src="/icon.svg" alt="" width={22} height={22} />
            <span className="brand-text">
              <span className="brand-name">spectract</span>
              <span className="brand-sub">for Siemens AG</span>
            </span>
          </a>
          {/* phones only: wider screens have everything in the side menu */}
          <nav className="nav nav-top" aria-label="Sections">
            {NAV.map((n) => (
              <a key={n.id} href={n.href} className={section === n.id ? "active" : ""} aria-label={n.label}>
                {n.icon}
                <span>{n.label}</span>
              </a>
            ))}
          </nav>
          <div className="nav-end">
          <a
            href="#/settings"
            className={`nav-toggle ${llmReady ? "on" : "missing"}`}
            title={llmTitle}
            aria-label={llmLabel}
          >
            <span className="dot" />
            <span className="nav-toggle-label">{llmLabel}</span>
          </a>
          <ProjectPicker />
          <UserMenu user={user} />
          </div>
        </div>
      </header>
      <div className="app-shell">
      <aside className="sidebar" aria-label="Main menu">
        <div className="side-panel">
          <a href="#/mrs" className="side-item side-brand" aria-label="spectract for Siemens AG" title="spectract · for Siemens AG">
            <span className="side-icon"><img src="/icon.svg" alt="" width={28} height={28} /></span>
          </a>
          <nav className="side-nav">
            {NAV.map((n) => (
              <a key={n.id} href={n.href} className={`side-item${section === n.id ? " active" : ""}`} title={n.label}>
                <span className="side-icon">{n.icon}</span>
                <span className="side-name">{n.short}</span>
              </a>
            ))}
          </nav>
          <div className="side-foot">
            <a
              href="#/settings"
              className={`side-item side-llm ${llmReady ? "on" : "missing"}`}
              aria-label={llmLabel}
              title={llmTitle}
            >
              <span className="side-icon"><span className="dot" /></span>
              <span className="side-name">LLM</span>
            </a>
            <ProjectPicker side />
            <UserMenu user={user} side />
          </div>
        </div>
      </aside>
      <div className="app-main">
      {demo && (
        <div className="notice">
          <div className="column">
            <span>You are using the shared demo account: the demo merge requests, analysed with the owner's LLM. Settings, keys and repositories need your own account.</span>
            <a href="#/settings">About the demo</a>
          </div>
        </div>
      )}
      {!demo && llm && !llm.ready && (
        <div className="notice">
          <div className="column">
            <span>Spectract reads every merge request with your own LLM. Add a key from OpenRouter, Claude, OpenAI, Gemini or another provider to start analysing.</span>
            <a href="#/settings">Add key</a>
          </div>
        </div>
      )}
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
      </div>
      </div>
      {teamOpen && <TeamDialog onClose={() => setTeamOpen(false)} />}
    </ProjectProvider>
    </UserContext.Provider>
  );
}
