"""LLM access. Providers are interchangeable; every call is logged with prompt, model, usage and output."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from ..config import settings

_log_lock = threading.Lock()

# Approximate USD per 1M tokens: (input, cached_input, output)
MODEL_PRICING_PER_1M: dict[str, tuple[float, float, float]] = {
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-5.6-luna": (0.20, 0.02, 1.00),
    "gpt-6-sol": (1.25, 0.125, 10.00),
    "gpt-6-astra": (2.50, 0.25, 15.00),
    "gpt-5": (1.25, 0.125, 10.00),
    "gpt-5-mini": (0.25, 0.025, 2.00),
    "claude-opus": (15.00, 1.50, 75.00),
    "claude-sonnet": (3.00, 0.30, 15.00),
    "claude-haiku": (0.80, 0.08, 4.00),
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
    low = (model or "").lower()
    rates: tuple[float, float, float] | None = None
    for prefix, r in MODEL_PRICING_PER_1M.items():
        if low.startswith(prefix):
            rates = r
            break
    if rates is None:
        return 0.0
    in_rate, cache_rate, out_rate = rates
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


class LLMClient(ABC):
    name = "llm"
    check_model = ""
    link_model = ""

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
        """Return a JSON object that follows `schema`."""

    def _complete_json_with_usage(
        self, system: str, user: str, schema: dict, model: str, purpose: str = "", reasoning_effort: str | None = None
    ) -> tuple[dict, TokenUsage]:
        return self._complete_json(system, user, schema, model), TokenUsage()

    def structured(
        self,
        system: str,
        user: str,
        schema: dict,
        model: str | None = None,
        purpose: str = "",
        reasoning_effort: str | None = None,
    ) -> dict:
        model = model or self.check_model
        start = time.time()
        error = None
        result: dict = {}
        usage = TokenUsage()
        try:
            result, usage = self._complete_json_with_usage(
                system, user, schema, model, purpose=purpose, reasoning_effort=reasoning_effort
            )
            self._record_usage(usage)
        except Exception as exc:  # logged and surfaced as "not checked" by the caller
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self._log(purpose, model, system, user, result, error, time.time() - start, usage)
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

    def _log(self, purpose, model, system, user, result, error, seconds, usage: TokenUsage | None = None) -> None:
        try:
            settings.llm_log.parent.mkdir(parents=True, exist_ok=True)
            record: dict[str, Any] = {
                "ts": time.time(), "provider": self.name, "model": model, "purpose": purpose,
                "seconds": round(seconds, 2), "system": system, "user": user, "output": result, "error": error,
            }
            if usage is not None:
                record["usage"] = usage.as_dict()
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
        if settings.openai_api_key:
            provider = "openai"
        elif settings.openrouter_api_key:
            provider = "openrouter"
        elif _anthropic_credentials_available():
            provider = "anthropic"
        else:
            return None
    if provider == "openai":
        return build_client("openai", settings.openai_api_key, settings.openai_check_model, settings.openai_link_model)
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
    raise ValueError(f"Unknown LLM provider: {provider}")


def build_client(provider: str, api_key: str | None, check_model: str, link_model: str) -> LLMClient:
    from .openrouter_client import ENDPOINTS, OpenAICompatibleClient, OpenRouterClient

    if provider == "openai":
        from .openai_client import OpenAIClient

        return OpenAIClient(api_key=api_key, check_model=check_model, link_model=link_model)
    if provider == "vllm":
        from .vllm_client import VLLMClient

        return VLLMClient(api_key=api_key, check_model=check_model, link_model=link_model)
    if provider == "openrouter":
        return OpenRouterClient(api_key=api_key, check_model=check_model, link_model=link_model)
    if provider in ENDPOINTS:
        return OpenAICompatibleClient(provider, api_key or "", check_model, link_model)
    if provider == "anthropic":
        from .anthropic_client import AnthropicClient

        return AnthropicClient(api_key=api_key, check_model=check_model, link_model=link_model)
    raise ValueError(f"Unknown LLM provider: {provider}")
