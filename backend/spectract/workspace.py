"""Per-user settings entered in the UI: LLM on/off, provider and key (BYOK), GitHub token."""

from __future__ import annotations

from typing import Any

from .db import SettingRow, session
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
    "gemini": {"label": "Google Gemini", "check_model": "gemini-2.5-pro", "link_model": "gemini-2.5-flash",
               "key_prefix": "AIza…", "help": "Create one in Google AI Studio (aistudio.google.com/apikey); it has a free tier."},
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
}


def _get(key: str) -> SettingRow | None:
    with session() as db:
        return db.get(SettingRow, key)


def _put(key: str, value: dict[str, Any], secret: str | None | bool = False) -> None:
    """secret=False keeps the stored secret, None/"" removes it, a string replaces it."""
    with session() as db:
        row = db.get(SettingRow, key)
        if row is None:
            row = SettingRow(key=key, value={})
            db.add(row)
        row.value = value
        if secret is not False:
            row.secret = encrypt(secret) if secret else None
        db.commit()


# ------------------------------------------------------------------ LLM
def _k(key: str, user_id: int) -> str:
    return f"{key}:{user_id}"


def llm_settings_public(user_id: int) -> dict[str, Any]:
    row = _get(_k("llm", user_id))
    value = dict(row.value) if row else {}
    provider = value.get("provider", "openrouter")
    defaults = LLM_PROVIDERS.get(provider, LLM_PROVIDERS["openrouter"])
    key = decrypt(row.secret) if row and row.secret else None
    return {
        "configured": row is not None,
        "enabled": bool(value.get("enabled", False)),
        "provider": provider,
        "check_model": value.get("check_model") or defaults["check_model"],
        "link_model": value.get("link_model") or defaults["link_model"],
        "has_key": bool(key),
        "key_hint": mask(key),
        "providers": LLM_PROVIDERS,
    }


def llm_config(user_id: int) -> dict[str, Any] | None:
    """Full config including the decrypted key, for server-side use only. None if never configured in the UI."""
    row = _get(_k("llm", user_id))
    if row is None:
        return None
    public = llm_settings_public(user_id)
    public["api_key"] = decrypt(row.secret) if row.secret else None
    return public


def save_llm_settings(user_id: int, enabled: bool, provider: str, check_model: str | None, link_model: str | None,
                      api_key: str | None) -> None:
    if provider not in LLM_PROVIDERS:
        raise ValueError(f"unknown provider {provider}")
    row = _get(_k("llm", user_id))
    previous_provider = (row.value or {}).get("provider") if row else None
    value = {"enabled": enabled, "provider": provider, "check_model": (check_model or "").strip() or None,
             "link_model": (link_model or "").strip() or None}
    if api_key is not None:
        secret: str | None | bool = api_key.strip() or None
    elif previous_provider and previous_provider != provider:
        secret = None  # a key for one provider is useless for the other
    else:
        secret = False
    _put(_k("llm", user_id), value, secret)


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
