"""Domain model shared by the pipeline, the decision engine, the API and the evaluation."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class ArtifactType(str, Enum):
    SPECIFICATION = "specification"
    PLAN = "plan"
    TASKS = "tasks"
    CODE = "code"
    TESTS = "tests"
    TEST_RESULTS = "test_results"
    DOCUMENTATION = "documentation"
    MERGE_REQUEST = "merge_request"


# Artifacts that receive an individual Judge/Trust decision (the merge request is the aggregate).
DECIDED_ARTIFACTS = [a for a in ArtifactType if a is not ArtifactType.MERGE_REQUEST]


class Question(str, Enum):
    BUSINESS_FIT = "business_fit"
    TECHNICAL = "technical_soundness"
    ANTI_PATTERNS = "anti_patterns"
    LONG_TERM = "long_term_health"


class EvidenceKind(str, Enum):
    # Reproducible: Spectract re-ran or re-computed it itself (tests, mutation, static analysis, tracing).
    REPRODUCIBLE = "reproducible"
    # Heuristic: deterministic rule that indicates a likely problem but is no proof. Can only flag.
    HEURISTIC = "heuristic"
    # LLM: produced by a language model. Can only flag, never approve.
    LLM = "llm"


SEVERITY_ORDER = {"info": 0, "low": 1, "medium": 2, "high": 3}
Severity = Literal["info", "low", "medium", "high"]


class Finding(BaseModel):
    """Something that speaks against trusting an artifact. Always points at a quote or location."""

    check: str
    artifact: ArtifactType
    question: Question
    kind: EvidenceKind
    severity: Severity
    message: str
    quote: str | None = None
    location: str | None = None
    requirement_ids: list[str] = Field(default_factory=list)
    evidence_type: Literal["quote", "probe", "static", "execution"] | None = None
    probe_code: str | None = None
    probe_output: str | None = None


class Evidence(BaseModel):
    """A measured fact about an artifact (positive or negative)."""

    check: str
    artifact: ArtifactType
    question: Question
    kind: EvidenceKind
    passed: bool
    summary: str
    metrics: dict[str, Any] = Field(default_factory=dict)


class NotChecked(BaseModel):
    artifact: ArtifactType
    check: str
    reason: str


class Requirement(BaseModel):
    id: str
    kind: Literal["BR", "FR", "AC", "NFR"]
    text: str
    source: str  # file the requirement was read from
    parent: str | None = None  # AC -> FR
    refs: list[str] = Field(default_factory=list)  # FR -> BR references


class TraceLink(BaseModel):
    requirement_id: str
    artifact: ArtifactType
    location: str
    method: Literal["explicit", "embedding", "llm"]
    score: float = 1.0
    confirmed: bool | None = None  # LLM confirmation, None = not asked


class ArtifactVerdict(BaseModel):
    artifact: ArtifactType
    decision: Literal["JUDGE", "TRUST"]
    reasons: list[str]
    trust_basis: list[str] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    not_checked: list[NotChecked] = Field(default_factory=list)


class ChangedSymbol(BaseModel):
    """A changed Python symbol or configuration file in the merge request."""

    path: str
    symbol: str
    kind: Literal["function", "method", "class", "constant", "module", "deleted_symbol", "config"]
    added_lines: list[int] = Field(default_factory=list)
    removed_lines: list[int] = Field(default_factory=list)
    declared: bool = False
    declared_via: list[str] = Field(default_factory=list)


class ImpactedTest(BaseModel):
    """A test impacted by the merge request's changed symbols (dynamically and/or statically)."""

    nodeid: str
    file: str
    name: str
    source: Literal["repo", "regression"]
    detection: Literal["dynamic", "static", "both"]
    phases: list[str] = Field(default_factory=list)
    is_new_or_modified: bool = False
    requirement_ids: list[str] = Field(default_factory=list)
    covered_symbols: list[str] = Field(default_factory=list)


class UndeclaredImpact(BaseModel):
    """A changed symbol not declared in the MR spec/tasks that impacts existing tests or requirements."""

    path: str
    symbol: str
    reason: Literal[
        "untraced_symbol_hits_earlier_requirement",
        "untraced_symbol_hits_existing_tests",
        "out_of_scope_ripple",
        "deleted_symbol_still_referenced",
        "changed_config_with_consumers",
    ]
    evidence_kind: EvidenceKind
    impacted_tests: list[str] = Field(default_factory=list)
    impacted_requirements: list[str] = Field(default_factory=list)
    downstream_modules: list[str] = Field(default_factory=list)


class ImpactRadius(BaseModel):
    """Hybrid (dynamic per-test coverage + static AST graph) change impact analysis for one MR."""

    mode: Literal["hybrid", "static"]
    changed_symbols: list[ChangedSymbol] = Field(default_factory=list)
    impacted_tests: list[ImpactedTest] = Field(default_factory=list)
    recommended_tests: list[str] = Field(default_factory=list)
    downstream_modules: list[str] = Field(default_factory=list)
    impacted_earlier_requirements: list[str] = Field(default_factory=list)
    declared_earlier_requirements: list[str] = Field(default_factory=list)
    undeclared_impacts: list[UndeclaredImpact] = Field(default_factory=list)
    blind_spots: list[str] = Field(default_factory=list)


class CheckReport(BaseModel):
    """Everything the checks produced for one merge request. Independent of the strictness level."""

    mr_id: str
    title: str
    requirements: list[Requirement]
    trace: list[TraceLink]
    findings: list[Finding]
    evidence: list[Evidence]
    not_checked: list[NotChecked]
    changed_files: list[str]
    llm_provider: str
    llm_checks_ran: bool
    code_executed: bool = True  # False: tests, coverage, mutation and regression were not run (static evidence only)
    timings: dict[str, float] = Field(default_factory=dict)
    llm_summary: str | None = None
    impact: ImpactRadius | None = None
    llm_usage: dict[str, Any] | None = None


class Analysis(BaseModel):
    """A check report combined with a strictness level (0, 20, ..., 100)."""

    mr_id: str
    title: str
    profile: str  # the level as a string ("60"); kept for older clients
    level: int | None = None
    verdicts: list[ArtifactVerdict]
    merge_recommendation: Literal["JUDGE", "TRUST"]
    summary_markdown: str
    report: CheckReport
