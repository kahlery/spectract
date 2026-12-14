"""Settings entered in the UI: LLM provider, model and key (BYOK) per user and per project, GitHub token.

LLM configuration precedence for analysing a merge request: the configuration of its project (set by a project
member) if there is one, else the configuration of the user the analysis runs for. API keys and extra headers are
stored encrypted and never returned to the browser in full.

The demo account (auth.DEMO_LOGIN) has no configuration of its own: it borrows the owner's - the demo workspace's
project LLM, else the administrator's own LLM, else (in llm.base) the provider configured in the server's .env.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from .config import settings
from .db import LLMQualificationRow, MergeRequestRow, RepoRow, SettingRow, UserRow, session
from .secrets_store import decrypt, encrypt, mask

LLM_PROVIDERS = {
    # order = order in the Settings picker; models are editable defaults
    "openrouter": {"label": "OpenRouter", "check_model": "baidu/ernie-5.5-flash-preview:free",
                   "link_model": "baidu/ernie-5.5-flash-preview:free", "key_prefix": "sk-or-v1-…",
                   "help": "Create one at openrouter.ai/keys. Models ending in :free cost nothing but are rate limited "
                           "(about 50 requests per day without credits)."},
    "anthropic": {"label": "Claude Platform", "check_model": "claude-opus-5-5", "link_model": "claude-haiku-5-5",
                  "key_prefix": "sk-ant-…", "help": "Create one in the Claude Console (platform.claude.com) under API keys."},
    "openai": {"label": "OpenAI", "check_model": "gpt-5", "link_model": "gpt-5-mini", "key_prefix": "sk-…",
               "help": "Create one at platform.openai.com/api-keys."},
    "gemini": {"label": "Google Gemini", "check_model": "gemini-3.8-flash", "link_model": "gemini-3.1-flash-lite",
               "key_prefix": "AIza…", "help": "Create one in Google AI Studio (aistudio.google.com/apikey). Available IDs include gemini-4-neon, gemini-4-hydrogen, gemini-3.8-flash, gemini-3.5-flash-lite, gemini-3.1-flash-lite, gemini-2.5-flash-lite."},
    "mistral": {"label": "Mistral", "check_model": "mistral-large-latest", "link_model": "mistral-small-latest",
                "key_prefix": "your Mistral key", "help": "Create one at console.mistral.ai under API keys."},
    "groq": {"label": "Groq", "check_model": "llama-3.3-70b-versatile", "link_model": "llama-3.1-8b-instant",
             "key_prefix": "gsk_…", "help": "Create one at console.groq.com/keys; open models, fast, with a free tier."},
    "deepseek": {"label": "DeepSeek", "check_model": "deepseek-chat", "link_model": "deepseek-chat", "key_prefix": "sk-…",
                 "help": "Create one at platform.deepseek.com/api_keys."},
    "xai": {"label": "xAI Grok", "check_model": "grok-4", "link_model": "grok-3-mini", "key_prefix": "xai-…",
            "help": "Create one at console.x.ai."},
    "together": {"label": "Together AI", "check_model": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
                 "link_model": "meta-llama/Llama-3.3-70B-Instruct-Turbo", "key_prefix": "your Together key",
                 "help": "Create one at api.together.ai/settings/api-keys; many open models."},
    "custom": {"label": "Custom endpoint (OpenAI-compatible)", "check_model": "", "link_model": "",
               "key_prefix": "optional", "custom": True,
               "help": "Your own server speaking the OpenAI chat completions API: vLLM, TGI, Ollama (/v1), LM Studio or "
                       "a gateway. The key is optional; gateway headers can be added below."},
}

JSON_MODES = {"json_schema": "JSON schema", "json_object": "JSON object", "prompt": "Prompt only"}


def _get(key: str) -> SettingRow | None:
    with session() as db:
        return db.get(SettingRow, key)


def _put(key: str, value: dict[str, Any], secret: str | None | bool = False,
         headers: dict[str, str] | None | bool = False) -> None:
    """secret/headers: False keeps the stored value, None/"" (or {}) removes it, a value replaces it."""
    with session() as db:
        row = db.get(SettingRow, key)
        if row is None:
            row = SettingRow(key=key, value={})
            db.add(row)
        row.value = value
        if secret is not False:
            row.secret = encrypt(secret) if secret else None
        if headers is not False:
            row.secret_headers = encrypt(json.dumps(headers)) if headers else None
        db.commit()


# ------------------------------------------------------------------ LLM
def _k(key: str, user_id: int) -> str:
    return f"{key}:{user_id}"


def user_llm_key(user_id: int) -> str:
    return _k("llm", user_id)


def project_llm_key(project_key: str) -> str:
    return f"llm:project:{project_key}"


def _headers(row: SettingRow | None) -> dict[str, str]:
    if row is None or not getattr(row, "secret_headers", None):
        return {}
    raw = decrypt(row.secret_headers)
    try:
        value = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def config_fingerprint(cfg: dict[str, Any]) -> str:
    """Identifies what a qualification measured: provider, endpoint, models and JSON mode (never the secrets)."""
    parts = [cfg.get("provider"), cfg.get("base_url") or "", cfg.get("check_model"), cfg.get("link_model"),
             cfg.get("json_mode") or ""]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


def _public(row: SettingRow | None, config_key: str) -> dict[str, Any]:
    value = dict(row.value) if row else {}
    provider = value.get("provider", "openrouter")
    if provider not in LLM_PROVIDERS:
        provider = "openrouter"
    defaults = LLM_PROVIDERS[provider]
    key = decrypt(row.secret) if row and row.secret else None
    headers = _headers(row)
    custom = provider == "custom"
    out = {
        "configured": row is not None,
        "enabled": bool(value.get("enabled", False)),
        "provider": provider,
        "check_model": value.get("check_model") or defaults["check_model"],
        "link_model": value.get("link_model") or (value.get("check_model") if custom else None) or defaults["link_model"],
        "base_url": value.get("base_url") if custom else None,
        "json_mode": (value.get("json_mode") or "json_object") if custom else None,
        "has_key": bool(key),
        "key_hint": mask(key),
        "header_names": sorted(headers),
        "header_hints": {k: mask(v) for k, v in sorted(headers.items())},
        "ready": bool(row is not None and value.get("enabled", False)
                      and (bool(value.get("base_url") and value.get("check_model")) if custom else bool(key))),
        "config_key": config_key,
    }
    out["fingerprint"] = config_fingerprint(out)
    out["qualification"] = latest_qualification(config_key, out["fingerprint"])
    return out


def llm_settings_public(user_id: int) -> dict[str, Any]:
    key = user_llm_key(user_id)
    out = _public(_get(key), key)
    out["providers"] = LLM_PROVIDERS
    out["json_modes"] = JSON_MODES
    return out


def _full(row: SettingRow | None, config_key: str) -> dict[str, Any] | None:
    if row is None:
        return None
    public = _public(row, config_key)
    public["api_key"] = decrypt(row.secret) if row.secret else None
    public["headers"] = _headers(row)
    return public


def llm_config(user_id: int) -> dict[str, Any] | None:
    """Full config including the decrypted key, for server-side use only. None if never configured in the UI."""
    key = user_llm_key(user_id)
    return _full(_get(key), key)


def _save_llm(config_key: str, enabled: bool, provider: str, check_model: str | None, link_model: str | None,
              api_key: str | None, base_url: str | None = None, json_mode: str | None = None,
              headers: dict[str, str] | None = None, extra: dict[str, Any] | None = None) -> None:
    from .llm.openrouter_client import clean_headers, normalize_base_url

    if provider not in LLM_PROVIDERS:
        raise ValueError(f"unknown provider {provider}")
    row = _get(config_key)
    previous = dict(row.value or {}) if row else {}
    value: dict[str, Any] = {"enabled": enabled, "provider": provider,
                             "check_model": (check_model or "").strip() or None,
                             "link_model": (link_model or "").strip() or None, **(extra or {})}
    same_endpoint = previous.get("provider") == provider
    if provider == "custom":
        from .llm.netguard import check_url

        if not (base_url or "").strip():
            raise ValueError("enter the base URL of your OpenAI-compatible server")
        if not value["check_model"]:
            raise ValueError("enter the model name the server expects")
        url = normalize_base_url(base_url or "")
        check_url(url)  # SSRF guard (UnsafeURL is a ValueError); checked again on every request
        mode = json_mode or previous.get("json_mode") or "json_object"
        if mode not in JSON_MODES:
            raise ValueError(f"JSON mode must be one of {', '.join(JSON_MODES)}")
        value.update({"base_url": url, "json_mode": mode})
        # A stored key or header must never follow the configuration to a different server.
        same_endpoint = same_endpoint and urlsplit(previous.get("base_url") or "").netloc == urlsplit(url).netloc
    if api_key is not None:
        secret: str | None | bool = api_key.strip() or None
    elif row is not None and not same_endpoint:
        secret = None  # a key for one provider or server is useless for, and must not leak to, another
    else:
        secret = False
    if headers is not None:
        new_headers: dict[str, str] | None | bool = clean_headers(headers) if provider == "custom" else None
    elif row is not None and (not same_endpoint or provider != "custom"):
        new_headers = None
    else:
        new_headers = False
    _put(config_key, value, secret, new_headers)


def save_llm_settings(user_id: int, enabled: bool, provider: str, check_model: str | None, link_model: str | None,
                      api_key: str | None, base_url: str | None = None, json_mode: str | None = None,
                      headers: dict[str, str] | None = None) -> None:
    _save_llm(user_llm_key(user_id), enabled, provider, check_model, link_model, api_key, base_url, json_mode, headers)


# ------------------------------------------------------------------ per-project LLM
LOCAL_PROJECT = "local"


def project_key_for(project_id: str, user_id: int) -> str | None:
    """Storage key of a project as the API names it ("local" or a connected repository "owner/name")."""
    if project_id == LOCAL_PROJECT:
        return LOCAL_PROJECT
    with session() as db:
        repo = db.query(RepoRow).filter(RepoRow.full_name == project_id, RepoRow.owner_id == user_id).first()
        return f"repo:{repo.id}" if repo else None


def project_key_for_mr(row: MergeRequestRow) -> str | None:
    """The project a merge request belongs to: its connected repository, or the shared demo workspace."""
    if (row.source or "local") == "github" and row.repo:
        with session() as db:
            repo = db.query(RepoRow).filter(RepoRow.full_name == row.repo, RepoRow.owner_id == row.owner_id).first()
            return f"repo:{repo.id}" if repo else None
    if row.owner_id is None:
        return LOCAL_PROJECT
    return None


def can_manage_project(project_id: str, user) -> bool:
    """Project members may set the project's LLM: whoever connected the repository; the shared demo workspace
    (analysed for every user) only by the administrator."""
    if project_id == LOCAL_PROJECT:
        return bool(user.is_admin)
    return project_key_for(project_id, user.id) is not None


def project_llm_public(project_key: str) -> dict[str, Any] | None:
    key = project_llm_key(project_key)
    row = _get(key)
    if row is None:
        return None
    out = _public(row, key)
    out["set_by"] = (row.value or {}).get("set_by_name")
    out["updated_at"] = (row.value or {}).get("updated_at")
    return out


def project_llm_config(project_key: str) -> dict[str, Any] | None:
    key = project_llm_key(project_key)
    return _full(_get(key), key)


def save_project_llm(project_key: str, user, provider: str, check_model: str | None, link_model: str | None,
                     api_key: str | None, base_url: str | None = None, json_mode: str | None = None,
                     headers: dict[str, str] | None = None) -> None:
    _save_llm(project_llm_key(project_key), True, provider, check_model, link_model, api_key, base_url, json_mode,
              headers, extra={"set_by": user.id, "set_by_name": user.name or user.email, "updated_at": time.time()})


def delete_project_llm(project_key: str) -> None:
    with session() as db:
        row = db.get(SettingRow, project_llm_key(project_key))
        if row is not None:
            db.delete(row)
            db.commit()


def effective_llm_config(project_key: str | None, user_id: int | None) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """The configuration an analysis of this project uses, and where it comes from."""
    if project_key:
        cfg = project_llm_config(project_key)
        if cfg and cfg["ready"]:
            return cfg, _source("project", cfg, project_key)
    if is_demo_user(user_id):
        owner = owner_user_id()
        cfg = llm_config(owner) if owner is not None else None
        if cfg and cfg["ready"]:
            return cfg, _source("owner", cfg, project_key)
        return None, {"scope": "none", "project": project_key}
    cfg = llm_config(user_id) if user_id is not None else None
    if cfg and cfg["ready"]:
        return cfg, _source("user", cfg, project_key)
    return None, {"scope": "none", "project": project_key}


# ------------------------------------------------------------------ demo account
def is_demo_user(user_id: int | None) -> bool:
    from .auth import DEMO_LOGIN

    if user_id is None:
        return False
    with session() as db:
        user = db.get(UserRow, user_id)
        return user is not None and user.email == DEMO_LOGIN


def owner_user_id() -> int | None:
    """The owner whose LLM the demo account borrows: SPECTRACT_ADMIN_EMAIL's account, else the first administrator."""
    from .auth import DEMO_LOGIN

    with session() as db:
        query = db.query(UserRow).filter(UserRow.email != DEMO_LOGIN)
        user = (query.filter(UserRow.email == settings.admin_email).first() if settings.admin_email else None) \
            or query.filter(UserRow.is_admin.is_(True)).order_by(UserRow.id).first()
        return user.id if user else None


