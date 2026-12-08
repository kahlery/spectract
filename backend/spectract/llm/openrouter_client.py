"""OpenAI-compatible chat completions APIs: OpenRouter (incl. free models), OpenAI, Google Gemini, Mistral, Groq,
DeepSeek, xAI and Together AI all speak the same protocol at different addresses.

Models differ in what they support: some accept a JSON schema, others only JSON mode, some reject a temperature.
The same client serves a custom endpoint ("custom": vLLM, TGI, Ollama's /v1, LM Studio, gateways) whose base URL,
key, extra headers and JSON mode the user configures; its requests go through the SSRF guard in netguard.py.

This client asks for the configured JSON mode (json_schema, json_object or prompt only), always puts the schema into
the prompt, retries on rate limits and drops options a model refuses. Schema validation and the one repair retry
for malformed output live in LLMClient.structured.
"""

from __future__ import annotations

import json
import re
import threading
import time
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..config import settings
from .base import InvalidOutput, LLMClient, TokenUsage, estimate_cost, note_usage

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

JSON_MODES = ("json_schema", "json_object", "prompt")

# Free tiers are rate limited (roughly 20 requests per minute); keep concurrency low, per provider.
_slots: dict[str, threading.Semaphore] = {}
_slots_lock = threading.Lock()


def _slot(provider: str) -> threading.Semaphore:
    with _slots_lock:
        return _slots.setdefault(provider, threading.Semaphore(2))


def normalize_base_url(url: str) -> str:
    """The chat completions endpoint for a user-entered base URL.

    Accepts the API root (`http://host:8000/v1`), the full endpoint (`.../v1/chat/completions`) or a bare server
    (`http://host:11434`, then `/v1` is assumed). A query string is kept (Azure-style `?api-version=...`).
    """
    raw = (url or "").strip()
    if not raw:
        raise ValueError("base URL is empty")
    parts = urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("base URL must start with http:// or https://")
    if not parts.hostname:
        raise ValueError("base URL has no host")
    if parts.username or parts.password:
        raise ValueError("put credentials in the API key or a header, not in the URL")
    if parts.fragment:
        raise ValueError("base URL must not contain a #fragment")
    try:
        parts.port
    except ValueError as exc:
        raise ValueError(f"invalid port in base URL: {exc}") from None
    path = re.sub(r"/{2,}", "/", parts.path).rstrip("/")
    if not path.endswith("/chat/completions"):
        if path.endswith("/completions"):
            raise ValueError("use the chat completions endpoint (…/chat/completions) or the API root (…/v1)")
        path = (path or "/v1") + "/chat/completions"
    return urlunsplit((parts.scheme.lower(), parts.netloc, path, parts.query, ""))


_HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,100}$")
_FORBIDDEN_HEADERS = {"host", "content-length", "transfer-encoding", "connection", "content-type", "cookie",
                      "upgrade", "te", "trailer", "proxy-authorization", "keep-alive"}


def clean_headers(headers: dict[str, str] | None) -> dict[str, str]:
    """Validate extra request headers for a custom endpoint (e.g. a gateway's `api-key` or `X-Org-Id`)."""
    out: dict[str, str] = {}
    for name, value in (headers or {}).items():
        name, value = str(name).strip(), str(value).strip()
        if not name:
            continue
        if not _HEADER_NAME.match(name):
            raise ValueError(f"invalid header name {name!r}")
        if name.lower() in _FORBIDDEN_HEADERS:
            raise ValueError(f"header {name} cannot be set")
        if any(c in value for c in "\r\n\0") or len(value) > 4000:
            raise ValueError(f"invalid value for header {name}")
        out[name] = value
    if len(out) > 10:
        raise ValueError("at most 10 extra headers")
    return out


