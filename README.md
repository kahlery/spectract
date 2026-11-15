# Spectract

**Knowing what to judge and what to trust in AI-generated software.**
Group 4, Heilbronn · Industry Project 05 (Siemens AG): *Judge or Trust? How Humans Stay the Decision Makers in Spec-Driven AI Development.*

Spectract is a review assistant for AI-generated merge requests. For each artifact in the spec-driven chain
(specification, plan, tasks, code, tests, test results, documentation) it gathers evidence on four questions:
business fit, technical soundness, anti-patterns and long-term health. It then recommends **JUDGE** or **TRUST**,
shows the evidence, and lists what it could not check.

> **Fixed rule in every profile:** AI-based and heuristic checks can only send an artifact to JUDGE.
> TRUST always requires evidence that Spectract reproduced itself (re-run tests, mutation score, coverage,
> static analysis, deterministic tracing). The AI never approves its own output, and a human makes the merge decision.

## One command

```bash
./start.sh            # installs everything, builds the test set, starts API (:8000) + UI (:5173); Ctrl+C stops all
./start.sh docker     # same with Docker Compose: PostgreSQL/pgvector + API (:8000) + UI (:8080)
```

Requirements: Python 3.11+ (or `uv`) and Node.js. LLM settings live in `.env` (copy `.env.example`): with an
`OPENROUTER_API_KEY` the LLM checks run on OpenRouter's free models; without any key only the deterministic
checks run.

## Quick start, step by step (local, no Docker)

```bash
# backend
cd backend
python -m venv .venv && .venv/bin/pip install -e .
.venv/bin/python ../dataset/build_dataset.py          # builds the 28 planted-defect merge requests
.venv/bin/spectract evaluate                          # runs all profiles + baseline, writes eval/results/latest.{json,md}
.venv/bin/spectract serve --port 8000                 # API on http://localhost:8000 (docs: /docs)

# frontend (second terminal)
cd frontend && npm install && npm run dev             # UI on http://localhost:5173
```

In the UI, click **Import demo test set**. Each merge request is analysed in the background (about 8 s each),
after which you can switch between the Strict, Balanced and Lean profiles.

Analyse a single bundle from the command line:

```bash
spectract analyze dataset/generated/T1-loyalty-discount__regression --profile lean
spectract analyze <bundle> --json --fail-on-judge     # CI use: exit code 2 if anything must be judged
```

## Docker and deployment

One image contains everything: the React UI is built and served by the FastAPI app on a single port.

```bash
docker build -t spectract .
docker run -p 8000:8000 -v spectract-data:/data \
  -e SPECTRACT_ACCESS_TOKEN=<long random string> -e SPECTRACT_SECRET_KEY=<another one> spectract
# or, with PostgreSQL + pgvector:
cp .env.example .env && docker compose up --build      # http://localhost:8000
```

### On your own server (VPS)

Requirements on the server: Linux, Docker with the compose plugin, ports 80 and 443 open. For HTTPS, point a
domain's DNS A record at the server first.

```bash
./deploy/push.sh user@server spectract.example.com   # from your machine: copies the project, starts it
```

`deploy/setup.sh` (run by `push.sh` on the server) generates `deploy/.env` on the first run with the access token,
the encryption key and the database password, then starts Caddy (automatic HTTPS), Spectract and PostgreSQL. It
prints the URL and the access token. Run the same command again to deploy an update; the secrets are kept.
Without a domain (`./deploy/push.sh user@server`) it serves plain HTTP on the server's IP, which is only for a first
test. Do not enter real keys over plain HTTP.

On a public server, always set an invite code (`SPECTRACT_SIGNUP_CODE` or `SPECTRACT_ACCESS_TOKEN`) so strangers
cannot create accounts, and `SPECTRACT_SECRET_KEY`, and keep `/data` on a persistent volume.

**Security.** By default the web app never runs pull-request code. If you enable `SPECTRACT_EXECUTE_CODE`, that
code runs as an unprivileged user with an empty environment (no API keys, no GitHub token, no database URL); run such
a server on an isolated host and keep sign-up behind an invite code.

## Accounts, workspaces and the LLM

Everyone signs in with their own account: email and password (scrypt hashes, HttpOnly session cookie, rate-limited
logins) or Google. Each account has its own workspace: its GitHub repositories and their pull requests, its LLM key,
its GitHub token and its reviews are visible only to that account. The demo test set is shared. Sign-up is open
unless `SPECTRACT_SIGNUP_CODE` is set. The administrator is the account with `SPECTRACT_ADMIN_EMAIL`; it adopts data
from before accounts existed and is the only one who can import bundles from the server's disk or export the review study.

