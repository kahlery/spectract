"""LLM access. Providers are interchangeable; every call is logged with prompt, model, usage and output."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..config import settings

_log_lock = threading.Lock()

# Approximate USD per 1M tokens: (input, cached_input, output)
# More specific prefixes must come before shorter ones (e.g. *-flash-lite before *-flash).
MODEL_PRICING_PER_1M: dict[str, tuple[float, float, float]] = {
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-5.6-luna": (0.20, 0.02, 1.00),
    "gpt-6-sol": (1.25, 0.125, 10.00),
    "gpt-6-astra": (2.50, 0.25, 15.00),
    "gpt-5-mini": (0.25, 0.025, 2.00),
    "gpt-5": (1.25, 0.125, 10.00),
    "claude-opus": (15.00, 1.50, 75.00),
    "claude-sonnet": (3.00, 0.30, 15.00),
    "claude-haiku": (0.80, 0.08, 4.00),
    # Google Gemini 4 / 3.x / 2.5 (standard text routing; :batch handled as 0.5x in estimate_cost)
    "gemini-4-neon": (3.00, 0.30, 15.00),
    "gemini-4-hydrogen": (1.50, 0.15, 7.50),
    "gemini-3.1-pro-preview": (2.00, 0.20, 12.00),
    "gemini-3.8-flash": (0.75, 0.075, 3.75),
    "gemini-3.7-flash": (0.75, 0.075, 3.75),
    "gemini-3.6-flash": (0.75, 0.075, 3.75),
    "gemini-3.5-flash-lite": (0.30, 0.03, 2.50),
    "gemini-3.5-flash": (1.50, 0.15, 9.00),
    "gemini-3.1-flash-lite": (0.25, 0.025, 1.50),
    "gemini-3-flash-preview": (0.50, 0.05, 3.00),
    "gemini-2.5-pro": (1.25, 0.13, 10.00),
    "gemini-2.5-flash-lite": (0.10, 0.01, 0.40),
    "gemini-2.5-flash": (0.30, 0.03, 2.50),
    # Google Gemma (OpenRouter lowest/typical rates)
    "gemma-4-31b-it": (0.096, 0.096, 0.296),
    "gemma-4-26b-a4b-it": (0.032, 0.032, 0.117),
    "gemma-3-27b-it": (0.08, 0.08, 0.16),
    "gemma-3-12b-it": (0.05, 0.05, 0.15),
    "gemma-3-4b-it": (0.04, 0.04, 0.05),
}


@dataclass
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    estimated_cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def add(self, other: "TokenUsage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cached_tokens += other.cached_tokens
        self.reasoning_tokens += other.reasoning_tokens
        self.estimated_cost_usd = round(self.estimated_cost_usd + other.estimated_cost_usd, 6)

    def as_dict(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_tokens": self.cached_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "total_tokens": self.total_tokens,
            "estimated_cost_usd": round(self.estimated_cost_usd, 6),
        }


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolStepResult:
    text: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: TokenUsage = field(default_factory=TokenUsage)
    raw_state: Any = None


def estimate_cost(model: str, input_tokens: int, output_tokens: int, cached_tokens: int = 0, provider: str = "") -> float:
    if provider in ("ollama", "vllm"):
        return 0.0
    raw = (model or "").lower()
    is_batch = raw.endswith(":batch")
    low = raw.split("/", 1)[-1].removesuffix(":batch")
    rates: tuple[float, float, float] | None = None
    for prefix, r in MODEL_PRICING_PER_1M.items():
        if low.startswith(prefix):
            rates = r
            break
    if rates is None:
        return 0.0
    in_rate, cache_rate, out_rate = rates
    if is_batch:
        in_rate, cache_rate, out_rate = in_rate * 0.5, cache_rate * 0.5, out_rate * 0.5
    # gpt-6-luna long-context tier (>272k input tokens): 2x input/cache, 1.5x output
    if low.startswith("gpt-6-luna") and input_tokens > 272_000:
        in_rate, cache_rate, out_rate = in_rate * 2, cache_rate * 2, out_rate * 1.5
    uncached = max(0, input_tokens - cached_tokens)
    cost = (uncached * in_rate + cached_tokens * cache_rate + output_tokens * out_rate) / 1_000_000
    return round(cost, 6)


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

_FALLBACK_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "tool": {"type": "string"},
        "arguments": {"type": "object"},
        "final_text": {"type": "string"},
    },
    "required": ["tool", "arguments", "final_text"],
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

    def _ensure_usage(self) -> None:
        if not hasattr(self, "_usage_lock"):
            self._usage_lock = threading.Lock()
        if not hasattr(self, "_usage"):
            self._usage = TokenUsage()
        if not hasattr(self, "_calls"):
            self._calls = 0

    def reset_usage(self) -> None:
        self._ensure_usage()
        with self._usage_lock:
            self._usage = TokenUsage()
            self._calls = 0

    def _record_usage(self, usage: TokenUsage) -> None:
        self._ensure_usage()
        with self._usage_lock:
            self._usage.add(usage)
            self._calls += 1

    def usage_summary(self) -> dict[str, Any]:
        self._ensure_usage()
        with self._usage_lock:
            return {**self._usage.as_dict(), "calls": self._calls, "provider": self.name, "model": self.check_model}

    @abstractmethod
    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        """Return the model's JSON object; raise InvalidOutput if the reply holds no JSON object."""

    def _complete_json_with_usage(
        self, system: str, user: str, schema: dict, model: str, purpose: str = "", reasoning_effort: str | None = None
    ) -> tuple[dict, TokenUsage]:
        return self._complete_json(system, user, schema, model), TokenUsage()

    def _attempt(
        self,
        system: str,
        user: str,
        schema: dict,
        model: str,
        purpose: str = "",
        reasoning_effort: str | None = None,
        call_usage: TokenUsage | None = None,
    ) -> dict:
        before = dict(getattr(_usage, "value", None) or {})
        try:
            result, u = self._complete_json_with_usage(
                system, user, schema, model, purpose=purpose, reasoning_effort=reasoning_effort
            )
        except json.JSONDecodeError as exc:
            raise InvalidOutput(f"not valid JSON: {exc}", getattr(exc, "doc", "")[:2000]) from exc
        except InvalidOutput:
            after = getattr(_usage, "value", None)
            if call_usage is not None and after is not None and after != before:
                inp = after.get("prompt_tokens", 0) - before.get("prompt_tokens", 0)
                out = after.get("completion_tokens", 0) - before.get("completion_tokens", 0)
                call_usage.add(TokenUsage(input_tokens=inp, output_tokens=out,
                                          estimated_cost_usd=estimate_cost(model, inp, out, provider=self.name)))
            raise
        after = getattr(_usage, "value", None)
        if after is not None and after == before and (u.input_tokens or u.output_tokens):
            note_usage({"prompt_tokens": u.input_tokens, "completion_tokens": u.output_tokens})
        elif u.total_tokens == 0 and after is not None and after != before:
            inp = after.get("prompt_tokens", 0) - before.get("prompt_tokens", 0)
            out = after.get("completion_tokens", 0) - before.get("completion_tokens", 0)
            u = TokenUsage(input_tokens=inp, output_tokens=out,
                           estimated_cost_usd=estimate_cost(model, inp, out, provider=self.name))
        if call_usage is not None:
            call_usage.add(u)
        if not isinstance(result, dict):
            raise InvalidOutput("the answer is not a JSON object", json.dumps(result)[:2000])
        errors = schema_errors(result, schema)
        if errors:
            raise InvalidOutput("does not follow the schema: " + "; ".join(errors[:8]),
                                json.dumps(result, ensure_ascii=False)[:2000])
        return result

    def structured(
        self,
        system: str,
        user: str,
        schema: dict,
        model: str | None = None,
        purpose: str = "",
        reasoning_effort: str | None = None,
    ) -> dict:
        """One schema-checked JSON answer. Invalid output is retried once with a repair prompt; if that fails too,
        the error propagates and the caller records the check as not run (an LLM failure never grants Trust)."""
        model = model or self.check_model
        start = time.time()
        error = None
        result: dict = {}
        first_ok = repaired = False
        first_error = None
        call_usage = TokenUsage()
        _usage.value = {}
        try:
            try:
                result = self._attempt(
                    system, user, schema, model, purpose=purpose, reasoning_effort=reasoning_effort,
                    call_usage=call_usage,
                )
                first_ok = True
            except InvalidOutput as exc:
                first_error = str(exc)
                if not self.repair:
                    raise
                repair_user = user + REPAIR_PROMPT.format(error=str(exc)[:600], raw=exc.raw[:2000] or "(empty)")
                result = self._attempt(
                    system, repair_user, schema, model, purpose=purpose, reasoning_effort=reasoning_effort,
                    call_usage=call_usage,
                )
                repaired = True
        except Exception as exc:  # logged and surfaced as "not checked" by the caller
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            seconds = time.time() - start
            usage_dict = getattr(_usage, "value", None) or {}
            _usage.value = None
            if error is None or call_usage.total_tokens > 0:
                self._record_usage(call_usage)
            self._log(purpose, model, system, user, result, error, seconds, call_usage, first_error)
            if self.recorder is not None:
                try:
                    self.recorder({"purpose": purpose, "model": model, "seconds": round(seconds, 3),
                                   "first_try_ok": first_ok, "repaired": repaired, "ok": error is None,
                                   "invalid_output": first_error is not None or (error or "").startswith("InvalidOutput"),
                                   "error": error, "first_error": first_error,
                                   "prompt_tokens": usage_dict.get("prompt_tokens"),
                                   "completion_tokens": usage_dict.get("completion_tokens")})
                except Exception:
                    pass
        return result

    def tool_step(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        model: str | None = None,
        reasoning_effort: str = "medium",
        purpose: str = "agent_step",
    ) -> ToolStepResult:
        """Execute one bounded tool-calling turn. Default fallback emulates tool selection via structured JSON."""
        model = model or self.check_model
        tool_doc = json.dumps(tools, indent=1)
        history_doc = json.dumps(messages, indent=1, default=str)
        sys_prompt = (
            system
            + "\n\nYou must pick ONE tool from the list below and return JSON with keys "
            + '{"tool": "<name>", "arguments": {...}, "final_text": ""}.\n'
            + f"Available tools:\n{tool_doc}"
        )
        res = self.structured(
            sys_prompt, f"Conversation so far:\n{history_doc}", _FALLBACK_TOOL_SCHEMA,
            model=model, purpose=purpose, reasoning_effort=reasoning_effort,
        )
        tname = str(res.get("tool") or "").strip()
        targs = res.get("arguments") if isinstance(res.get("arguments"), dict) else {}
        if tname:
            return ToolStepResult(
                text=res.get("final_text") or None,
                tool_calls=[ToolCall(id=f"call_{int(time.time() * 1000)}", name=tname, arguments=targs)],
            )
        return ToolStepResult(text=str(res.get("final_text") or ""))

    def confirm_links(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not items:
            return []
        system = ("You check requirement traceability. For each item decide whether the artifact content "
                  "implements or tests the given requirement. Answer only from the content shown.")
        out: list[dict[str, Any]] = []
        for start in range(0, len(items), 25):
            chunk = items[start:start + 25]
            try:
                res = self.structured(
                    system, json.dumps(chunk, indent=1), LINK_SCHEMA, self.link_model,
                    purpose="confirm_links", reasoning_effort="none",
                )
                out += res.get("verdicts", [])
            except Exception:
                continue
        return out

    def _log(
        self,
        purpose,
        model,
        system,
        user,
        result,
        error,
        seconds,
        usage: TokenUsage | None = None,
        first_error: str | None = None,
    ) -> None:
        try:
            settings.llm_log.parent.mkdir(parents=True, exist_ok=True)
            record: dict[str, Any] = {
                "ts": time.time(), "provider": self.name, "model": model, "purpose": purpose,
                "seconds": round(seconds, 2), "system": system, "user": user, "output": result, "error": error,
            }
            if usage is not None:
                record["usage"] = usage.as_dict()
            if first_error:
                record["repair_after"] = first_error
            with _log_lock, settings.llm_log.open("a") as fh:
                fh.write(json.dumps(record, default=str) + "\n")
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
    from ..workspace import effective_llm_config, is_demo_user

    cfg, source = effective_llm_config(project_key, user_id)
    client = client_from_config(cfg)
    if client is None and is_demo_user(user_id):
        # the demo account's last resort: the provider configured in the server's environment (.env)
        client = get_llm()
        if client is not None:
            source = {"scope": "server", "project": project_key, "provider": client.name,
                      "check_model": client.check_model, "config_key": None,
                      "label": f"Server LLM · {client.check_model}"}
    return client, source


def get_llm(provider: str | None = None) -> LLMClient | None:
    """Build the LLM client.

    Environment-configured LLM, used by the CLI and the evaluation. The web app uses get_llm_for_user.
    """
    provider = (provider or settings.llm_provider).lower()
    if provider in ("none", "off", "offline"):
        return None
    if provider == "auto":
        if settings.openai_api_key:
            provider = "openai"
        elif settings.gemini_api_key:
            provider = "gemini"
        elif settings.openrouter_api_key:
            provider = "openrouter"
        elif _anthropic_credentials_available():
            provider = "anthropic"
        else:
            return None
    if provider == "openai":
        return build_client("openai", settings.openai_api_key, settings.openai_check_model, settings.openai_link_model)
    if provider == "gemini":
        return build_client("gemini", settings.gemini_api_key, settings.gemini_check_model, settings.gemini_link_model)
    if provider == "vllm":
        return build_client("vllm", settings.vllm_api_key or "EMPTY", settings.vllm_model, settings.vllm_model)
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

    if provider == "openai":
        from .openai_client import OpenAIClient

        return OpenAIClient(api_key=api_key, check_model=check_model, link_model=link_model)
    if provider == "vllm":
        from .vllm_client import VLLMClient

        return VLLMClient(api_key=api_key, check_model=check_model, link_model=link_model)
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