class OpenAICompatibleClient(LLMClient):
    def __init__(self, provider: str, api_key: str, check_model: str, link_model: str, *, base_url: str | None = None,
                 extra_headers: dict[str, str] | None = None, json_mode: str = "json_object", guard: bool = False,
                 allow_private: bool | None = None) -> None:
        if provider == "custom":
            if not base_url:
                raise ValueError("No base URL configured for the custom endpoint")
            self.url = normalize_base_url(base_url)
        elif provider in ENDPOINTS:
            if not api_key:
                raise RuntimeError(f"No {provider} API key configured")
            self.url = ENDPOINTS[provider]
        else:
            raise ValueError(f"Unknown OpenAI-compatible provider: {provider}")
        if json_mode not in JSON_MODES:
            raise ValueError(f"json_mode must be one of {', '.join(JSON_MODES)}")
        self.name = provider
        self.check_model = check_model
        self.link_model = link_model
        self.json_mode = json_mode
        headers = clean_headers(extra_headers)
        if api_key:
            headers.setdefault("Authorization", f"Bearer {api_key}")
        if provider == "openrouter":
            headers.update({"HTTP-Referer": "https://github.com/spectract/spectract", "X-Title": "Spectract"})
        if guard:
            from .netguard import check_url, guarded_client

            check_url(self.url, allow_private)  # early, clear error; the transport checks every request again
            self.http = guarded_client(180, headers, allow_private)
        else:
            self.http = httpx.Client(timeout=180, headers=headers)

    def _response_format(self, schema: dict, mode: str) -> dict | None:
        if mode == "json_schema":
            return {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
        if mode == "json_object":
            return {"type": "json_object"}
        return None

    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        parsed, _ = self._complete_json_with_usage(system, user, schema, model)
        return parsed

    def _complete_json_with_usage(
        self, system: str, user: str, schema: dict, model: str, purpose: str = "", reasoning_effort: str | None = None
    ) -> tuple[dict, TokenUsage]:
        # The schema is always in the prompt too: servers differ in how much of response_format they honour.
        system = (system + "\n\nAnswer with one JSON object only, no prose and no code fences. It must follow this "
                  "JSON schema:\n" + json.dumps(schema))
        mode = self.json_mode
        body: dict = {
            "model": model,
            "temperature": 0,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        fmt = self._response_format(schema, mode)
        if fmt:
            body["response_format"] = fmt
        last_error = ""
        for attempt in range(4):
            with _slot(self.name):
                resp = self.http.post(self.url, json=body)
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                time.sleep(min(20, 5 * 2 ** attempt))
                continue
            if resp.status_code in (400, 422):
                text = resp.text.lower()
                if "temperature" in text and "temperature" in body:
                    body.pop("temperature")  # e.g. reasoning models accept only their default temperature
                    continue
                if "response_format" in body:
                    # server without this JSON mode: step down json_schema -> json_object -> prompt only
                    if body["response_format"].get("type") == "json_schema":
                        body["response_format"] = {"type": "json_object"}
                    else:
                        body.pop("response_format")
                    continue
            if 300 <= resp.status_code < 400:
                raise RuntimeError(f"{self.name} endpoint answered with a redirect (HTTP {resp.status_code}); "
                                   "redirects are not followed, use the final URL")
            resp.raise_for_status()
            data = resp.json()
            if "error" in data:
                last_error = str(data["error"])[:300]
                time.sleep(5)
                continue
            note_usage(data.get("usage"))
            content = data["choices"][0]["message"].get("content") or ""
            parsed = _extract_json(content)
            if parsed is None:
                raise InvalidOutput(f"no JSON object in the reply: {content[:200]!r}", content[:2000])
            raw_u = data.get("usage") or {}
            inp = int(raw_u.get("prompt_tokens") or 0)
            out = int(raw_u.get("completion_tokens") or 0)
            usage = TokenUsage(
                input_tokens=inp, output_tokens=out,
                estimated_cost_usd=estimate_cost(model, inp, out, provider=self.name),
            )
            return parsed, usage  # the schema is checked by LLMClient.structured, which repairs once if needed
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
