"""OpenRouter (OpenAI-compatible chat completions API), e.g. for its free models.

Free models differ in what they support: some accept a JSON schema, others only JSON mode. This client
asks for JSON mode, puts the schema into the prompt, validates the required keys and retries on rate limits
and malformed output.
"""

from __future__ import annotations

import json
import re
import threading
import time

import httpx

from ..config import settings
from .base import LLMClient

API_URL = "https://openrouter.ai/api/v1/chat/completions"
# Free tiers are rate limited (roughly 20 requests per minute); keep concurrency low.
_slots = threading.Semaphore(2)


class OpenRouterClient(LLMClient):
    name = "openrouter"

    def __init__(self, api_key: str | None = None, check_model: str | None = None, link_model: str | None = None) -> None:
        key = api_key or settings.openrouter_api_key
        if not key:
            raise RuntimeError("No OpenRouter API key configured")
        self.check_model = check_model or settings.openrouter_check_model
        self.link_model = link_model or settings.openrouter_link_model
        self.http = httpx.Client(timeout=180, headers={
            "Authorization": f"Bearer {key}",
            "HTTP-Referer": "https://github.com/spectract/spectract",
            "X-Title": "Spectract",
        })

    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        system = (system + "\n\nAnswer with one JSON object only, no prose and no code fences. It must follow this "
                  "JSON schema:\n" + json.dumps(schema))
        body = {
            "model": model,
            "temperature": 0,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
        }
        last_error = ""
        for attempt in range(3):
            with _slots:
                resp = self.http.post(API_URL, json=body)
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                time.sleep(min(20, 5 * 2 ** attempt))
                continue
            if resp.status_code == 400 and "response_format" in body:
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
                return parsed
            last_error = f"no valid JSON in reply: {content[:200]!r}"
        raise RuntimeError(f"OpenRouter request failed after retries ({model}): {last_error}")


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
