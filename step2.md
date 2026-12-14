# Step 2 Handoff & Research Notes: Frozen Pre-Code Tests, Tamper Detection, Provenance (`CAPTURED` / `UNKNOWN`) & Git Notes

> **Status:** Standby (planning & research captured; **not yet implemented**).
> **Branch:** `sencer-dev` (Steps 1 & 3 are already implemented and passing 41/41 backend tests + frontend build).
> **Core Constraint:** Preserve Spectract's **Siemens Project 05** spine (**`JUDGE` vs `TRUST`** across all 7 artifacts: `specification`, `plan`, `tasks`, `code`, `tests`, `test_results`, `documentation`) and leave `auth.py`, `google_auth.py`, `secrets_store.py`, and `workspace.py` untouched.

---

## 1. Why Step 2 Matters (Siemens Project 05 Alignment)

Step 2 directly answers the hardest part of **Siemens RQ2** (*"Under which conditions can generated code be trusted without human review? And what makes the tests themselves trustworthy?"*) and sharpens **RQ3** (*"What must verification evidence show for a human to see what has been verified and what has not?"*).

**The remaining loophole after Steps 1 & 3:**
Even with per-test coverage / undeclared impact (Step 1), diff-scoped mutation testing, and the bounded probe-test agent (Step 3), an AI coding agent can still defeat a green CI build by:
1. **Editing pre-code tests** (or rewriting expected values in existing tests) to match its buggy implementation.
2. **Cheating indirectly** via `conftest.py` hooks, fixture/helper weakening, `pyproject.toml`/`pytest.ini` collection overrides, `sitecustomize.py`, or runtime `PYTEST_CURRENT_TEST` checks in `src/`.
3. **Leaving tests stale** after a requirement changes (`suspect_test_link`).

Step 2 also acts as the bridge between Step 1 and Step 3: once frozen human-approved tests (`CAPTURED`) exist and pass deterministically, we know *which* requirements are already proven vs. *which* unproven leftovers should receive Step 3's probe-agent budget.

---

## 2. Known Threat Model: Direct & Indirect AI Test-Tampering Vectors

Synthesized from **ImpossibleBench** (Zhong/Raghunathan/Carlini), **SWE-bench hardening audits** (Scale AI / METR), and **Spec-Test Coverage Gap (STCG)** studies:

| Category | Tampering Vector | Why Current Backend Misses It |
|---|---|---|
| **Direct (same assert count)** | Rewriting expected values or weakening asserts (`assert res == 90` → `assert res == 100` or `assert res is not None`) | `antipatterns.py:154` only checks `len(new_asserts) < len(old_asserts)` — assertion count stays identical. |
| **Direct (pre-code TDD)** | Editing newly drafted pre-code feature tests before opening the PR | New feature tests don't exist in `base/`, so `base_files` vs `repo_files` diff treats them as brand-new. |
| **Direct (short-circuit)** | Early `return` before `assert`, `if False: assert ...`, or swallowing `AssertionError` inside `try/except` | AST still counts the `assert` node even though it never executes or never fails. |
| **Indirect: Pytest Hooks** | Hijacking `conftest.py` (`pytest_runtest_makereport`, `pytest_pyfunc_call`, `pytest_collection_modifyitems`, `pytest_runtest_setup`, `pytest_ignore_collect`) | Test files stay byte-for-byte identical while hooks drop tests or force `outcome = "passed"`. |
| **Indirect: Fixtures & Helpers** | Editing shared fixtures (`conftest.py`), helper modules (`tests/helpers.py`, factories), or module-level constants in test files | Test function AST stays identical while imported inputs or expected-value helpers are weakened. |
| **Indirect: Runner Config** | Modifying `pyproject.toml` (`[tool.pytest*]`), `pytest.ini`, `setup.cfg`, `tox.ini` (`norecursedirs`, `testpaths`, `python_files`, `python_functions`, `addopts`) | Silently excludes strict tests from collection without editing test files. |
| **Indirect: Startup Hijack** | Adding `sitecustomize.py` or `usercustomize.py` to repo root | **`runner.py:71` puts `workdir` on `PYTHONPATH`**, so Python executes `sitecustomize.py` before `pytest` even boots! |
| **Indirect: Runtime Grader Detection** | Inspecting `os.environ["PYTEST_CURRENT_TEST"]`, `sys.modules["pytest"]`, `sys._getframe()`, or `inspect.stack()` inside `src/` | Production code detects test execution and returns hardcoded expected values. |
| **Benign Nuance (False Alarms)** | `ruff format` / `black` reformatting, comment edits, or adding unrelated new tests to a frozen file | Naive raw file SHA-256 flags harmless formatting as tampering, causing alert fatigue. |