Spectract is an LLM product: every analysis in the web app uses the user's own OpenRouter or Claude key, and nothing
is analysed until one is saved.

**Sign in with Google** is available when `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are set (an OAuth client of
type "Web application" whose authorised redirect URI is `https://<your host>/api/auth/google/callback`). A verified
Google address that matches an existing account is linked to it.

**No code execution on the server.** The web app never runs pull-request code (`SPECTRACT_EXECUTE_CODE=false`, the
default): evidence comes from static analysis (ruff, mypy, AST checks, tracing) and the LLM checks, and test results
always go to Judge because they cannot be confirmed. The CLI evaluation (`spectract evaluate`) runs the tests,
mutation testing and the regression gate on the trusted planted-defect set, which is where the KPI numbers come from.
Set `SPECTRACT_EXECUTE_CODE=true` only on an isolated server with trusted users; sign-up then needs an invite code.

## Bring your own key, GitHub

Everything is configured in the UI under **Settings**:

- **Provider and key**: OpenRouter (including free models) or a Claude Platform API key, plus the models to use.
  Keys are encrypted at rest, never sent back to the browser, never logged and never passed to the code under test.
  *Test key* makes one tiny call to confirm the key and model work.
- **GitHub**: an optional access token (needed for private repositories, raises the rate limit), and the
  repositories to watch. Every few minutes Spectract pulls new or updated open pull requests, builds a bundle and
  analyses it; *Check now* does it immediately.

An optional `.spectract.yml` on the repository's **base branch** describes the layout. It is read from the base
branch on purpose, so a pull request cannot change how it is checked:

```yaml
src_dir: src                    # Python sources
tests_dir: tests                # the agent's tests
specs_dir: specs                # Spec Kit feature folders: specs/<feature>/{spec,plan,tasks}.md
requirements: requirements.md   # file inside the feature folder, or "pr_body" (BR-n lines in the PR text)
regression: tests/regression    # tests of earlier requirements, taken from the base branch
```

Without UI settings, the LLM falls back to the environment (`.env`). Without an API key,
Spectract runs the deterministic checks only, and the Strict profile then sends every semantic artifact to Judge.

## LLM configuration

| Variable | Default | Meaning |
|---|---|---|
| `SPECTRACT_SIGNUP_CODE` | — | invite code to create an account (unset: open sign-up) |
| `SPECTRACT_ADMIN_EMAIL` | first account | email of the administrator account |
| `SPECTRACT_EXECUTE_CODE` | `false` | run pull-request code (tests, mutation, regression) in the web app |
| `SPECTRACT_SECRET_KEY` | generated | encrypts the keys entered in Settings |
| `SPECTRACT_LLM_PROVIDER` | `auto` | `auto` (OpenRouter if its key is set, else Claude if credentials exist), `openrouter`, `anthropic`, `ollama`, `none` |
| `OPENROUTER_API_KEY` | — | key for OpenRouter |
| `OPENROUTER_CHECK_MODEL` | `baidu/ernie-5.5-flash-preview:free` | free model for the four LLM checks |
| `OPENROUTER_LINK_MODEL` | `baidu/ernie-5.5-flash-preview:free` | free model that confirms requirement links |
| `SPECTRACT_CHECK_MODEL` | `claude-opus-5-5` | reasoning model for spec / business-fit / anti-pattern / doc checks |
| `SPECTRACT_LINK_MODEL` | `claude-haiku-5-5` | small model that confirms requirement links (high volume) |
| `OLLAMA_URL`, `OLLAMA_MODEL` | `localhost:11434`, `qwen2.5-coder:14b` | open-weight local alternative |
| `SPECTRACT_EMBEDDINGS` | `hashing` | `hashing` (local, no dependency) or `sentence-transformers` |
| `DATABASE_URL` | SQLite file | `postgresql+psycopg://…` enables pgvector |

Guardrails: structured outputs only; every AI finding must quote the artifact verbatim, and findings whose quote
cannot be found are discarded; every prompt, model and output is logged to `.spectract-cache/llm-calls.jsonl`.
Claude models do not accept a temperature setting, so reproducibility comes from structured outputs and logging;
Ollama runs at temperature 0. Use a different model family for checking than the one that generated the code.

## Architecture

```
bundle ─► ingest ─► link ─► spec ─► tests ─► mutation ─► static ─► business fit ─► anti-patterns ─► docs ─► LLM checks
          (LangGraph StateGraph, backend/spectract/pipeline.py)                                                │
                                                                                                CheckReport (cached)
                                                                                                           │
                                               strictness profile (profiles.yaml) ─► decision.py ─► JUDGE / TRUST per artifact
```

