"""File-based LLM: prompts are written to disk and answers are read back from disk.

Used to run the LLM checks without an API key: a first run dumps every prompt to `<dir>/prompts/<key>.json`
(the check is then recorded as not run), someone (e.g. Claude Code subagents) writes `<dir>/answers/<key>.json`,
and a second run replays those answers. The key is a hash of the role, the prompts and the JSON schema, so an
answer can only be replayed for exactly the prompt it was written for.

Directory: env SPECTRACT_LLM_FILE_DIR (default `<cache dir>/llm-file`).
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

from ..config import settings
from .base import LLMClient, schema_errors

MODEL_NAME = os.environ.get("SPECTRACT_LLM_FILE_MODEL", "claude-sonnet-5-5 (via Claude Code subagents)")

class AnswerPending(RuntimeError):
    """No answer file yet: the prompt was written to disk."""


def prompt_key(role: str, system: str, user: str, schema: dict) -> str:
    payload = json.dumps([role, system, user, schema], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


class FileLLMClient(LLMClient):
    name = "file"
    cacheable = False  # answers appear between runs: never serve or store a cached report
    repair = False  # a repair prompt would only write another prompt file; invalid answers fail the check

    def __init__(self, directory: str | Path | None = None, model: str | None = None) -> None:
        self.dir = Path(directory or os.environ.get("SPECTRACT_LLM_FILE_DIR") or settings.cache_dir / "llm-file")
        self.check_model = self.link_model = model or MODEL_NAME
        self._purpose = threading.local()

    def structured(
        self,
        system: str,
        user: str,
        schema: dict,
        model: str | None = None,
        purpose: str = "",
        reasoning_effort: str | None = None,
    ) -> dict:
        self._purpose.value = purpose  # checks run in a thread pool: the purpose is per thread
        try:
            return super().structured(system, user, schema, model, purpose, reasoning_effort=reasoning_effort)
        finally:
            self._purpose.value = ""

    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        purpose = getattr(self._purpose, "value", "")
        role = "link" if purpose == "confirm_links" else "check"
        key = prompt_key(role, system, user, schema)
        answer = self.dir / "answers" / f"{key}.json"
        if answer.exists():
            try:
                result = json.loads(answer.read_text())
            except json.JSONDecodeError as exc:
                raise ValueError(f"answer {key} is not valid JSON: {exc}") from exc
            errors = schema_errors(result, schema)
            if errors:
                raise ValueError(f"answer {key} does not follow the schema: {'; '.join(errors[:5])}")
            return result
        prompts = self.dir / "prompts"
        prompts.mkdir(parents=True, exist_ok=True)
        (prompts / f"{key}.json").write_text(json.dumps(
            {"key": key, "purpose": purpose, "role": role, "system": system, "user": user, "schema": schema},
            indent=1, ensure_ascii=False))
        raise AnswerPending(f"answer pending: prompt written to prompts/{key}.json")