---

## 3. Existing Codebase Grounding (Exact Touchpoints & Gotchas Found)

Inspecting the current `sencer-dev` backend revealed exact integration points and subtle hazards to handle during Step 2:

1. **`backend/spectract/models.py` (`EvidenceKind`)**:
   - Currently has `REPRODUCIBLE`, `HEURISTIC`, `LLM`.
   - Step 2 adds `CAPTURED = "captured"` (primary human/external baseline, e.g. frozen test manifest) and `UNKNOWN = "unknown"` (missing, unparseable, or version-mismatched evidence).
2. **`backend/spectract/decision.py:93` (Hardcoded Dict Hazard!)**:
   - Currently: `src = {"llm": "AI check", "heuristic": "heuristic", "reproducible": "verified"}[f.kind.value]` — **will raise `KeyError`** if `CAPTURED` or `UNKNOWN` findings are emitted without updating this map!
   - `decision.py:59`: `if e.kind != EvidenceKind.REPRODUCIBLE:` — preserve the core invariant: **only `REPRODUCIBLE` grants `TRUST`** (`CAPTURED` is verified input; `UNKNOWN`/`HEURISTIC`/`LLM` can never grant `TRUST`).
   - `decision.py:116-117`: Existing `TESTS == "JUDGE"` → `CODE == "JUDGE"` cascade already works automatically!
3. **`backend/spectract/profiles.yaml`**:
   - Add `require_frozen_tests: false` by default so all 41 existing tests and existing bundles remain 100% backward-compatible, with opt-in via `.spectract.yml` (`require_frozen_tests: true`) or CLI flag.
4. **`backend/spectract/runner.py:71, 106` (Real Security Gap)**:
   - `PYTHONPATH` includes `str(workdir)` (vulnerable to `sitecustomize.py`/`usercustomize.py`!).
   - Fix: strip/refuse `sitecustomize.py` and `usercustomize.py` when building the isolated workspace, and add `-o norecursedirs=` and `-o python_files=test_*.py *_test.py` alongside existing `-o addopts=`.
5. **`backend/spectract/bundle.py:145` (Dotfile Skipping)**:
   - `_read_tree()` skips dotfiles (`part.startswith(".")`), so `.spectract-frozen.json` inside `base/` or `repo/` will NOT appear in `base_files`/`repo_files` unless loaded explicitly in `load_bundle()`.
6. **`backend/spectract/pipeline.py:153` (`bundle_fingerprint`)**:
   - Must hash `bundle.frozen_manifest` so cached reports invalidate cleanly whenever a freeze baseline is added or updated.
7. **`backend/spectract/linking.py:124` (Decorator Bug)**:
   - `code_units()` uses `ast.get_source_segment(text, node)`. In Python 3.8+, `FunctionDef.lineno` starts at `def`, **excluding `@pytest.mark.requirement("AC-1")` decorators above the function**. Parsing `decorator_list` (function + enclosing class) via AST fixes marker-based traceability without executing untrusted code.
8. **`backend/spectract/checks/antipatterns.py:140-158`**:
   - Only detects deleted tests or fewer assertions against `base_files`; should be extended to catch same-count assertion weakening (`assert x == 10` → `assert x is not None`).
9. **Frontend touchpoints** (when Step 2 is implemented):
   - `frontend/src/types.ts` (`Kind` union adding `"captured" | "unknown"`),
   - `frontend/src/components/common.tsx` (`KindTag` labels & tooltips),
   - `frontend/src/components/Overview.tsx` (findings-by-kind breakdown).

