"""OpenAI client using the official SDK and Responses API (/v1/responses).

Why Responses API instead of Chat Completions:
- For `gpt-6-luna` / `gpt-6-sol`, Chat Completions forbids tool calling unless `reasoning_effort="none"`.
- Responses API natively supports strict `json_schema` structured outputs, tool calling alongside configurable
  `reasoning.effort`, and detailed cached + reasoning token usage accounting.
"""

from __future__ import annotations

import json
import time
from typing import Any

from ..config import settings
from .base import InvalidOutput, LLMClient, TokenUsage, ToolCall, ToolStepResult, estimate_cost, note_usage
from .openrouter_client import ENDPOINTS, _extract_json


def _usage_from_response(resp: Any, model: str) -> TokenUsage:
    u = getattr(resp, "usage", None)
    if u is None:
        return TokenUsage()
    inp = int(getattr(u, "input_tokens", 0) or 0)
    out = int(getattr(u, "output_tokens", 0) or 0)
    in_det = getattr(u, "input_tokens_details", None)
    out_det = getattr(u, "output_tokens_details", None)
    cached = int(getattr(in_det, "cached_tokens", 0) or 0) if in_det is not None else 0
    reasoning = int(getattr(out_det, "reasoning_tokens", 0) or 0) if out_det is not None else 0
    return TokenUsage(
        input_tokens=inp,
        output_tokens=out,
        cached_tokens=cached,
        reasoning_tokens=reasoning,
        estimated_cost_usd=estimate_cost(model, inp, out, cached, provider="openai"),
    )


def _output_text(resp: Any) -> str:
    txt = getattr(resp, "output_text", None)
    if isinstance(txt, str) and txt.strip():
        return txt
    parts: list[str] = []
    for item in getattr(resp, "output", None) or []:
        if getattr(item, "type", None) == "message":
            for c in getattr(item, "content", None) or []:
                t = getattr(c, "text", None)
                if isinstance(t, str):
                    parts.append(t)
    return "\n".join(parts)


class OpenAIClient(LLMClient):
    name = "openai"

    def __init__(
        self,
        api_key: str | None = None,
        check_model: str | None = None,
        link_model: str | None = None,
        base_url: str | None = None,
    ) -> None:
        key = api_key or settings.openai_api_key
        if not key:
            raise RuntimeError("No openai API key configured")
        import openai

        self.url = base_url or ENDPOINTS["openai"]
        self.check_model = check_model or settings.openai_check_model
        self.link_model = link_model or settings.openai_link_model
        kwargs: dict[str, Any] = {"api_key": key, "timeout": 180.0, "max_retries": 3}
        if base_url:
            kwargs["base_url"] = base_url
        self.client = openai.OpenAI(**kwargs)

    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        result, _ = self._complete_json_with_usage(system, user, schema, model)
        return result

    def _complete_json_with_usage(
        self, system: str, user: str, schema: dict, model: str, purpose: str = "", reasoning_effort: str | None = None
    ) -> tuple[dict, TokenUsage]:
        effort = reasoning_effort
        if effort is None:
            effort = "none" if purpose == "confirm_links" else settings.openai_reasoning_effort
        safe_name = "".join(c if c.isalnum() or c in "_-" else "_" for c in (purpose or "spectract"))[:64]
        kwargs: dict[str, Any] = {
            "model": model,
            "instructions": system,
            "input": user,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": safe_name,
                    "strict": True,
                    "schema": schema,
                }
            },
        }
        if effort and effort != "default":
            kwargs["reasoning"] = {"effort": effort}

        try:
            resp = self.client.responses.create(**kwargs)
        except Exception as exc:
            # Older/non-reasoning models may reject `reasoning`; retry once without it.
            if "reasoning" in kwargs and "reasoning" in str(exc).lower():
                kwargs.pop("reasoning", None)
                resp = self.client.responses.create(**kwargs)
            else:
                raise

        usage = _usage_from_response(resp, model)
        if getattr(resp, "usage", None) is not None:
            note_usage({"prompt_tokens": usage.input_tokens, "completion_tokens": usage.output_tokens})
        raw = _output_text(resp)
        parsed = _extract_json(raw)
        if parsed is None:
            raise InvalidOutput(f"openai returned non-JSON output ({model}): {raw[:200]!r}", raw[:2000])
        return parsed, usage

    def tool_step(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        model: str | None = None,
        reasoning_effort: str = "medium",
        purpose: str = "agent_step",
    ) -> ToolStepResult:
        model = model or self.check_model
        start = time.time()
        resp_tools = [
            {
                "type": "function",
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("parameters", {"type": "object", "properties": {}}),
            }
            for t in tools
        ]
        # Convert generic message list into Responses API input items
        input_items: list[dict[str, Any]] = []
        for m in messages:
            role = m.get("role")
            if role == "tool":
                input_items.append({
                    "type": "function_call_output",
                    "call_id": str(m.get("tool_call_id") or m.get("call_id") or ""),
                    "output": str(m.get("content") or ""),
                })
            elif role == "assistant" and m.get("tool_calls"):
                for tc in m["tool_calls"]:
                    input_items.append({
                        "type": "function_call",
                        "call_id": str(tc["id"]),
                        "name": str(tc["name"]),
                        "arguments": json.dumps(tc.get("arguments") or {}),
                    })
            else:
                input_items.append({"role": role or "user", "content": str(m.get("content") or "")})

        kwargs: dict[str, Any] = {
            "model": model,
            "instructions": system,
            "input": input_items,
            "tools": resp_tools,
        }
        if reasoning_effort and reasoning_effort != "default":
            kwargs["reasoning"] = {"effort": reasoning_effort}

        error = None
        usage = TokenUsage()
        calls: list[ToolCall] = []
        text: str | None = None
        try:
            try:
                resp = self.client.responses.create(**kwargs)
            except Exception as exc:
                if "reasoning" in kwargs and "reasoning" in str(exc).lower():
                    kwargs.pop("reasoning", None)
                    resp = self.client.responses.create(**kwargs)
                else:
                    raise
            usage = _usage_from_response(resp, model)
            self._record_usage(usage)
            for item in getattr(resp, "output", None) or []:
                itype = getattr(item, "type", None)
                if itype == "function_call":
                    raw_args = getattr(item, "arguments", "{}") or "{}"
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    except json.JSONDecodeError:
                        parsed_args = {}
                    calls.append(ToolCall(
                        id=str(getattr(item, "call_id", None) or getattr(item, "id", "")),
                        name=str(getattr(item, "name", "")),
                        arguments=parsed_args if isinstance(parsed_args, dict) else {},
                    ))
            txt = _output_text(resp).strip()
            text = txt or None
            return ToolStepResult(text=text, tool_calls=calls, usage=usage)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self._log(
                purpose, model, system, f"<{len(messages)} messages>",
                {"text": text, "tool_calls": [{"name": c.name, "arguments": c.arguments} for c in calls]},
                error, time.time() - start, usage,
            )
