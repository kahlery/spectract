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
  evidence_type?: "quote" | "probe" | "static" | "execution" | null;
  probe_code?: string | null;
  probe_output?: string | null;
}

export interface ChangedSymbol {
  path: string;
  symbol: string;
  kind: "function" | "method" | "class" | "constant" | "module" | "deleted_symbol" | "config";
  added_lines: number[];
  removed_lines: number[];
  declared: boolean;
  declared_via: string[];
}

export interface ImpactedTest {
  nodeid: string;
  file: string;
  name: string;
  source: "repo" | "regression";
  detection: "dynamic" | "static" | "both";
  phases: string[];
  is_new_or_modified: boolean;
  requirement_ids: string[];
  covered_symbols: string[];
}

export interface UndeclaredImpact {
  path: string;
  symbol: string;
  reason: string;
  evidence_kind: Kind;
  impacted_tests: string[];
  impacted_requirements: string[];
  downstream_modules: string[];
}

export interface ImpactRadius {
  mode: "hybrid" | "static";
  changed_symbols: ChangedSymbol[];
  impacted_tests: ImpactedTest[];
  recommended_tests: string[];
  downstream_modules: string[];
  impacted_earlier_requirements: string[];
  declared_earlier_requirements: string[];
  undeclared_impacts: UndeclaredImpact[];
  blind_spots: string[];
}

export interface LLMUsage {
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  reasoning_tokens: number;
  total_tokens: number;
  estimated_cost_usd: number;
  calls: number;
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
    llm_summary?: string | null;
    impact?: ImpactRadius | null;
    llm_usage?: LLMUsage | null;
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

export interface CommitComment {
  id: number;
  mr_id: string;
  author: string;
  commit_ref: string;
  body: string;
  created_at: string | null;
}

export interface Qualification {
  id: number;
  status: "running" | "done" | "error";
  progress: { done?: number; total?: number; current?: string };
  error: string | null;
  model: string | null;
  created_at: string | null;
  finished_at: string | null;
  stale: boolean;
  result: QualificationResult | null;
}

export type LevelStatus = "recommended" | "noisy" | "not_recommended";

export interface QualificationResult {
  generated_at: string;
  provider: string;
  check_model: string;
  link_model: string;
  bundles: string[];
  metrics: {
    calls: number;
    first_try_compliance: number | null;
    compliance_after_repair: number | null;
    repaired_calls: number;
    invalid_after_repair: number;
    request_errors: number;
    quotes_kept: number;
    quotes_dropped: number;
    quote_validity: number | null;
    llm_checks_ran: number;
    llm_checks_total: number;
    defective_artifacts: number;
    caught: number;
    catch_rate: number | null;
    clean_artifacts: number;
    false_alarms: number;
    false_alarm_rate: number | null;
    latency: { mean: number | null; median: number | null; p95: number | null; max: number | null };
    tokens: { prompt: number; completion: number; calls_reporting: number } | null;
  };
  recommendation: { max_level: number; summary: string; levels: Record<string, { status: LevelStatus; reasons: string[] }> };
  sample_errors: string[];
}

/** One LLM configuration (a user's own, or a project's), as the server shows it: secrets only as hints. */
export interface LLMConfig {
  configured: boolean;
  enabled: boolean;
  provider: string;
  check_model: string;
  link_model: string;
  base_url: string | null;
  json_mode: string | null;
  has_key: boolean;
  key_hint: string | null;
  header_names: string[];
  header_hints: Record<string, string | null>;
  ready: boolean;
  config_key: string;
  fingerprint: string;
  qualification: Qualification | null;
  set_by?: string | null;
  updated_at?: number | null;
}

export interface ProviderInfo {
  label: string;
  check_model: string;
  link_model: string;
  key_prefix?: string;
  help?: string;
  custom?: boolean;
}

export interface Settings {
  llm: LLMConfig & { providers: Record<string, ProviderInfo>; json_modes: Record<string, string> };
  github: { has_token: boolean; token_hint: string | null };
}

export interface LLMSource {
  scope: "project" | "user" | "none" | "error";
  project?: string | null;
  provider?: string;
  check_model?: string;
  label?: string;
  error?: string;
}

export interface ProjectLLM {
  project: string;
  can_manage: boolean;
  config: LLMConfig | null;
  effective: LLMSource;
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
