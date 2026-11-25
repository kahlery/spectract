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
  // side menu: collapsed (icons only) by default, the choice is remembered per browser
  const [menuOpen, setMenuOpen] = useState<boolean>(() => {
    try {
      return localStorage.getItem("spectract.menu") === "open";
    } catch {
      return false;
    }
  });
  useEffect(() => {
    try {
      localStorage.setItem("spectract.menu", menuOpen ? "open" : "closed");
    } catch {
      /* private mode: not remembered */
    }
  }, [menuOpen]);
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
  const model = llm?.check_model.split("/").pop()?.replace(":free", "") ?? "";
  const llmLabel = !llm ? "LLM" : !llm.has_key ? "Add LLM key" : model;

  const NAV = [
    { id: "mrs", href: "#/mrs", label: "Merge requests", icon: <IconPullRequest /> },
    { id: "eval", href: "#/eval", label: "Evaluation", icon: <IconChart /> },
    { id: "settings", href: "#/settings", label: "Settings", icon: <IconSliders /> },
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
          {/* phones: the sections stay in the header; wider screens use the side menu */}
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
            className={`nav-toggle ${llm?.has_key ? "on" : "missing"}`}
            title={llm?.has_key ? `Merge requests are read by ${llm.check_model} (${llm.providers[llm.provider]?.label})` : "Add your LLM key"}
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
      <div className={`app-shell${menuOpen ? " menu-open" : ""}`}>
      <aside className="sidebar" aria-label="Main menu">
        <nav className="side-nav">
          {NAV.map((n) => (
            <a key={n.id} href={n.href} className={section === n.id ? "active" : ""} title={menuOpen ? undefined : n.label}>
              {n.icon}
              <span className="side-label">{n.label}</span>
            </a>
          ))}
        </nav>
        <button
          className="side-toggle"
          onClick={() => setMenuOpen((v) => !v)}
          aria-expanded={menuOpen}
          aria-label={menuOpen ? "Collapse menu" : "Expand menu"}
          title={menuOpen ? "Collapse menu" : "Expand menu"}
        >
          <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" className="side-chev">
            <path d="M6 3l5 5-5 5" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span className="side-label">Collapse</span>
        </button>
      </aside>
      <div className="app-main">
      {llm && !llm.has_key && (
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
