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

Only Git and Docker Desktop needed (no Python or Node.js), on macOS, Windows and Linux:

- Git: https://git-scm.com/downloads (on Windows this also installs **Git Bash**, where you run the command)
- Docker Desktop: https://www.docker.com/products/docker-desktop/

```bash
curl -fsSL https://raw.githubusercontent.com/kahlery/spectract/main/run.sh | bash   # from any folder (Windows: Git Bash)
```

Or from inside the repo:

```bash
bash run.sh          # clones the repo if run.sh is on its own, builds, starts, opens http://localhost:8000
bash run.sh stop     # stop (data kept) · bash run.sh logs · bash run.sh reset (delete data)
```

Without Docker, with Python 3.11+ and Node.js installed (macOS/Linux):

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

Spectract is an LLM product: every analysis in the web app uses a model the user (or the project) configured, from
a hosted provider or a self-hosted server, and nothing is analysed until one is saved.

**Demo login.** Username `demo`, password `demo` (or **Try the demo** on the sign-in page) opens a shared
quick-test account. It sees only the demo workspace (the planted-defect test set, imported automatically on the first
demo sign-in if it is missing) and its analyses use the owner's LLM: the demo workspace's project LLM, else the
administrator's own LLM from Settings, else the provider configured in the server's `.env`. It never sees a key
(not even the masked hint) and cannot change LLM or GitHub settings, connect repositories, pause the queue or reset
the workspace (all 403); it can browse, switch strictness levels, re-run analyses and record reviews. Because
everyone using it spends the owner's key, it may start at most `SPECTRACT_DEMO_DAILY_ANALYSES` analyses per day (UTC,
shared by all demo users). On by default; set `SPECTRACT_DEMO_LOGIN=false` to switch it off (existing demo sessions
stop working too). On a public server, either switch it off or keep the daily cap small.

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

- **Provider and key**: OpenRouter (including free models), Claude, OpenAI, Gemini, Mistral, Groq, DeepSeek, xAI,
  Together AI, or a **custom OpenAI-compatible endpoint** (see *Bring your own model*), plus the models to use.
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

## Bring your own model

Besides the hosted providers, Spectract can use any server that speaks the OpenAI chat completions API. In
**Settings → Your LLM** pick *Custom endpoint (OpenAI-compatible)* and enter:

- **Base URL**: the API root (`…/v1`) or the full `…/chat/completions` URL; a query string such as
  `?api-version=…` is kept. A bare `http://host:port` means `http://host:port/v1`.
- **API key** (optional): sent as `Authorization: Bearer …`. Stored encrypted, shown only as a hint.
- **Extra headers** (optional, e.g. `api-key: …` for Azure-style gateways, `X-Org-Id: …`): stored encrypted like keys.
  Changing the base URL to another host drops the stored key and headers, so a secret never follows a configuration
  to a different server.
- **Models** for the checks and for confirming requirement links (the link model defaults to the check model).
- **JSON mode**: *JSON schema* (`response_format: json_schema`), *JSON object* (`json_object`) or *Prompt only*.
  The schema is always in the prompt as well, and the client steps down automatically if the server rejects a mode.

| Server | Example base URL | JSON mode |
|---|---|---|
| vLLM (`vllm serve …`) | `http://gpu-host:8000/v1` | JSON schema |
| Hugging Face TGI (Messages API) | `http://tgi-host:8080/v1` | JSON object (falls back to prompt only) |
| Ollama | `http://ollama-host:11434/v1` | JSON object |
| LM Studio | `http://localhost:1234/v1` | JSON schema |
| Azure OpenAI / gateways | `https://<resource>.openai.azure.com/openai/deployments/<deployment>/chat/completions?api-version=2024-10-21` + header `api-key` | JSON schema |
| LiteLLM or another OpenAI-compatible proxy | `https://llm-gateway.example.com/v1` | depends on the backend model |

**Minimum requirements.** The model must return JSON that follows a schema (natively or reliably from the prompt),
handle at least 32K tokens of context (a merge request with its requirements, spec, diff and tests is sent in one
prompt) and quote text verbatim. Instruction-tuned models of roughly 30B parameters and up are the realistic floor;
for example Qwen2.5-72B-Instruct, Llama-3.3-70B-Instruct or Qwen2.5-Coder-32B-Instruct. Smaller models usually run
but miss more and invent quotes. Measure instead of guessing: **Qualify this model**.

**Robust JSON.** Every answer is checked against the JSON schema. If it is not valid JSON or breaks the schema,
Spectract asks once more with a repair prompt that quotes the validation error; if that fails too, the check is
recorded as *not run*, exactly as when no LLM is configured.

**Per-project model.** Under **Settings → Project LLM** a project member (whoever connected the repository; for the
shared demo workspace, the administrator) can set a model for the whole project. It takes precedence over each
user's own model for that project's merge requests; without it, the user's own model is used. Settings shows which
one is in effect, and each analysis records the configuration it used (`llm_source` in `/api/mrs/{id}`).

### Model qualification

*Qualify this model* (Settings) or `spectract qualify` runs the configured model on 8 fixed planted-defect merge
requests (2 correct; business rule, scope creep, 2 anti-patterns, 2 documentation errors: 7 defective artifacts),
without executing any code, and reports JSON/schema compliance (first try and after repair), the share of valid
quotes, planted defects caught by AI findings, false alarms on the clean artifacts of the correct merge requests,
latency per call and tokens (when the server reports usage). The latest result is stored per configuration and shown
next to the model; changing the endpoint, models or JSON mode marks it stale.