DEMO_USAGE_KEY = "demo:usage"
_demo_lock = threading.Lock()


def demo_usage() -> dict[str, Any]:
    today = datetime.now(timezone.utc).date().isoformat()
    row = _get(DEMO_USAGE_KEY)
    value = dict(row.value or {}) if row else {}
    used = int(value.get("count", 0)) if value.get("date") == today else 0
    limit = max(settings.demo_daily_analyses, 0)
    return {"date": today, "used": used, "limit": limit, "remaining": max(limit - used, 0)}


def take_demo_analyses(wanted: int) -> int:
    """Reserve up to `wanted` analyses from the demo account's daily allowance; returns how many were granted."""
    with _demo_lock:
        usage = demo_usage()
        granted = min(max(wanted, 0), usage["remaining"])
        if granted:
            _put(DEMO_USAGE_KEY, {"date": usage["date"], "count": usage["used"] + granted})
        return granted


def _source(scope: str, cfg: dict[str, Any], project_key: str | None) -> dict[str, Any]:
    return {"scope": scope, "project": project_key, "provider": cfg["provider"], "check_model": cfg["check_model"],
            "config_key": cfg["config_key"], "label": f"{LLM_PROVIDERS[cfg['provider']]['label']} · {cfg['check_model']}"}


# ------------------------------------------------------------------ model qualification results
def latest_qualification(config_key: str, fingerprint: str | None = None) -> dict[str, Any] | None:
    """The newest qualification of a configuration; `stale` if the configuration changed since."""
    with session() as db:
        row = (db.query(LLMQualificationRow).filter(LLMQualificationRow.config_key == config_key)
               .order_by(LLMQualificationRow.id.desc()).first())
        if row is None:
            return None
        return qualification_dict(row, fingerprint)