| Module | What it does |
|---|---|
| `bundle.py` | loads a merge-request bundle, parses BR/FR/AC requirements, computes the diff against `base/` |
| `linking.py` | requirement tracing: explicit ids (including ranges such as `FR-1 .. FR-4`), embeddings, optional LLM confirmation |
| `checks/tests_run.py` | re-runs the tests with coverage, compares them with the agent's report, and runs the **verification gate** (tests of earlier requirements) |
| `checks/mutation.py` | mutation testing of the changed lines only: do the tests notice deliberately broken code? |
| `checks/static.py` | ruff, mypy, cyclomatic complexity, duplication |
| `checks/spec.py` | ambiguity, `[NEEDS CLARIFICATION]`, missing or misread requirements, contradictions, plan/task traceability |
| `checks/business.py` | every AC tested and implemented, test expectations vs AC, business constants, boundaries (`at least` → `>=`), time units, unrequested code |
| `checks/antipatterns.py` | skipped, assertion-free, weak or mirroring tests, deleted tests, swallowed errors, hard-coded test values, out-of-scope changes |
| `checks/docs.py` | documented functions and signatures exist; documented values and boundaries match the requirements and code |
| `checks/llm_checks.py` | four LLM checks plus the "one AI reviews the MR" baseline |
| `decision.py` + `profiles.yaml` | the transparent rule set and the Strict / Balanced / Lean profiles |
| `evaluation.py` | planted-defect evaluation and KPIs |
| `api.py`, `db.py` | FastAPI service, PostgreSQL/pgvector or SQLite, recording of review decisions and times |
| `importers.py` | builds a bundle from a real git repo with GitHub Spec Kit artifacts (`spectract import-git`) |

### Bundle format

```
mr.yaml            id, title, agent_report (what the agent claims about its tests), optional scope
requirements.md    human-written business requirements (BR-n)
spec.md plan.md tasks.md mr.md   generated by the spec-driven tool
repo/              repository after the change          base/   repository before the change
regression/        tests of earlier requirements, owned by Spectract and never shown to the agent
```

## Evaluation results (deterministic checks only, no LLM)

28 merge requests across 3 feature tasks of a demo service (`dataset/`): 3 correct versions and 25 with exactly one
planted defect (misread business rule, ambiguous/contradictory spec, weak tests, AI anti-patterns, broken earlier
requirement, code bug, documentation error, scope creep, false test report). 196 artifacts in total; the answer is
known by construction.

| Method | Missed defects (defective → Trust) | False alarms (clean → Judge) | Artifacts trusted |
|---|---|---|---|
| Strict | 0 / 31 | 82 / 165 | 42 % |
| Balanced | 1 / 31 | 8 / 165 | 81 % |
| Lean | 2 / 31 | 4 / 165 | 83 % |
| Baseline: trust if tests pass | 31 / 31 | 0 / 165 | 100 % |

KPI 1 (fewer wrongly trusted defects than the baseline): met in all profiles. KPI 2 (Lean trusts ≥ 30 %): 83 %.
KPI 3 (trade-off measured per profile): see above and the UI's *Profiles & evaluation* page. KPI 4 (Strict detects
≥ 80 % of business-rule gaps and broken earlier requirements): 100 %. KPI 5 (review study): the UI has a study mode
(with or without Spectract) that records decisions and time, exported via `/api/reviews/export`. The study itself
needs participants and has not been run. Full tables: `eval/results/latest.md`.

**Read these numbers with care.** The test set and the heuristics were built by the same team, and several
heuristics were refined while looking at this set. The numbers show that the mechanism works; they are not an
estimate of performance on unseen code. Next steps are a held-out set (new tasks written by someone else),
SWE-bench Verified tasks, and runs with the LLM checks enabled (`spectract evaluate --llm anthropic --baseline-ai`).

## Repository layout

```
backend/     Python package `spectract` (FastAPI, LangGraph pipeline, checks, decision engine, evaluation), tests
frontend/    React + TypeScript + Vite review UI
dataset/     demo service, regression registry, 3 tasks with planted-defect variants, generator, generated bundles
eval/        evaluation results
docs/        Judge-or-Trust guideline, short report for Siemens
```

## Tests

```bash
cd backend && .venv/bin/pytest -q      # unit tests + end-to-end pipeline tests on planted-defect bundles
```

Licence: MIT.
