"""Claude via the official Anthropic SDK, with structured outputs."""

from __future__ import annotations

import json

import anthropic

from ..config import settings
from .base import LLMClient, TokenUsage, estimate_cost, note_usage

# Server-side fallback on refusals is supported for the Opus/Sonnet/Fable lines, not for Haiku.
_FALLBACK_MODELS = ("claude-opus", "claude-sonnet", "claude-fable")


class AnthropicClient(LLMClient):
    name = "anthropic"

    def __init__(self, api_key: str | None = None, check_model: str | None = None, link_model: str | None = None) -> None:
        # api_key=None lets the SDK resolve credentials itself (ANTHROPIC_API_KEY, `ant auth login` profile, ...)
        self.client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        self.check_model = check_model or settings.check_model
        self.link_model = link_model or settings.link_model

    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        parsed, _ = self._complete_json_with_usage(system, user, schema, model)
        return parsed

    def _complete_json_with_usage(
        self, system: str, user: str, schema: dict, model: str, purpose: str = "", reasoning_effort: str | None = None
    ) -> tuple[dict, TokenUsage]:
        kwargs: dict = {}
        if model.startswith(_FALLBACK_MODELS):
            kwargs["betas"] = ["server-side-fallback-2026-07-01"]
            kwargs["fallbacks"] = "default"
        # Sampling parameters (temperature) are not accepted by current Claude models; determinism comes from
        # structured outputs, low effort for the high-volume link check, and logged prompts.
        effort = reasoning_effort if reasoning_effort in ("low", "medium", "high") else (
            "low" if model == self.link_model or purpose == "confirm_links" else "high"
        )
        response = self.client.beta.messages.create(
            model=model,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"format": {"type": "json_schema", "schema": schema}, "effort": effort},
            **kwargs,
        )
        if response.stop_reason == "refusal":
            raise RuntimeError("model refused the request")
        if response.stop_reason == "max_tokens":
            raise RuntimeError("output truncated (max_tokens)")
        u = getattr(response, "usage", None)
        inp = int(getattr(u, "input_tokens", 0) or 0) if u else 0
        out = int(getattr(u, "output_tokens", 0) or 0) if u else 0
        cached = int(getattr(u, "cache_read_input_tokens", 0) or 0) if u else 0
        if u is not None:
            note_usage({"prompt_tokens": getattr(u, "input_tokens", None),
                        "completion_tokens": getattr(u, "output_tokens", None)})
        usage = TokenUsage(
            input_tokens=inp, output_tokens=out, cached_tokens=cached,
            estimated_cost_usd=estimate_cost(model, inp, out, cached, provider="anthropic"),
        )
        text = next((b.text for b in response.content if b.type == "text"), "{}")
        return json.loads(text), usage
