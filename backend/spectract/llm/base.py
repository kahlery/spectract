"""LLM access. Providers are interchangeable; every call is logged with prompt, model and output."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from typing import Any

from ..config import settings

_log_lock = threading.Lock()

LINK_SCHEMA = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"index": {"type": "integer"}, "related": {"type": "boolean"}},
                "required": ["index", "related"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["verdicts"],
    "additionalProperties": False,
}


class LLMClient(ABC):
    name = "llm"
    check_model = ""
    link_model = ""

    @abstractmethod
    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        """Return a JSON object that follows `schema`."""

    def structured(self, system: str, user: str, schema: dict, model: str | None = None, purpose: str = "") -> dict:
        model = model or self.check_model
        start = time.time()
        error = None
        result: dict = {}
        try:
            result = self._complete_json(system, user, schema, model)
        except Exception as exc:  # logged and surfaced as "not checked" by the caller
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self._log(purpose, model, system, user, result, error, time.time() - start)
        return result

    def confirm_links(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not items:
            return []
        system = ("You check requirement traceability. For each item decide whether the artifact content "
                  "implements or tests the given requirement. Answer only from the content shown.")
        out: list[dict[str, Any]] = []
        for start in range(0, len(items), 25):
            chunk = items[start:start + 25]
            try:
                res = self.structured(system, json.dumps(chunk, indent=1), LINK_SCHEMA, self.link_model, "confirm_links")
                out += res.get("verdicts", [])
            except Exception:
                continue
        return out

    def _log(self, purpose, model, system, user, result, error, seconds) -> None:
        try:
            settings.llm_log.parent.mkdir(parents=True, exist_ok=True)
            record = {"ts": time.time(), "provider": self.name, "model": model, "purpose": purpose,
                      "seconds": round(seconds, 2), "system": system, "user": user, "output": result, "error": error}
            with _log_lock, settings.llm_log.open("a") as fh:
                fh.write(json.dumps(record) + "\n")
        except OSError:
            pass


def _anthropic_credentials_available() -> bool:
    import os

    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    if shutil.which("ant"):
        try:
            proc = subprocess.run(["ant", "auth", "status"], capture_output=True, text=True, timeout=10)
            return proc.returncode == 0 and "no active" not in proc.stdout.lower()
        except (OSError, subprocess.TimeoutExpired):
            return False
    return False


def get_llm_for_user(user_id: int | None) -> LLMClient | None:
    """The LLM a user configured in Settings (bring your own key); None if switched off or not configured."""
    if user_id is None:
        return None
    from ..workspace import llm_config

    cfg = llm_config(user_id)
    if cfg is None or not cfg["enabled"] or not cfg["api_key"]:
        return None
    return build_client(cfg["provider"], cfg["api_key"], cfg["check_model"], cfg["link_model"])


def get_llm(provider: str | None = None) -> LLMClient | None:
    """Build the LLM client.

    Environment-configured LLM, used by the CLI and the evaluation. The web app uses get_llm_for_user.
    """
    provider = (provider or settings.llm_provider).lower()
    if provider in ("none", "off", "offline"):
        return None
    if provider == "auto":
        if settings.openrouter_api_key:
            provider = "openrouter"
        elif _anthropic_credentials_available():
            provider = "anthropic"
        else:
            return None
    if provider == "openrouter":
        return build_client("openrouter", settings.openrouter_api_key, settings.openrouter_check_model,
                            settings.openrouter_link_model)
    if provider == "anthropic":
        return build_client("anthropic", None, settings.check_model, settings.link_model)
    if provider == "ollama":
        from .ollama_client import OllamaClient

        return OllamaClient()
    if provider == "file":  # prompts to disk, answers from disk (SPECTRACT_LLM_FILE_DIR)
        from .file_client import FileLLMClient

        return FileLLMClient()
    raise ValueError(f"Unknown LLM provider: {provider}")


def build_client(provider: str, api_key: str | None, check_model: str, link_model: str) -> LLMClient:
    from .openrouter_client import ENDPOINTS, OpenAICompatibleClient, OpenRouterClient

    if provider == "openrouter":
        return OpenRouterClient(api_key=api_key, check_model=check_model, link_model=link_model)
    if provider in ENDPOINTS:
        return OpenAICompatibleClient(provider, api_key or "", check_model, link_model)
    if provider == "anthropic":
        from .anthropic_client import AnthropicClient

        return AnthropicClient(api_key=api_key, check_model=check_model, link_model=link_model)
    raise ValueError(f"Unknown LLM provider: {provider}")
