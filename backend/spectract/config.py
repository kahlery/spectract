"""Runtime configuration, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines; real environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(Path(os.environ.get("SPECTRACT_ENV_FILE", ROOT / ".env")))


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: _env("DATABASE_URL", f"sqlite:///{ROOT / 'backend' / 'spectract.db'}"))
    dataset_dir: Path = field(default_factory=lambda: Path(_env("SPECTRACT_DATASET_DIR", str(ROOT / "dataset" / "generated"))))
    cache_dir: Path = field(default_factory=lambda: Path(_env("SPECTRACT_CACHE_DIR", str(ROOT / ".spectract-cache"))))
    eval_dir: Path = field(default_factory=lambda: Path(_env("SPECTRACT_EVAL_DIR", str(ROOT / "eval" / "results"))))
    # LLM: "auto" uses Anthropic when credentials exist, otherwise runs without LLM checks.
    llm_provider: str = field(default_factory=lambda: _env("SPECTRACT_LLM_PROVIDER", "auto"))
    check_model: str = field(default_factory=lambda: _env("SPECTRACT_CHECK_MODEL", "claude-opus-5-5"))
    link_model: str = field(default_factory=lambda: _env("SPECTRACT_LINK_MODEL", "claude-haiku-5-5"))
    ollama_url: str = field(default_factory=lambda: _env("OLLAMA_URL", "http://localhost:11434"))
    ollama_model: str = field(default_factory=lambda: _env("OLLAMA_MODEL", "qwen2.5-coder:14b"))
    openrouter_api_key: str = field(default_factory=lambda: _env("OPENROUTER_API_KEY", ""))
    openrouter_check_model: str = field(default_factory=lambda: _env("OPENROUTER_CHECK_MODEL",
                                                                     "baidu/ernie-5.5-flash-preview:free"))
    openrouter_link_model: str = field(default_factory=lambda: _env("OPENROUTER_LINK_MODEL",
                                                                    "baidu/ernie-5.5-flash-preview:free"))
    openai_api_key: str = field(default_factory=lambda: _env("OPENAI_API_KEY", ""))
    openai_check_model: str = field(default_factory=lambda: _env("OPENAI_CHECK_MODEL", "gpt-6-luna"))
    openai_link_model: str = field(default_factory=lambda: _env("OPENAI_LINK_MODEL", "gpt-6-luna"))
    openai_reasoning_effort: str = field(default_factory=lambda: _env("OPENAI_REASONING_EFFORT", "medium"))
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY", ""))
    gemini_check_model: str = field(default_factory=lambda: _env("GEMINI_CHECK_MODEL", "gemini-3.8-flash"))
    gemini_link_model: str = field(default_factory=lambda: _env("GEMINI_LINK_MODEL", "gemini-3.1-flash-lite"))
    vllm_url: str = field(default_factory=lambda: _env("VLLM_URL", "http://localhost:8000/v1"))
    vllm_api_key: str = field(default_factory=lambda: _env("VLLM_API_KEY", ""))
    vllm_model: str = field(default_factory=lambda: _env("VLLM_MODEL", "Qwen/Qwen3-32B"))
    probe_enabled: bool = field(default_factory=lambda: _env("SPECTRACT_PROBE_ENABLED", "true").lower() in ("1", "true", "yes"))
    probe_max_steps: int = field(default_factory=lambda: int(_env("SPECTRACT_PROBE_MAX_STEPS", "6")))
    probe_max_runs: int = field(default_factory=lambda: int(_env("SPECTRACT_PROBE_MAX_RUNS", "3")))
    probe_max_tokens: int = field(default_factory=lambda: int(_env("SPECTRACT_PROBE_MAX_TOKENS", "40000")))
    probe_max_targets: int = field(default_factory=lambda: int(_env("SPECTRACT_PROBE_MAX_TARGETS", "5")))
    probe_max_wall_seconds: int = field(default_factory=lambda: int(_env("SPECTRACT_PROBE_MAX_WALL_SECONDS", "90")))
    probe_timeout: int = field(default_factory=lambda: int(_env("SPECTRACT_PROBE_TIMEOUT", "15")))
    sandbox_mode: str = field(default_factory=lambda: _env("SPECTRACT_SANDBOX_MODE", "subprocess"))
    # Custom OpenAI-compatible server for the CLI / evaluation (provider "custom"); the web app uses Settings.
    custom_llm_url: str = field(default_factory=lambda: _env("SPECTRACT_CUSTOM_LLM_URL", ""))
    custom_llm_key: str = field(default_factory=lambda: _env("SPECTRACT_CUSTOM_LLM_KEY", ""))
    custom_llm_model: str = field(default_factory=lambda: _env("SPECTRACT_CUSTOM_LLM_MODEL", ""))
    custom_llm_link_model: str = field(default_factory=lambda: _env("SPECTRACT_CUSTOM_LLM_LINK_MODEL", ""))
    custom_llm_json_mode: str = field(default_factory=lambda: _env("SPECTRACT_CUSTOM_LLM_JSON_MODE", "json_object"))
    embeddings: str = field(default_factory=lambda: _env("SPECTRACT_EMBEDDINGS", "hashing"))
    mutation_max: int = field(default_factory=lambda: int(_env("SPECTRACT_MUTATION_MAX", "60")))
    workers: int = field(default_factory=lambda: int(_env("SPECTRACT_WORKERS", "4")))
    test_timeout: int = field(default_factory=lambda: int(_env("SPECTRACT_TEST_TIMEOUT", "120")))
    data_dir: Path = field(default_factory=lambda: Path(_env("SPECTRACT_DATA_DIR", str(ROOT / ".spectract-data"))))
    # If set, every API call (except /api/health) needs "Authorization: Bearer <token>". Required for a public deploy.
    access_token: str = field(default_factory=lambda: _env("SPECTRACT_ACCESS_TOKEN", ""))
    static_dir: Path = field(default_factory=lambda: Path(_env("SPECTRACT_STATIC_DIR", str(ROOT / "frontend" / "dist"))))
    # Google sign-in (optional): an OAuth client of type "Web application" from Google Cloud Console.
    google_client_id: str = field(default_factory=lambda: _env("GOOGLE_CLIENT_ID", ""))
    google_client_secret: str = field(default_factory=lambda: _env("GOOGLE_CLIENT_SECRET", ""))
    # Public address of this deployment, used to build the OAuth redirect URL (derived from the request if empty).
    public_url: str = field(default_factory=lambda: _env("SPECTRACT_PUBLIC_URL", ""))
    # The web app never runs pull-request code unless this is switched on (tests, coverage, mutation, regression).
    # The CLI evaluation always runs it, on the trusted planted-defect test set.
    execute_code: bool = field(default_factory=lambda: _env("SPECTRACT_EXECUTE_CODE", "false").lower() in ("1", "true", "yes"))
    # The account with this email is the administrator and adopts data from before accounts existed.
    admin_email: str = field(default_factory=lambda: _env("SPECTRACT_ADMIN_EMAIL", "").strip().lower())
    github_poll_seconds: int = field(default_factory=lambda: int(_env("SPECTRACT_GITHUB_POLL_SECONDS", "300")))
    # Quick-test account: username "demo", password "demo". It sees only the shared demo workspace and analyses
    # with the owner's LLM (demo project LLM, else the administrator's, else the server's .env provider).
    demo_login: bool = field(default_factory=lambda: _env("SPECTRACT_DEMO_LOGIN", "true").lower() in ("1", "true", "yes", "on"))
    # Analyses the demo account may start per day (UTC), shared by everyone using it; protects the owner's key.
    demo_daily_analyses: int = field(default_factory=lambda: int(_env("SPECTRACT_DEMO_DAILY_ANALYSES", "30")))
    llm_log: Path = field(default_factory=lambda: Path(_env("SPECTRACT_LLM_LOG", str(ROOT / ".spectract-cache" / "llm-calls.jsonl"))))


settings = Settings()
