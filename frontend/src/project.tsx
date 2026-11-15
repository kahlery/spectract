import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api } from "./api";
import type { Project } from "./types";

const KEY = "spectract.project";

interface ProjectState {
  project: Project | null;
  projects: Project[];
  select: (id: string) => void;
  refresh: () => Promise<Project[]>;
}

const Ctx = createContext<ProjectState>({ project: null, projects: [], select: () => undefined, refresh: async () => [] });

function saved(): string {
  try {
    return window.localStorage.getItem(KEY) ?? "";
  } catch {
    return "";
  }
}

export function ProjectProvider({ children }: { children: ReactNode }) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [selected, setSelected] = useState<string>(saved());

  const refresh = useCallback(async () => {
    try {
      const list = await api.projects();
      setProjects(list);
      return list;
    } catch {
      return [];
    }
  }, []);

  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 15000);
    return () => clearInterval(t);
  }, [refresh]);

  const select = useCallback((id: string) => {
    setSelected(id);
    try {
      window.localStorage.setItem(KEY, id);
    } catch {
      /* storage unavailable */
    }
  }, []);

  // Fall back to the first GitHub project, else the local workspace.
  const project =
    projects.find((p) => p.id === selected) ?? projects.find((p) => p.kind === "github") ?? projects.find((p) => p.kind === "local") ?? null;

  return <Ctx.Provider value={{ project, projects, select, refresh }}>{children}</Ctx.Provider>;
}

export const useProject = () => useContext(Ctx);
