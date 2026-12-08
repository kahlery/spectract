"""Shared state for one check run."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..bundle import Bundle
from ..llm.base import LLMClient
from ..models import ArtifactType, Evidence, EvidenceKind, Finding, NotChecked, Question, TraceLink


@dataclass
class CheckContext:
    bundle: Bundle
    llm: LLMClient | None = None
    trace: list[TraceLink] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    not_checked: list[NotChecked] = field(default_factory=list)
    results: dict[str, Any] = field(default_factory=dict)

    def flag(
        self,
        check: str,
        artifact: ArtifactType,
        question: Question,
        kind: EvidenceKind,
        severity: str,
        message: str,
        quote: str | None = None,
        location: str | None = None,
        requirement_ids: list[str] | None = None,
        evidence_type: str | None = None,
        probe_code: str | None = None,
        probe_output: str | None = None,
    ) -> None:
        self.findings.append(
            Finding(
                check=check, artifact=artifact, question=question, kind=kind, severity=severity,  # type: ignore[arg-type]
                message=message, quote=(quote.strip()[:400] if quote else None), location=location,
                requirement_ids=requirement_ids or [], evidence_type=evidence_type,  # type: ignore[arg-type]
                probe_code=probe_code, probe_output=(probe_output[:2000] if probe_output else None),
            )
        )

    def record(
        self,
        check: str,
        artifact: ArtifactType,
        question: Question,
        kind: EvidenceKind,
        passed: bool,
        summary: str,
        **metrics: Any,
    ) -> None:
        self.evidence.append(
            Evidence(check=check, artifact=artifact, question=question, kind=kind, passed=passed,
                     summary=summary, metrics=metrics)
        )

    def skip(self, artifact: ArtifactType, check: str, reason: str) -> None:
        self.not_checked.append(NotChecked(artifact=artifact, check=check, reason=reason))

    def links_for(self, requirement_id: str, artifact: ArtifactType | None = None) -> list[TraceLink]:
        return [
            t for t in self.trace
            if t.requirement_id == requirement_id
            and (artifact is None or t.artifact == artifact)
            and t.confirmed is not False
        ]