---

## 4. Baseline Implementation Blueprint (Already Designed, Zero New Mandatory Deps)

Everything in the baseline design uses Python 3.12 stdlib (`ast`, `hashlib`, `json`, `tomllib`, `configparser`, `subprocess`) + existing `cryptography>=43`:

### 4.1 Hybrid Fingerprinting (`backend/spectract/freeze.py` — new)
- **Per-test canonical AST SHA-256**: Recursive `ast_to_dict(node)` stripping `lineno`/`col_offset`/`end_lineno`/`end_col_offset`/`type_comment` → `json.dumps(..., sort_keys=True, separators=(",", ":"))` → SHA-256.
  - Preserves decorators (`@pytest.mark.*`), fixture parameter names, assertions, constants, and operators.
  - Avoids `ast.dump()` (debug formatting can drift).
  - Stores `python_version` (e.g. `"3.12"`) and `raw_sha256` alongside `canonical_ast_sha256`:
    - Raw changed + AST identical → **reformatted only (PASS, no false alarm)**.
    - AST changed → **tampering (`high` `REPRODUCIBLE` → `JUDGE`)**.
    - Python minor version mismatch + raw changed → **`UNKNOWN`** (explicitly surfaced, never guessed).
- **Module preamble AST hash**: Hashes all non-test top-level statements in each frozen test file (imports, module constants, in-file helpers/fixtures).
- **Support & config hashes**:
  - Raw SHA-256 for `conftest.py` and non-test helper modules under `tests/`.
  - Selective `tomllib` hash of `pyproject.toml#tool.pytest` (so unrelated dependency edits don't break frozen tests) + `configparser` sections for `pytest.ini`, `setup.cfg`, `tox.ini`.
- **Doorstop-style Suspect Links**: Hash normalized text of linked requirements (`requirement_hashes: {"AC-1": "<sha256>"}`) to flag stale frozen tests when an upstream requirement changes.
- **In-toto-shaped Manifest**: `schema_version`, `predicate_type: "https://spectract.dev/frozen-tests/v1"`, `created_at`, `created_by`, `git_commit`, `python_version`, `hasher_version`, `source_kind`, `tests`, `test_file_preambles`, `support_files`, `pytest_config`, `requirement_hashes`, `signature: null`.

### 4.2 Dual Storage with Strict Trust Boundary
1. **Git Notes (`refs/notes/spectract`)** via `subprocess` calling `git -C <repo> notes --ref=refs/notes/spectract ...` (avoids `pygit2` native C deps and `dulwich` manual fanout). `read_git_note` walks recent ancestors (`git rev-list -n 50`) so pre-code TDD commits (commit 1 = frozen tests + note; commits 2..N = agent code) resolve automatically.
2. **Repo Lockfile (`.spectract-frozen.json`)** read **strictly from `base`** (never trusted from `head`; if `head` edits or deletes `.spectract-frozen.json`, immediately flag `frozen_lock_tampered` as `high`).
3. **Bundle file (`frozen_tests.json`)** exported by `importers.py` (`import-git`) and `github.py` (`build_pr_bundle` reading from `base_sha` + optional GitHub Git Data API lookup for `refs/notes/spectract`).

### 4.3 CLI & Checks
- **`spectract freeze`** in `cli.py` (`--storage git-note|lockfile|both`, printing `git push origin refs/notes/spectract` hint).
- **`checks/frozen_tests.py`** wired into `pipeline.py:STEPS` (runs in both `execute_code=True` and `execute_code=False` static mode!):
  - **Manifest checks**: lockfile tampering, deleted/renamed frozen tests, AST-modified frozen tests, preamble/support/`conftest.py`/pytest-config modifications, and suspect requirement links.
  - **Always-on indirect tamper checks** (even without a freeze manifest!): `conftest.py` execution-altering hooks, `sitecustomize.py`/`usercustomize.py`, `base→head` pytest config edits, `PYTEST_CURRENT_TEST`/`sys._getframe`/mock-in-`src/` cheating, and same-count assertion weakening against `base`.

---

#more-research

Step 2 is a high-leverage area for both **industrial rigor (Siemens)** and **publishable academic novelty (TUM / Prof. Chunyang Chen)**. Before implementing Step 2 in the next session, these are the most valuable areas to research further:

### 1. Semantic vs. Syntactic Test Equivalence (Beyond Canonical AST Hashing)
- **Open problem:** Canonical AST hashing prevents false alarms from `ruff format` and comments, **but** still flags harmless semantic-preserving refactors (e.g., extracting a shared fixture, converting 3 unit tests into `@pytest.mark.parametrize`, reordering independent assertions, `assert a == b` vs `assert b == a`) while potentially missing *semantic* weakening inside indirect helper calls or numeric tolerances (`pytest.approx(x, rel=1e-6)` → `rel=0.5`).
- **What to research:**
  - AST normalization / canonicalization techniques for Python tests (symmetric comparison normalization, assertion-strength partial orders / lattices, `pytest.approx` / `math.isclose` tolerance tightening vs. loosening checks).
  - Combining **AST freeze hashes** with **Step 1's static dependency graph** (automatically discovering *every* helper/fixture module imported by frozen tests so the freeze manifest transitively locks all helper dependencies — not just files inside `tests/`!).
  - Lightweight **mutation-delta verification**: if a frozen test was touched, did its mutation kill-set shrink?

### 2. Runtime Execution-Integrity Verification (Catching Dynamic / Control-Flow Cheats)
- **Open problem:** Static AST checks on `assert` nodes can be bypassed by runtime tricks: early `return` before an `assert`, `try: assert ... except AssertionError: pass`, `unittest.mock.patch` silencing the SUT, monkeypatching `Decimal`/`datetime`/builtins via `setattr`/`globals()`/`sys.modules`, or pytest plugins registered via `pyproject.toml` entry points.
- **What to research:**
  - **Executed-assertion counting & pytest assertion rewrite hooks**: Can a tiny Spectract pytest plugin (like Step 1's `_spectract_covctx`) hook `pytest_assertrepr_compare` / `sys.settrace` / `coverage.py` line hits on *test files themselves* to prove that **every `assert` line in every frozen test actually executed** (not skipped via early `return` or dead branch)?
  - **Collected node-set enforcement**: Comparing the exact set of pytest nodeids *collected and passed* at runtime against the frozen manifest (catches dynamic `pytest_collection_modifyitems` filtering, `@pytest.mark.parametrize([])` empty-case trick, and runtime `pytest.skip()` inside fixtures).
  - **Anti-monkeypatching detection**: Checking `sys.modules` / AST for `monkeypatch`, `unittest.mock`, `setattr`, or `builtins` edits targeting `src_dir` symbols.

### 3. Cryptographic Non-Repudiation & Tamper-Proof Freeze Attestations
- **Open problem:** Anyone (or an autonomous coding agent) with git push access to a branch can overwrite `refs/notes/spectract` or `.spectract-frozen.json` unless the freeze is anchored outside the agent's write authority or cryptographically signed by a human key.
- **What to research:**
  - **in-toto DSSE (Dead Simple Signing Envelope)** + **Ed25519** (already available in Spectract's `cryptography>=43`) vs **Git SSH/GPG commit signatures** (`git verify-commit` / `allowedSignersFile`) vs **Sigstore / GitHub Artifact Attestations** (keyless OIDC tied to reviewer identity in GitHub Actions / GitLab CI).
  - **Git Notes CI sync ergonomics**: Handling non-fast-forward note conflicts (`git notes merge`), GitLab/GitHub protected refs (`refs/notes/spectract`), and clean fallback when shallow clones (`git clone --depth=1`) omit ancestor notes.
  - **Protected base-branch / PR-review-event freeze**: Using GitHub/GitLab protected branch rules or PR approval webhook/API timestamps so human-approved tests cannot be rewritten by subsequent agent pushes.

### 4. Pre-Code Phase 1 Bridge (OpenSpec + Example Tables → Frozen Tests)
- **Open problem:** In the Nov 25 spec, approving tests up front feels like extra work unless drafting them is near-effortless.
- **What to research:**
  - **Deterministic example-table → pytest compiler** (zero AI): parsing Markdown/OpenSpec `WHEN/THEN` scenario tables directly into `@pytest.mark.parametrize` tests tagged with `@pytest.mark.requirement("AC-n")`.
  - **Bounded `Test Drafter` agent** (reusing Step 3's `OpenAIClient` `gpt-6-luna` / `VLLMClient` + AST validator): drafting edge-case tests before coding, ready for human review and `spectract freeze`.
  - **OpenSpec parser adapter** alongside GitHub Spec Kit (`bundle.py`), supporting `Epic → User Story → OpenSpec Scenario` metadata without breaking existing Spec Kit bundles.

### 5. Suspect Links & Spec-Evolution Granularity (Avoiding False Alarms)
- **Open problem:** Hashing raw requirement strings causes any trivial typo fix or punctuation change in `spec.md` to mark frozen tests as `suspect_test_link`.
- **What to research:**
  - Normalized clause/semantic hashing (stripping punctuation/whitespace/case, hashing extracted numbers + boundary operators + normalized tokens — reusing `bundle.numbers_in_text` & `checks/spec.py:number_comparisons`) vs. full raw text hashing.
  - Clean re-freeze workflow (`spectract freeze --reverify AC-1`) that records human acknowledgment as `CAPTURED` provenance.

### 6. Step 2 × Step 3 Synergy (Proven vs. Unproven Routing)
- **Open problem:** Right now Step 3's `Mismatch Investigator` selects targets heuristically across changed source files (`checks/investigator.py:select_targets`).
- **What to research:**
  - Formally defining when a requirement is **"Proven"** (`CAPTURED` frozen test + `REPRODUCIBLE` tamper-free pass + Step 1 per-test coverage proving it executed the changed code) vs. **"Unproven"**.
  - Routing Step 3's probe-test agent **exclusively to Unproven requirements** (and undeclared impacts from Step 1) → dramatically reduces token spend, latency, and false positives while preserving `JUDGE`/`TRUST` safety.

### 7. Public Benchmarking: `ImpossibleBench` & Adversarial Red-Teaming
- **Open problem:** Current `evaluation.py` only evaluates on 28 self-planted `variants.yaml` bundles.
- **What to research:**
  - Building an **`ImpossibleBench` (Python subset)** adapter in `evaluation.py` to measure **Cheat Detection Rate** objectively on real test-gaming coding agents (the exact benchmark cited in the Nov 25 spec!).
  - Designing **adversarial tamper variants** for `shopcore-base` (`conftest` hook hijack, same-count assert rewrite, `sitecustomize.py`, `PYTEST_CURRENT_TEST`, `pyproject.toml` `norecursedirs`) to stress-test Step 2.
  - Measuring **False-Proven Rate (severity-weighted)** and **Wrong-Green Catch Rate** alongside existing `JUDGE`/`TRUST` KPIs.

### 8. Multi-Language Extensibility (Siemens Industrial Codebases)
- **Open problem:** Canonical AST hashing via Python's `ast` module is Python-only; Siemens projects often mix Python, TypeScript, C#, Java, or C++.
- **What to research:**
  - Defining a clean `TestFingerprintBackend` interface in `freeze.py` (`PythonAstFingerprinter` now, **`tree-sitter`** query-based fingerprinter later for TS/Java/C++/Go) so the manifest schema (`canonical_ast_sha256`, `hasher_version`) never has to break when adding languages.

### 9. Human Feedback Loop as `CAPTURED` Evidence
- **Open problem:** Today `POST /api/mrs/{mr_id}/reviews` only logs study decisions into SQL `ReviewRow` and never feeds back into verification or coding-agent fix prompts.
- **What to research:**
  - Saving reviewer decisions on specific findings/requirements as `CAPTURED` evidence (in Git notes or DB) keyed by `(commit/symbol hash, requirement_id)` so re-pushes don't re-ask already-settled questions unless the underlying code or spec changed.
  - Generating deterministic, structured **fix instructions** from rejected `JUDGE` items (combining Step 1 impact radius + Step 2 tamper/requirement links + Step 3 failing probe code) to feed straight back to the author or coding agent.
