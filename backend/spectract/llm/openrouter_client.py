"""OpenAI-compatible chat completions APIs: OpenRouter (incl. free models), OpenAI, Google Gemini, Mistral, Groq,
DeepSeek, xAI and Together AI all speak the same protocol at different addresses.

Models differ in what they support: some accept a JSON schema, others only JSON mode, some reject a temperature.
This client asks for JSON mode, puts the schema into the prompt, validates the required keys and retries on rate
limits and malformed output, dropping options a model refuses.
"""

from __future__ import annotations

import json
import re
import threading
import time

import httpx

from ..config import settings
from .base import LLMClient, TokenUsage, estimate_cost

API_URL = "https://openrouter.ai/api/v1/chat/completions"

# provider -> chat completions endpoint (all OpenAI-compatible)
ENDPOINTS = {
    "openrouter": API_URL,
    "openai": "https://api.openai.com/v1/chat/completions",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "mistral": "https://api.mistral.ai/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "deepseek": "https://api.deepseek.com/chat/completions",
    "xai": "https://api.x.ai/v1/chat/completions",
    "together": "https://api.together.xyz/v1/chat/completions",
}

# Free tiers are rate limited (roughly 20 requests per minute); keep concurrency low, per provider.
_slots: dict[str, threading.Semaphore] = {}
_slots_lock = threading.Lock()


def _slot(provider: str) -> threading.Semaphore:
    with _slots_lock:
        return _slots.setdefault(provider, threading.Semaphore(2))


class OpenAICompatibleClient(LLMClient):
    def __init__(self, provider: str, api_key: str, check_model: str, link_model: str) -> None:
        if provider not in ENDPOINTS:
            raise ValueError(f"Unknown OpenAI-compatible provider: {provider}")
        if not api_key:
            raise RuntimeError(f"No {provider} API key configured")
        self.name = provider
        self.url = ENDPOINTS[provider]
        self.check_model = check_model
        self.link_model = link_model
        headers = {"Authorization": f"Bearer {api_key}"}
        if provider == "openrouter":
            headers.update({"HTTP-Referer": "https://github.com/spectract/spectract", "X-Title": "Spectract"})
        self.http = httpx.Client(timeout=180, headers=headers)

    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        parsed, _ = self._complete_json_with_usage(system, user, schema, model)
        return parsed

    def _complete_json_with_usage(
        self, system: str, user: str, schema: dict, model: str, purpose: str = "", reasoning_effort: str | None = None
    ) -> tuple[dict, TokenUsage]:
        system = (system + "\n\nAnswer with one JSON object only, no prose and no code fences. It must follow this "
                  "JSON schema:\n" + json.dumps(schema))
        body = {
            "model": model,
            "temperature": 0,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
        }
        last_error = ""
        for attempt in range(4):
            with _slot(self.name):
                resp = self.http.post(self.url, json=body)
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                time.sleep(min(20, 5 * 2 ** attempt))
                continue
            if resp.status_code == 400:
                text = resp.text.lower()
                if "temperature" in text and "temperature" in body:
                    body.pop("temperature")  # e.g. reasoning models accept only their default temperature
                    continue
                if "response_format" in body:
                    body.pop("response_format")  # model without JSON mode: rely on the prompt
                    continue
            resp.raise_for_status()
            data = resp.json()
            if "error" in data:
                last_error = str(data["error"])[:300]
                time.sleep(5)
                continue
            content = data["choices"][0]["message"].get("content") or ""
            parsed = _extract_json(content)
            # some free models echo the schema instead of answering it
            if parsed is not None and parsed.get("type") != "object" and all(k in parsed for k in schema.get("required", [])):
                raw_u = data.get("usage") or {}
                inp = int(raw_u.get("prompt_tokens") or 0)
                out = int(raw_u.get("completion_tokens") or 0)
                usage = TokenUsage(
                    input_tokens=inp, output_tokens=out,
                    estimated_cost_usd=estimate_cost(model, inp, out, provider=self.name),
                )
                return parsed, usage
            last_error = f"no valid JSON in reply: {content[:200]!r}"
        raise RuntimeError(f"{self.name} request failed after retries ({model}): {last_error}")


class OpenRouterClient(OpenAICompatibleClient):
    """OpenRouter with the environment defaults (CLI and evaluation)."""

    def __init__(self, api_key: str | None = None, check_model: str | None = None, link_model: str | None = None) -> None:
        super().__init__("openrouter", api_key or settings.openrouter_api_key or "",
                         check_model or settings.openrouter_check_model, link_model or settings.openrouter_link_model)


def _extract_json(text: str) -> dict | None:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    candidates = [fenced.group(1)] if fenced else []
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start:end + 1])
    for c in candidates:
        try:
            value = json.loads(c)
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            continue
    return None
