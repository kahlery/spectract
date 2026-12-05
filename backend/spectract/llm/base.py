"""LLM access. Providers are interchangeable; every call is logged with prompt, model and output."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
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


_JSON_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def schema_errors(value, schema: dict, path: str = "$") -> list[str]:
    """Minimal JSON-schema check (type, enum, properties, required, additionalProperties, items)."""
    errors: list[str] = []
    t = schema.get("type")
    if t == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            return [f"{path}: expected integer"]
    elif t == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return [f"{path}: expected number"]
    elif t in _JSON_TYPES and not isinstance(value, _JSON_TYPES[t]):
        return [f"{path}: expected {t}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in enum {schema['enum']}")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        errors += [f"{path}: missing {k}" for k in schema.get("required", []) if k not in value]
        for k, v in value.items():
            if k in props:
                errors += schema_errors(v, props[k], f"{path}.{k}")
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unexpected key {k}")
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            errors += schema_errors(v, schema["items"], f"{path}[{i}]")
    return errors


class InvalidOutput(ValueError):
    """The model answered, but not with JSON that follows the schema. `raw` is the (truncated) answer."""

    def __init__(self, message: str, raw: str = "") -> None:
        super().__init__(message)
        self.raw = raw


REPAIR_PROMPT = """

---
Your previous answer could not be used: {error}
Previous answer (truncated):
{raw}
---
Answer again with one JSON object only (no prose, no code fences) that follows the JSON schema exactly: every
required key present, no extra keys, enum values spelled exactly as listed."""

# Token usage of the current call, set by providers that report it (per thread: checks run in a thread pool).
_usage = threading.local()


def note_usage(usage: dict | None) -> None:
    if not usage:
        return
    acc = getattr(_usage, "value", None)
    if acc is None:
        return
    for key in ("prompt_tokens", "completion_tokens"):
        value = usage.get(key)
        if isinstance(value, int):
            acc[key] = acc.get(key, 0) + value


class LLMClient(ABC):
    name = "llm"
    check_model = ""
    link_model = ""
    # Invalid JSON / schema violations get one more try with a repair prompt that quotes the error.
    repair = True
    # Optional callable receiving one record per structured() call (used by the model qualification).
    recorder: Callable[[dict], None] | None = None

    @abstractmethod
    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        """Return the model's JSON object; raise InvalidOutput if the reply holds no JSON object."""

    def _attempt(self, system: str, user: str, schema: dict, model: str) -> dict:
        try:
            result = self._complete_json(system, user, schema, model)
        except json.JSONDecodeError as exc:
            raise InvalidOutput(f"not valid JSON: {exc}", getattr(exc, "doc", "")[:2000]) from exc
        if not isinstance(result, dict):
            raise InvalidOutput("the answer is not a JSON object", json.dumps(result)[:2000])
        errors = schema_errors(result, schema)
        if errors:
            raise InvalidOutput("does not follow the schema: " + "; ".join(errors[:8]),
                                json.dumps(result, ensure_ascii=False)[:2000])
        return result

    def structured(self, system: str, user: str, schema: dict, model: str | None = None, purpose: str = "") -> dict:
        """One schema-checked JSON answer. Invalid output is retried once with a repair prompt; if that fails too,
        the error propagates and the caller records the check as not run (an LLM failure never grants Trust)."""
        model = model or self.check_model
        start = time.time()
        error = None
        result: dict = {}
        first_ok = repaired = False
        first_error = None
        _usage.value = {}
        try:
            try:
                result = self._attempt(system, user, schema, model)
                first_ok = True
            except InvalidOutput as exc:
                first_error = str(exc)
                if not self.repair:
                    raise
                repair_user = user + REPAIR_PROMPT.format(error=str(exc)[:600], raw=exc.raw[:2000] or "(empty)")
                result = self._attempt(system, repair_user, schema, model)
                repaired = True
        except Exception as exc:  # logged and surfaced as "not checked" by the caller
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            seconds = time.time() - start
            usage = getattr(_usage, "value", None) or {}
            _usage.value = None
            self._log(purpose, model, system, user, result, error, seconds, first_error)
            if self.recorder is not None:
                try:
                    self.recorder({"purpose": purpose, "model": model, "seconds": round(seconds, 3),
                                   "first_try_ok": first_ok, "repaired": repaired, "ok": error is None,
                                   "invalid_output": first_error is not None or (error or "").startswith("InvalidOutput"),
                                   "error": error, "first_error": first_error,
                                   "prompt_tokens": usage.get("prompt_tokens"),
                                   "completion_tokens": usage.get("completion_tokens")})
                except Exception:
                    pass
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

    def _log(self, purpose, model, system, user, result, error, seconds, first_error=None) -> None:
        try:
            settings.llm_log.parent.mkdir(parents=True, exist_ok=True)
            record = {"ts": time.time(), "provider": self.name, "model": model, "purpose": purpose,
                      "seconds": round(seconds, 2), "system": system, "user": user, "output": result, "error": error}
            if first_error:
                record["repair_after"] = first_error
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


