# Judge-or-Trust guideline

For each artifact that a spec-driven AI coding agent produces, this guideline sets out:

1. **Trust when**: the evidence that makes manual review unnecessary.
2. **Judge with**: what a human needs in order to judge the artifact with reasonable effort.
3. **Always human**: where human judgment cannot be replaced.

Two rules apply to every artifact:

- **Only reproducible evidence earns trust.** "Reproducible" means Spectract produced the evidence itself and anyone can
  re-run it: re-executed tests, mutation score, coverage, static analysis, deterministic tracing. Agent claims, LLM
  verdicts and heuristics can only send an artifact to Judge.
- **Errors travel down the chain.** A flaw in the specification produces code, tests and documentation that agree with
  each other and are all wrong. Trust in code is borrowed from trust in the tests, and trust in the tests is
  borrowed from the acceptance criteria. Never trust a link in the chain whose upstream link is under suspicion.

---

## Specification

| | |
|---|---|
| **Trust when** | Every business requirement is carried into a functional requirement (explicit `BR-n` reference). Every functional requirement has at least one acceptance criterion with concrete inputs and outcomes. No `[NEEDS CLARIFICATION]` markers and no vague wording (*reasonable, appropriate, fast, etc.*). Every number and boundary in the business requirement reappears unchanged (*at least 30.00* stays `>=` 30.00). No two acceptance criteria describe the same situation with different outcomes. |
| **Judge with** | The business requirements and the spec side by side, with the requirement trace (BR → FR → AC) and every lost number or boundary highlighted. |
| **Always human** | Whether the requirements describe what the business actually needs. No check can tell whether the product owner's intent was captured. The Strict profile therefore always sends the specification to Judge. |

## Plan and tasks

| | |
|---|---|
| **Trust when** | Every functional requirement and acceptance criterion is referenced by id, including ranges such as `FR-1 .. FR-4`, and every file a task names exists or is introduced by the plan. |
| **Judge with** | The list of requirements that were dropped, and of tasks that touch files the plan never mentions. |
| **Always human** | Architectural fit: whether the plan's design suits the system's long-term direction. |

## Code

| | |
|---|---|
| **Trust when** | The tests are trusted (see below). Tests re-run green. Changed-line coverage meets the profile threshold. Tests of earlier requirements still pass (verification gate). ruff and mypy are clean. There are no swallowed errors, no values special-cased from the tests, and no changes outside the task scope. Every business constant on a changed line comes from a requirement. Every comparison matches the stated boundary. There is no new public function or method without a requirement. |
| **Judge with** | The diff, with the failing evidence attached to the line it concerns: surviving mutants, uncovered lines, unexplained constants, contradicted boundaries, broken earlier requirements with the regression test that caught them. |
| **Always human** | Security-sensitive changes, data migrations and changes whose correctness depends on knowledge outside the repository. Teams should configure the Strict profile per module for such code. |

## Tests

| | |
|---|---|
| **Trust when** | Every acceptance criterion is covered by a test that references it. Each such test expects the outcome the criterion states, including rejection versus success. Mutation score on the changed lines meets the profile threshold. There are no skipped, assertion-free or weak-only tests. Expected values are not derived from the implementation's own constants. No existing test was deleted or weakened. |
| **Judge with** | The surviving mutants (the exact line and change that the tests did not notice), the untested acceptance criteria, and side-by-side test expectations versus acceptance-criterion outcomes. |
| **Always human** | Whether the acceptance criteria themselves are the right examples. Tests can only be as good as the specification they verify. |

## Test results

| | |
|---|---|
| **Trust when** | Spectract re-ran the suite itself and the result matches what the agent reported. |
| **Judge with** | The difference between the agent's report and the re-run. |
| **Always human** | Never needed if the re-run is reproducible. Test results reported by an agent are never evidence on their own. |

## Documentation

| | |
|---|---|
| **Trust when** | Documentation was updated with the code. Every documented function exists with the documented parameters. Every stated value and boundary appears in the requirements or the code, with the same meaning. |
| **Judge with** | The documentation diff, with each mismatching statement linked to the requirement or code it contradicts. |
| **Always human** | Free-text claims without code references or numbers (tone, completeness, audience). These are only covered by the LLM documentation check, which can flag but not approve. |

## Merge request

The merge request is the sum of its artifacts. Recommend **TRUST** only if every artifact is trusted. Otherwise the
summary lists the Judge items first, then the Trust items with their evidence, then what was not checked. A human
always makes, and records, the merge decision.

---

## Choosing a profile

| Profile | Use for | Behaviour | Measured on the demo test set (no LLM) |
|---|---|---|---|
| Strict | safety- or money-critical modules | any finding forces Judge; spec always judged; LLM checks required | 0 missed defects, 82 false alarms |
| Balanced | default | medium and high findings force Judge | 1 missed defect, 8 false alarms |
| Lean | prototypes, low-risk internal code | only high findings force Judge | 2 missed defects, 4 false alarms |

The defects that Lean and Balanced missed were a truncation bug (`int(...)` applied to a money amount) and an
off-by-one at a time boundary. Neither was caught by tests, and neither carries a textual signal that a
deterministic rule can see. These are the cases the semantic LLM check, and human judgment, exist for.
