import type { Decision } from "../types";

export const ARTIFACT_LABEL: Record<string, string> = {
  specification: "Specification",
  plan: "Plan",
  tasks: "Tasks",
  code: "Code",
  tests: "Tests",
  test_results: "Test results",
  documentation: "Documentation",
  merge_request: "Merge request",
};

export const QUESTION_LABEL: Record<string, string> = {
  business_fit: "Business fit",
  technical_soundness: "Technical soundness",
  anti_patterns: "Anti-patterns",
  long_term_health: "Long-term health",
};

export const QUESTION_HINT: Record<string, string> = {
  business_fit: "Implements the requirements and acceptance criteria, no more and no less?",
  technical_soundness: "Do the tests pass on re-run, and are they strong enough to catch errors?",
  anti_patterns: "Does it contain known AI shortcuts?",
  long_term_health: "Do earlier requirements still work; will the code stay easy to change?",
};

export function VerdictBadge({ decision }: { decision: Decision | null }) {
  if (!decision) return <span className="badge neutral">—</span>;
  return decision === "JUDGE" ? (
    <span className="badge judge" title="A human must judge this artifact">
      <span className="dot" />
      Judge
    </span>
  ) : (
    <span className="badge trust" title="Reproducible evidence makes manual review unnecessary">
      <span className="dot" />
      Trust
    </span>
  );
}

export function KindTag({ kind }: { kind: string }) {
  const label = kind === "reproducible" ? "verified" : kind === "llm" ? "AI check" : "heuristic";
  const title =
    kind === "reproducible"
      ? "Spectract reproduced this itself (re-run, measurement, static analysis)"
      : kind === "llm"
        ? "Produced by an AI check: can only flag, never approve"
        : "Deterministic rule that indicates a likely problem: can only flag";
  return (
    <span className="kind" title={title}>
      {label}
    </span>
  );
}

export function formatSeconds(s: number): string {
  const m = Math.floor(s / 60);
  const sec = Math.floor(s % 60);
  return `${m}:${sec.toString().padStart(2, "0")}`;
}

export function Diff({ text }: { text: string }) {
  return (
    <pre className="code">
      {text.split("\n").map((line, i) => (
        <div
          key={i}
          className={
            line.startsWith("+") && !line.startsWith("+++")
              ? "diff-add"
              : line.startsWith("-") && !line.startsWith("---")
                ? "diff-del"
                : line.startsWith("@@")
                  ? "diff-hunk"
                  : undefined
          }
        >
          {line || " "}
        </div>
      ))}
    </pre>
  );
}