def client_from_config(cfg: dict[str, Any] | None) -> LLMClient | None:
    """A client for a stored LLM configuration (user or project); None if switched off or incomplete."""
    if not cfg or not cfg.get("enabled"):
        return None
    if cfg.get("provider") == "custom":
        if not cfg.get("base_url"):
            return None
    elif not cfg.get("api_key"):
        return None
    return build_client(cfg["provider"], cfg.get("api_key"), cfg["check_model"], cfg["link_model"],
                        base_url=cfg.get("base_url"), headers=cfg.get("headers"), json_mode=cfg.get("json_mode"))


def get_llm_for_user(user_id: int | None) -> LLMClient | None:
    """The LLM a user configured in Settings (bring your own key); None if switched off or not configured."""
    if user_id is None:
        return None
    from ..workspace import llm_config

    return client_from_config(llm_config(user_id))


def get_llm_for_project(project_key: str | None, user_id: int | None) -> tuple[LLMClient | None, dict[str, Any]]:
    """The LLM for analysing a merge request of a project: the project's own configuration if a member set one,
    else the user's. Returns the client and a description of the configuration in effect."""
    from ..workspace import effective_llm_config

    cfg, source = effective_llm_config(project_key, user_id)
    return client_from_config(cfg), source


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
    if provider == "custom":  # an OpenAI-compatible server configured by the operator (SPECTRACT_CUSTOM_LLM_*)
        from ..config import Settings

        env = Settings()  # read now: the CLI may have set the variables from its flags
        if not env.custom_llm_url:
            raise ValueError("SPECTRACT_CUSTOM_LLM_URL is not set")
        model = env.custom_llm_model
        if not model:
            raise ValueError("SPECTRACT_CUSTOM_LLM_MODEL is not set")
        # configured by the operator, not by a user: private addresses are fine (on-prem model servers)
        return build_client("custom", env.custom_llm_key, model, env.custom_llm_link_model or model,
                            base_url=env.custom_llm_url, json_mode=env.custom_llm_json_mode, allow_private=True)
    if provider == "file":  # prompts to disk, answers from disk (SPECTRACT_LLM_FILE_DIR)
        from .file_client import FileLLMClient

        return FileLLMClient()
    raise ValueError(f"Unknown LLM provider: {provider}")


def build_client(provider: str, api_key: str | None, check_model: str, link_model: str, *, base_url: str | None = None,
                 headers: dict[str, str] | None = None, json_mode: str | None = None,
                 allow_private: bool | None = None) -> LLMClient:
    from .openrouter_client import ENDPOINTS, OpenAICompatibleClient, OpenRouterClient

    if provider == "openrouter":
        return OpenRouterClient(api_key=api_key, check_model=check_model, link_model=link_model)
    if provider == "custom":
        # a user-supplied endpoint: every request goes through the SSRF guard (see netguard.py)
        return OpenAICompatibleClient("custom", api_key or "", check_model, link_model, base_url=base_url,
                                      extra_headers=headers, json_mode=json_mode or "json_object",
                                      guard=True, allow_private=allow_private)
    if provider in ENDPOINTS:
        return OpenAICompatibleClient(provider, api_key or "", check_model, link_model)
    if provider == "anthropic":
        from .anthropic_client import AnthropicClient

        return AnthropicClient(api_key=api_key, check_model=check_model, link_model=link_model)
    raise ValueError(f"Unknown LLM provider: {provider}")
