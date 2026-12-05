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
from .base import LLMClient

MODEL_NAME = os.environ.get("SPECTRACT_LLM_FILE_MODEL", "claude-sonnet-5-5 (via Claude Code subagents)")

_JSON_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


class AnswerPending(RuntimeError):
    """No answer file yet: the prompt was written to disk."""


def prompt_key(role: str, system: str, user: str, schema: dict) -> str:
    payload = json.dumps([role, system, user, schema], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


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
        errors.append(f"{path}: {value!r} not in enum")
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


class FileLLMClient(LLMClient):
    name = "file"
    cacheable = False  # answers appear between runs: never serve or store a cached report

    def __init__(self, directory: str | Path | None = None, model: str | None = None) -> None:
        self.dir = Path(directory or os.environ.get("SPECTRACT_LLM_FILE_DIR") or settings.cache_dir / "llm-file")
        self.check_model = self.link_model = model or MODEL_NAME
        self._purpose = threading.local()

    def structured(self, system: str, user: str, schema: dict, model: str | None = None, purpose: str = "") -> dict:
        self._purpose.value = purpose  # checks run in a thread pool: the purpose is per thread
        try:
            return super().structured(system, user, schema, model, purpose)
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
