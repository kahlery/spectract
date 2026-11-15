"""Workspace settings entered in the UI: LLM on/off, provider and key (BYOK), GitHub token."""

from __future__ import annotations

from typing import Any

from .db import SettingRow, session
from .secrets_store import decrypt, encrypt, mask

LLM_PROVIDERS = {
    "openrouter": {"label": "OpenRouter", "check_model": "baidu/ernie-5.5-flash-preview:free",
                   "link_model": "baidu/ernie-5.5-flash-preview:free"},
    "anthropic": {"label": "Claude Platform", "check_model": "claude-opus-5-5", "link_model": "claude-haiku-5-5"},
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
def llm_settings_public() -> dict[str, Any]:
    row = _get("llm")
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


def llm_config() -> dict[str, Any] | None:
    """Full config including the decrypted key, for server-side use only. None if never configured in the UI."""
    row = _get("llm")
    if row is None:
        return None
    public = llm_settings_public()
    public["api_key"] = decrypt(row.secret) if row.secret else None
    return public


def save_llm_settings(enabled: bool, provider: str, check_model: str | None, link_model: str | None,
                      api_key: str | None) -> None:
    if provider not in LLM_PROVIDERS:
        raise ValueError(f"unknown provider {provider}")
    row = _get("llm")
    previous_provider = (row.value or {}).get("provider") if row else None
    value = {"enabled": enabled, "provider": provider, "check_model": (check_model or "").strip() or None,
             "link_model": (link_model or "").strip() or None}
    if api_key is not None:
        secret: str | None | bool = api_key.strip() or None
    elif previous_provider and previous_provider != provider:
        secret = None  # a key for one provider is useless for the other
    else:
        secret = False
    _put("llm", value, secret)


# ------------------------------------------------------------------ GitHub
def github_token() -> str | None:
    row = _get("github")
    return decrypt(row.secret) if row and row.secret else None


def github_settings_public() -> dict[str, Any]:
    token = github_token()
    return {"has_token": bool(token), "token_hint": mask(token)}


def save_github_token(token: str | None) -> None:
    _put("github", {}, (token or "").strip() or None)
