"""Open-weight models served locally by Ollama: comparison and offline fallback."""

from __future__ import annotations

import json

import httpx

from ..config import settings
from .base import LLMClient


class OllamaClient(LLMClient):
    name = "ollama"

    def __init__(self) -> None:
        self.check_model = settings.ollama_model
        self.link_model = settings.ollama_model
        self.http = httpx.Client(base_url=settings.ollama_url, timeout=600)

    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        resp = self.http.post("/api/chat", json={
            "model": model,
            "stream": False,
            "format": schema,
            "options": {"temperature": 0},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        })
        resp.raise_for_status()
        return json.loads(resp.json()["message"]["content"])
