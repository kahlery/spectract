export type Decision = "JUDGE" | "TRUST";
export type Question = "business_fit" | "technical_soundness" | "anti_patterns" | "long_term_health";
export type Kind = "reproducible" | "heuristic" | "llm";

export interface Finding {
  check: string;
  artifact: string;
  question: Question;
  kind: Kind;
  severity: "info" | "low" | "medium" | "high";
  message: string;
  quote: string | null;
  location: string | null;
  requirement_ids: string[];
}

export interface Evidence {
  check: string;
  artifact: string;
  question: Question;
  kind: Kind;
  passed: boolean;
  summary: string;
  metrics: Record<string, unknown>;
}

export interface NotChecked {
  artifact: string;
  check: string;
  reason: string;
}

export interface Verdict {
  artifact: string;
  decision: Decision;
  reasons: string[];
  trust_basis: string[];
  findings: Finding[];
  evidence: Evidence[];
  not_checked: NotChecked[];
}

export interface Requirement {
  id: string;
  kind: "BR" | "FR" | "AC" | "NFR";
  text: string;
  source: string;
  parent: string | null;
  refs: string[];
}

export interface TraceLink {
  requirement_id: string;
  artifact: string;
  location: string;
  method: "explicit" | "embedding" | "llm";
  score: number;
  confirmed: boolean | null;
}

export interface Analysis {
  mr_id: string;
  title: string;
  profile: string;
  level?: number;
  verdicts: Verdict[];
  merge_recommendation: Decision;
  summary_markdown: string;
  report: {
    requirements: Requirement[];
    trace: TraceLink[];
    findings: Finding[];
    evidence: Evidence[];
    not_checked: NotChecked[];
    changed_files: string[];
    llm_provider: string;
    llm_checks_ran: boolean;
    code_executed?: boolean;
    timings: Record<string, number>;
  };
}

export interface PRSource {
  source: "local" | "github";
  repo: string | null;
  pr_number: number | null;
  pr_url: string | null;
  pr_state: string | null;
  head_sha: string | null;
  pr_created_at?: string | null;
}

export interface MRSummary extends PRSource {
  id: string;
  title: string;
  status: string;
  error: string | null;
  created_at: string | null;
  analyzed_at: string | null;
  duration: number | null;
  counts: Record<string, { judge: number; trust: number }>;
  reviews: number;
}

export interface MRDetail extends PRSource {
  id: string;
  title: string;
  status: string;
  error: string | null;
  analysis: Analysis | null;
  answer_key?: AnswerKey | null;
}

export interface Settings {
  llm: {
    configured: boolean;
    enabled: boolean;
    provider: string;
    check_model: string;
    link_model: string;
    has_key: boolean;
    key_hint: string | null;
    providers: Record<string, { label: string; check_model: string; link_model: string; key_prefix?: string; help?: string }>;
  };
  github: { has_token: boolean; token_hint: string | null };
}

export interface Repo {
  id: number;
  full_name: string;
  enabled: boolean;
  include_forks: boolean;
  last_synced: string | null;
  last_error: string | null;
  pull_requests: number;
  poll_seconds: number;
}

export interface Artifacts {
  texts: Record<string, string>;
  files: Record<string, { head: string | null; base: string | null; diff: string; kind: "test" | "doc" | "source" }>;
  agent_report: Record<string, number> | null;
  regression_tests: string[];
}

/** One strictness level (0, 20, ..., 100) as /api/profiles returns it, keyed by its string value. */
export interface Profile {
  level: number;
  name: string;
  label: string;
  description: string;
  judge_severity: string | null;
  judge_severity_reproducible: string | null;
  min_mutation_score: number;
  min_changed_line_coverage: number;
  missing_evidence: boolean;
  failing_evidence: "proof" | "all";
  require_regression: boolean;
  distrust_code_if_tests_judged: boolean;
  require_llm_checks: string[];
  always_judge: string[];
}

export interface Score {
  defective_artifacts: number;
  missed_defects: number;
  caught_defects: number;
  false_alarms: number;
  clean_artifacts: number;
  trusted_artifacts: number;
  trust_rate: number;
  miss_rate: number;
  false_alarm_rate: number;
  merge_requests_missed: number;
  correct_merge_requests_flagged: number;
  correct_merge_requests: number;
  detection_by_type: Record<string, string>;
  detection_with_specific_finding_by_type: Record<string, string>;
  kpi4_detection_rate: number | null;
}

export interface KpiTarget {
  kpi: string;
  label: string;
  profile: string | null;
  kickoff: string;
  suggested: string;
  value: string;
  met: boolean | null;
  why: string;
}

export interface Recommendation {
  profile: string | null;
  reason: string;
  miss_cost?: number;
  costs: Record<string, number>;
  targets: KpiTarget[];
}

export interface AnswerKey {
  defective: string[];
  defect_type: string;
  description: string;
  status: "proposed" | "confirmed" | "test_set";
  editable: boolean;
  evidence?: { artifact: string; quote: string; reason: string }[];
  dropped_without_quote?: number;
  model?: string | null;
  confirmed_by?: string;
}

export interface LiveEval {
  bundles: number;
  defective_merge_requests: number;
  profiles: string[];
  scores: Record<string, Score>;
  rows: { bundle: string; title: string; defect_type: string; defective: string[]; description: string; methods: Record<string, Record<string, Decision>> }[];
  recommendation: Recommendation;
  proposed_waiting: number;
  unlabelled: number;
}

export interface EvalResult {
  recommendation?: Recommendation;
  generated_at: string;
  bundles: number;
  llm: string;
  profiles: string[];
  scores: Record<string, Score>;
  kpis: Record<string, any>;
  rows: { bundle: string; defect_type: string; defective: string[]; description: string; methods: Record<string, Record<string, Decision>> }[];
}

export interface Project {
  id: string;
  name: string;
  kind: "local" | "github";
  repo_id?: number;
  merge_requests: number;
  analysed: number;
  enabled?: boolean;
  last_synced?: string | null;
  last_error?: string | null;
  skipped_forks?: number;
  include_forks?: boolean;
}