def qualification_dict(row: LLMQualificationRow, fingerprint: str | None = None) -> dict[str, Any]:
    return {"id": row.id, "status": row.status, "progress": row.progress or {}, "error": row.error,
            "result": json.loads(row.result_json) if row.result_json else None, "model": row.model,
            "created_at": row.created_at, "finished_at": row.finished_at,
            "stale": fingerprint is not None and row.fingerprint != fingerprint}


# ------------------------------------------------------------------ GitHub
def github_token(user_id: int | None) -> str | None:
    if user_id is None:
        return None
    row = _get(_k("github", user_id))
    return decrypt(row.secret) if row and row.secret else None


def github_settings_public(user_id: int) -> dict[str, Any]:
    token = github_token(user_id)
    return {"has_token": bool(token), "token_hint": mask(token)}


def save_github_token(user_id: int, token: str | None) -> None:
    _put(_k("github", user_id), {}, (token or "").strip() or None)


# ------------------------------------------------------------------ analysis queue (pause / resume)
def queue_paused(user_id: int | None) -> bool:
    if user_id is None:
        return False
    row = _get(_k("queue", user_id))
    return bool(row and (row.value or {}).get("paused"))


def set_queue_paused(user_id: int, paused: bool) -> None:
    _put(_k("queue", user_id), {"paused": paused})
