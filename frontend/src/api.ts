import type { AnswerKey, Artifacts, CommitComment, EvalResult, LiveEval, MRDetail, MRSummary, Profile, Project, ProjectLLM, Qualification, Repo, Settings } from "./types";

export class AuthError extends Error {}

export interface RepoSuggestion {
  full_name: string;
  private: boolean;
  description: string;
  pushed_at: string | null;
  connected: boolean;
  source: "yours" | "github";
}

export interface User {
  id: number;
  email: string;
  name: string;
  is_admin: boolean;
  /** The shared quick-test account (demo / demo): demo workspace only, the owner's LLM, no settings. */
  is_demo?: boolean;
  demo_usage?: { date: string; used: number; limit: number; remaining: number };
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    credentials: "same-origin",
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (res.status === 401) {
    window.dispatchEvent(new Event("spectract:auth"));
    throw new AuthError("sign in required");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      /* not json */
    }
    throw new Error(`${res.status}: ${detail}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => req<{ status: string; version: string; database: string }>("/api/health"),
  authConfig: () => req<{ invite_required: boolean; has_users: boolean; google: boolean; demo?: boolean }>("/api/auth/config"),
  me: () => req<User>("/api/auth/me"),
  login: (email: string, password: string) => req<User>("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  signup: (body: { email: string; password: string; name: string; invite_code: string }) =>
    req<User>("/api/auth/signup", { method: "POST", body: JSON.stringify(body) }),
  logout: () => req<{ ok: boolean }>("/api/auth/logout", { method: "POST" }),
  settings: () => req<Settings>("/api/settings"),
  saveLLM: (body: LLMSettingsBody) => req<Settings["llm"]>("/api/settings/llm", { method: "PUT", body: JSON.stringify(body) }),
  testLLM: (body: LLMTestBody) =>
    req<{ ok: boolean; error?: string; model?: string }>("/api/settings/llm/test", { method: "POST", body: JSON.stringify(body) }),
  projectLLM: (project: string) => req<ProjectLLM>(`/api/project-llm?project=${encodeURIComponent(project)}`),
  saveProjectLLM: (project: string, body: LLMSettingsBody) =>
    req<ProjectLLM>(`/api/project-llm?project=${encodeURIComponent(project)}`, { method: "PUT", body: JSON.stringify(body) }),
  deleteProjectLLM: (project: string) =>
    req<ProjectLLM>(`/api/project-llm?project=${encodeURIComponent(project)}`, { method: "DELETE" }),
  qualify: (project?: string) => req<Qualification>("/api/llm/qualify", { method: "POST", body: JSON.stringify({ project }) }),
  qualification: (id: number) => req<Qualification>(`/api/llm/qualify/${id}`),
  resetWorkspace: (confirm: string) =>
    req<{ merge_requests: number; repositories: number; reviews: number }>("/api/account/reset", { method: "POST", body: JSON.stringify({ confirm }) }),
  saveGitHub: (token: string | null) => req<Settings["github"]>("/api/settings/github", { method: "PUT", body: JSON.stringify({ token }) }),
  repos: () => req<Repo[]>("/api/repos"),
  suggestRepos: (q: string) =>
    req<{ items: RepoSuggestion[]; has_token: boolean; error: string | null }>(`/api/github/suggest?q=${encodeURIComponent(q)}`),
  addRepo: (full_name: string, include_forks: boolean) =>
    req<Repo>("/api/repos", { method: "POST", body: JSON.stringify({ full_name, include_forks }) }),
  patchRepo: (id: number, body: { enabled?: boolean; include_forks?: boolean }) =>
    req<Repo>(`/api/repos/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteRepo: (id: number) => req<{ deleted: number }>(`/api/repos/${id}`, { method: "DELETE" }),
  syncRepo: (id: number) => req<{ status: string }>(`/api/repos/${id}/sync`, { method: "POST" }),
  profiles: () => req<Record<string, Profile>>("/api/profiles"),
  list: (project?: string) => req<MRSummary[]>(`/api/mrs${project ? `?project=${encodeURIComponent(project)}` : ""}`),
  projects: () => req<Project[]>("/api/projects"),
  importDataset: () => req<{ imported: number }>("/api/dataset/import", { method: "POST" }),
  importPath: (path: string) => req<{ id: string }>("/api/mrs/import", { method: "POST", body: JSON.stringify({ path }) }),
  queue: (project?: string) => req<QueueState>(`/api/queue${project ? `?project=${encodeURIComponent(project)}` : ""}`),
  pauseQueue: (project?: string) => req<QueueState>("/api/queue/pause", { method: "POST", body: JSON.stringify({ project }) }),
  resumeQueue: (project?: string) => req<QueueState>("/api/queue/resume", { method: "POST", body: JSON.stringify({ project }) }),
  reanalyzeAll: (project?: string) =>
    req<QueueState & { requeued: number }>("/api/mrs/reanalyze", { method: "POST", body: JSON.stringify({ project }) }),
  analyze: (id: string) => req<{ status: string }>(`/api/mrs/${encodeURIComponent(id)}/analyze`, { method: "POST" }),
  get: (id: string, level: number) => req<MRDetail>(`/api/mrs/${encodeURIComponent(id)}?level=${level}`),
  artifacts: (id: string) => req<Artifacts>(`/api/mrs/${encodeURIComponent(id)}/artifacts`),
  search: (id: string, q: string) =>
    req<{ artifact: string; location: string; content: string; score: number }[]>(
      `/api/mrs/${encodeURIComponent(id)}/search?q=${encodeURIComponent(q)}`,
    ),
  review: (id: string, body: unknown) =>
    req<{ id: number }>(`/api/mrs/${encodeURIComponent(id)}/reviews`, { method: "POST", body: JSON.stringify(body) }),
  comments: (id: string) => req<CommitComment[]>(`/api/mrs/${encodeURIComponent(id)}/comments`),
  addComment: (id: string, body: { body: string; author?: string; commit_ref?: string }) =>
    req<CommitComment>(`/api/mrs/${encodeURIComponent(id)}/comments`, { method: "POST", body: JSON.stringify(body) }),
  deleteComment: (id: string, commentId: number) =>
    req<{ deleted: number }>(`/api/mrs/${encodeURIComponent(id)}/comments/${commentId}`, { method: "DELETE" }),
  evaluation: () => req<EvalResult>("/api/eval"),
  liveEvaluation: (project?: string) => req<LiveEval>(`/api/eval/live${project ? `?project=${encodeURIComponent(project)}` : ""}`),
  proposeAnswerKey: (id: string) => req<AnswerKey>(`/api/mrs/${encodeURIComponent(id)}/answer-key/propose`, { method: "POST" }),
  confirmAnswerKey: (id: string, key: { defective: string[]; defect_type: string; description: string }) =>
    req<AnswerKey>(`/api/mrs/${encodeURIComponent(id)}/answer-key`, { method: "PUT", body: JSON.stringify(key) }),
  clearAnswerKey: (id: string) => req<{ answer_key: null }>(`/api/mrs/${encodeURIComponent(id)}/answer-key`, { method: "DELETE" }),
  reviewSummary: () =>
    req<{
      total: number;
      modes: Record<string, { reviews: number; median_seconds: number; mean_seconds: number; seconds: number[]; defects_caught: number; defective_artifacts: number; catch_rate: number | null; false_rejects: number }>;
    }>("/api/reviews/summary"),
};

export interface LLMSettingsBody {
  enabled: boolean;
  provider: string;
  check_model?: string | null;
  link_model?: string | null;
  api_key?: string | null;
  base_url?: string | null;
  json_mode?: string | null;
  headers?: Record<string, string> | null;
}

export interface LLMTestBody {
  provider?: string;
  api_key?: string;
  check_model?: string;
  base_url?: string;
  json_mode?: string;
  headers?: Record<string, string>;
  project?: string;
}

export interface QueueState {
  paused: boolean;
  queued: number;
  analyzing: number;
  parked: number;
  needs_llm: number;
  done: number;
  error: number;
}