```bash
SPECTRACT_CUSTOM_LLM_KEY=… backend/.venv/bin/python -m spectract.cli qualify \
    --base-url http://gpu-host:8000/v1 --model Qwen/Qwen2.5-72B-Instruct --json-mode json_schema
backend/.venv/bin/python -m spectract.cli qualify --llm openrouter      # any configured provider
```

Recommendation: levels 0-60 never require AI checks, so every model is acceptable there (level 0 ignores AI findings;
20-60 are marked *noisy* above 50 % false alarms). Levels 80 and 100 require the AI checks to have run and act on
low-severity AI findings, so they are recommended only if every threshold is met:

| Metric | Level 80 | Level 100 |
|---|---|---|
| JSON/schema compliance after repair | ≥ 90 % | ≥ 95 % |
| JSON/schema compliance on the first try | — | ≥ 80 % |
| Valid quotes (kept / all AI findings) | ≥ 70 % | ≥ 85 % |
| Planted defects caught by AI findings | ≥ 50 % | ≥ 70 % |
| False alarms on clean artifacts | ≤ 30 % | ≤ 20 % |

The result is a small sample (7 defective and 14 clean artifacts), meant to reject unsuitable models quickly, not to
rank good ones; the full evaluation (`spectract evaluate --llm custom`) is the thorough measure.

### Safety guarantee

The model can only ever raise concerns. AI findings can only send an artifact to Judge, and Trust always needs
reproducible evidence that Spectract produced itself; a failed, malformed or unreachable model makes its checks
*not run*, which at levels 80/100 also means Judge. So a weak model can add unnecessary Judge or miss problems that
only the AI checks would find; **it can never cause a Trust**.

### On-prem and air-gapped installs

Everything runs without internet access: the Docker image contains the UI, the API, the deterministic checks and the
planted-defect set; the model runs on your own server.

```bash
# 1. a model server on the host or the local network, e.g. Ollama or vLLM
ollama serve & ollama pull qwen2.5:72b               # or: vllm serve Qwen/Qwen2.5-72B-Instruct --port 8000
# 2. Spectract with PostgreSQL; docker-compose.yml sets SPECTRACT_ALLOW_PRIVATE_LLM_URLS=true
docker compose up --build                            # http://localhost:8000
# 3. Settings → Custom endpoint → http://host.docker.internal:11434/v1 (Ollama on the host) → Qualify this model
```

To run the model in the same compose project, add a service (for example `ollama: {image: ollama/ollama, volumes:
[ollama:/root/.ollama]}`) and use `http://ollama:11434/v1` as base URL.

**Network protection (SSRF).** A base URL is user input, so on a hosted deployment Spectract refuses endpoints that
resolve to loopback, private (10/8, 172.16/12, 192.168/16, fc00::/7), link-local (169.254/16, fe80::/10), carrier-grade
NAT, multicast, reserved, unspecified or any other non-public address, including IPv4 addresses embedded in IPv6
(`::ffff:…`, NAT64, 6to4). A host name is rejected if any of its addresses is. The check runs when the URL is saved
and again on every request, and the connection goes to exactly the address that was checked (host name kept for TLS
and the Host header), so DNS rebinding cannot redirect it. Redirects are never followed; only http and https are
accepted; proxy variables are ignored for these requests. `SPECTRACT_ALLOW_PRIVATE_LLM_URLS=true` allows private,
loopback and link-local addresses for on-prem installs (`docker-compose.yml` and `start.sh` set it); cloud metadata
addresses (169.254.169.254, fd00:ec2::254 and others), multicast and unspecified addresses stay blocked even then.
`deploy/docker-compose.prod.yml` pins it to `false`.

## LLM configuration

| Variable | Default | Meaning |
|---|---|---|
| `SPECTRACT_SIGNUP_CODE` | — | invite code to create an account (unset: open sign-up) |
| `SPECTRACT_ADMIN_EMAIL` | first account | email of the administrator account |
| `SPECTRACT_DEMO_LOGIN` | `true` | allow the shared demo account (`demo` / `demo`), which analyses with the owner's LLM |
| `SPECTRACT_DEMO_DAILY_ANALYSES` | `30` | analyses the demo account may start per day (UTC), shared by all demo users; `0` = none |
| `SPECTRACT_EXECUTE_CODE` | `false` | run pull-request code (tests, mutation, regression) in the web app |
| `SPECTRACT_SECRET_KEY` | generated | encrypts the keys entered in Settings |
| `SPECTRACT_LLM_PROVIDER` | `auto` | `auto` (OpenRouter if its key is set, else Claude if credentials exist), `openrouter`, `anthropic`, `ollama`, `custom`, `none` |
| `OPENROUTER_API_KEY` | — | key for OpenRouter |
| `OPENROUTER_CHECK_MODEL` | `baidu/ernie-5.5-flash-preview:free` | free model for the four LLM checks |
| `OPENROUTER_LINK_MODEL` | `baidu/ernie-5.5-flash-preview:free` | free model that confirms requirement links |
| `SPECTRACT_CHECK_MODEL` | `claude-opus-5-5` | reasoning model for spec / business-fit / anti-pattern / doc checks |
| `SPECTRACT_LINK_MODEL` | `claude-haiku-5-5` | small model that confirms requirement links (high volume) |
| `SPECTRACT_ALLOW_PRIVATE_LLM_URLS` | `false` | let custom endpoints entered in Settings use private / loopback addresses (on-prem) |
| `SPECTRACT_CUSTOM_LLM_URL`, `_MODEL`, `_LINK_MODEL`, `_KEY`, `_JSON_MODE` | — | custom OpenAI-compatible server for the CLI (`--llm custom`) |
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
