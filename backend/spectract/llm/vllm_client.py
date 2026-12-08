"""Self-hosted vLLM client via the official OpenAI SDK over /v1/chat/completions.

Supports structured JSON outputs (`response_format={"type": "json_schema"}` with fallback to
`extra_body={"guided_json": schema}` for older vLLM versions) and native tool calling (with automatic
fallback to JSON-action emulation if the server was launched without `--enable-auto-tool-choice`).
"""

from __future__ import annotations

import json
import time
from typing import Any

from ..config import settings
from .base import InvalidOutput, LLMClient, TokenUsage, ToolCall, ToolStepResult, note_usage
from .openrouter_client import _extract_json


def _usage_from_completion(resp: Any) -> TokenUsage:
    u = getattr(resp, "usage", None)
    if u is None:
        return TokenUsage()
    inp = int(getattr(u, "prompt_tokens", 0) or 0)
    out = int(getattr(u, "completion_tokens", 0) or 0)
    return TokenUsage(input_tokens=inp, output_tokens=out, estimated_cost_usd=0.0)


class VLLMClient(LLMClient):
    name = "vllm"

    def __init__(
        self,
        api_key: str | None = None,
        check_model: str | None = None,
        link_model: str | None = None,
        base_url: str | None = None,
    ) -> None:
        import openai

        self.url = (base_url or settings.vllm_url).rstrip("/")
        self.check_model = check_model or settings.vllm_model
        self.link_model = link_model or settings.vllm_model
        self.client = openai.OpenAI(
            base_url=self.url,
            api_key=api_key or settings.vllm_api_key or "EMPTY",
            timeout=300.0,
            max_retries=2,
        )

    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        result, _ = self._complete_json_with_usage(system, user, schema, model)
        return result

    def _complete_json_with_usage(
        self, system: str, user: str, schema: dict, model: str, purpose: str = "", reasoning_effort: str | None = None
    ) -> tuple[dict, TokenUsage]:
        safe_name = "".join(c if c.isalnum() or c in "_-" else "_" for c in (purpose or "spectract"))[:64]
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        try:
            resp = self.client.chat.completions.create(
                model=model,
                temperature=0,
                messages=messages,
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": safe_name, "strict": True, "schema": schema},
                },
            )
        except Exception:
            # Fallback for older vLLM servers that use guided_json instead of response_format.json_schema
            resp = self.client.chat.completions.create(
                model=model,
                temperature=0,
                messages=messages,
                extra_body={"guided_json": schema},
            )
        usage = _usage_from_completion(resp)
        if getattr(resp, "usage", None) is not None:
            note_usage({"prompt_tokens": usage.input_tokens, "completion_tokens": usage.output_tokens})
        content = resp.choices[0].message.content or ""
        parsed = _extract_json(content)
        if parsed is None:
            raise InvalidOutput(f"vllm returned non-JSON output ({model}): {content[:200]!r}", content[:2000])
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
        chat_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("parameters", {"type": "object", "properties": {}}),
                },
            }
            for t in tools
        ]
        chat_msgs: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            role = m.get("role")
            if role == "tool":
                chat_msgs.append({
                    "role": "tool",
                    "tool_call_id": str(m.get("tool_call_id") or m.get("call_id") or ""),
                    "content": str(m.get("content") or ""),
                })
            elif role == "assistant" and m.get("tool_calls"):
                chat_msgs.append({
                    "role": "assistant",
                    "content": m.get("content") or "",
                    "tool_calls": [
                        {
                            "id": str(tc["id"]),
                            "type": "function",
                            "function": {"name": str(tc["name"]), "arguments": json.dumps(tc.get("arguments") or {})},
                        }
                        for tc in m["tool_calls"]
                    ],
                })
            else:
                chat_msgs.append({"role": role or "user", "content": str(m.get("content") or "")})

        error = None
        usage = TokenUsage()
        calls: list[ToolCall] = []
        text: str | None = None
        try:
            resp = self.client.chat.completions.create(
                model=model,
                temperature=0,
                messages=chat_msgs,
                tools=chat_tools,
                tool_choice="auto",
            )
            usage = _usage_from_completion(resp)
            self._record_usage(usage)
            msg = resp.choices[0].message
            text = (msg.content or "").strip() or None
            for tc in msg.tool_calls or []:
                raw_args = tc.function.arguments or "{}"
                try:
                    parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except json.JSONDecodeError:
                    parsed_args = {}
                calls.append(ToolCall(
                    id=str(tc.id),
                    name=str(tc.function.name),
                    arguments=parsed_args if isinstance(parsed_args, dict) else {},
                ))
            return ToolStepResult(text=text, tool_calls=calls, usage=usage)
        except Exception as exc:
            # If the vLLM server wasn't started with --enable-auto-tool-choice, degrade cleanly to JSON-action mode.
            if "tool" in str(exc).lower() or "auto-tool-choice" in str(exc).lower():
                return super().tool_step(system, messages, tools, model=model, reasoning_effort=reasoning_effort, purpose=purpose)
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self._log(
                purpose, model, system, f"<{len(messages)} messages>",
                {"text": text, "tool_calls": [{"name": c.name, "arguments": c.arguments} for c in calls]},
                error, time.time() - start, usage,
            )
