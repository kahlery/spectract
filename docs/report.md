# Spectract: short report for Siemens AG

**Project:** Industry Project 05, *Judge or Trust? How Humans Stay the Decision Makers in Spec-Driven AI Development*
**Team:** Group 4, Heilbronn · **Status:** working prototype, evaluated on the planted-defect test set with deterministic checks

## 1. Question

AI coding agents produce specifications, plans, tasks, code, tests and documentation faster than people can read
them. For each artifact, a reviewer needs one of two things: support to **judge** it with reasonable effort, or evidence
strong enough to **trust** it without reading it. Spectract makes that choice explicit, per artifact, with evidence.

## 2. What we built

- A pipeline (LangGraph) that collects evidence on four questions for every artifact:
  - **Business fit:** requirement tracing BR → FR → AC → code/tests/docs; lost or changed numbers and boundaries;
    tests that expect a different outcome than their acceptance criterion; unrequested code.
  - **Technical soundness:** Spectract re-runs the tests itself, measures coverage of the changed lines, runs
    mutation testing on the changed lines, and runs ruff and mypy.
  - **Anti-patterns:** skipped, weak, assertion-free or mirroring tests; deleted tests; swallowed errors; values
    hard-coded from the tests; changes outside the task scope.
  - **Long-term health:** a verification gate that re-runs the tests of earlier requirements on every change, plus
    complexity and duplication checks.
- Four LLM checks (specification, business fit, anti-patterns, documentation), which can only raise flags. Every AI
  finding must quote the artifact verbatim, or it is discarded.
- A transparent decision rule set with three strictness profiles (Strict, Balanced, Lean) in one YAML file.
- A review UI. It shows the Judge items first, the Trust items with their evidence and what was not checked, a
  requirement trace matrix, and semantic search over the artifacts. It records each reviewer's decision and the
  time taken, with or without Spectract (study mode).
- A planted-defect test set: 3 feature tasks of a demo service with written business rules, each in a correct
  version plus 8–9 versions with exactly one planted defect (28 merge requests, 196 artifacts).

## 3. Results (deterministic checks only)

| Method | Defective artifacts wrongly trusted | Clean artifacts sent to Judge | Artifacts trusted |
|---|---|---|---|
| Strict | 0 of 31 | 82 of 165 | 42 % |
| Balanced | 1 of 31 | 8 of 165 | 81 % |
| Lean | 2 of 31 | 4 of 165 | 83 % |
| Trust if all tests pass | 31 of 31 | 0 of 165 | 100 % |

| KPI | Target | Result |
|---|---|---|
| 1 · planted defects wrongly marked Trust | fewer than "trust if tests pass" | 0 / 1 / 2 vs 31: met |
| 2 · artifacts marked Trust under Lean | ≥ 30 % | 83 %: met |
| 3 · trade-off per profile | measured and shown | measured, shown in the UI: met |
| 4 · business-rule gaps and broken earlier requirements detected (Strict) | ≥ 80 % | 100 % (6 of 6): met |
| 5 · review test | more defects found in similar time | tooling ready; study not yet run |

Every planted defect type was detected by Balanced at least 2 of 3 times. All 25 defective merge requests got a
Judge recommendation under Strict; under Balanced, 24 did. "Trust if tests pass" trusted every single one of them,
including the merge request whose agent falsely reported all tests as passing.

## 4. What we learned

- **Re-running is cheap, and it is the foundation.** Re-running the agent's tests and the tests of earlier
  requirements caught every regression and the false test report. Agent-reported results should never count as
  evidence.
- **Most AI shortcuts leave a deterministic trace.** Skipped tests, `try/except: pass`, a special case for the exact
  string a test uses, or a deleted test can all be found without an LLM, and these findings come with a precise
  location.
- **Business fit is the hard part.** Comparing numbers, boundaries and expected outcomes between requirements and
  artifacts catches misreadings (10 % vs 15 %, *at least* vs *more than*, minutes vs seconds). It cannot catch
  bugs that leave no textual trace, such as truncating a money amount to whole euros. Semantic checks and humans
  remain necessary for those.
- **Trust must flow down the chain.** Treating the code as untrustworthy whenever its tests are untrustworthy caught
  code bugs that were hidden by missing tests.
- **The profile is a real dial.** Moving from Strict to Lean cut false alarms from 82 to 4 and cost 2 missed
  defects. That is a decision a team can make on numbers.

## 5. Limitations

- The test set is small, synthetic and built by the team. Several heuristics were refined on this set, so the
  results show that the approach works, not how well it generalises. A held-out set and SWE-bench Verified tasks
  are the next step.
- The LLM checks and the "one AI reviews the MR" baseline are implemented, but no evaluation run with an LLM has
  been done yet (`spectract evaluate --llm anthropic --baseline-ai`).
- The demo merge requests were written by hand to imitate spec-driven agent output. They were not generated by
  GitHub Spec Kit with a real agent. `spectract import-git` exists for importing real Spec Kit runs.
- The review study (KPI 5) needs participants and has not been run.
- The Docker Compose deployment (PostgreSQL + pgvector) is configured but was not started in this round; local
  runs used SQLite.

## 6. Next steps with Siemens

1. Agree on the KPI targets and the number of participants for the review study.
2. Generate merge requests with Spec Kit and a coding agent on public Python repositories, and run the held-out
   evaluation.
3. Enable the LLM checks and compare models: the cheapest model that meets the targets wins.
4. Decide whether Siemens examples can be shared, and whether to add per-module profiles.
