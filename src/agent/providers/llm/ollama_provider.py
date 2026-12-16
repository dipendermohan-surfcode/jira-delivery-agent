"""A local model through Ollama. No key, no egress.

Useful for dry runs and for work that must not leave the network. Small local
models are weak at multi-step tool use, so expect more blocked runs.
"""
from __future__ import annotations

from typing import Any

from agent.http import post
from agent.models import LlmResponse, ToolCall, Usage
from agent.providers.llm._common import LLM_TIMEOUT, b64, is_tool_results, with_retry


class OllamaProvider:
    name = "ollama"
    supports_images = True

    def __init__(self, model: str, endpoint: str = "http://localhost:11434", max_tokens: int = 8000):
        self.model = model
        self.url = endpoint.rstrip("/") + "/api/chat"
        self.max_tokens = max_tokens

    def complete(self, *, system, messages, tools=None, max_tokens=None) -> LlmResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "messages": [{"role": "system", "content": system}] + _translate_all(messages),
            "options": {"num_predict": max_tokens or self.max_tokens, "temperature": 0},
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t["input_schema"],
                    },
                }
                for t in tools
            ]
        data = with_retry(lambda: post(self.url, json_body=payload, timeout=LLM_TIMEOUT))
        return _normalise(data)


def _translate_all(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in messages:
        if is_tool_results(message):
            for r in message["content"]:
                out.append(
                    {
                        "role": "tool",
                        "content": ("ERROR: " if r.get("is_error") else "") + r["content"],
                    }
                )
            continue
        if message["role"] == "assistant":
            entry: dict[str, Any] = {"role": "assistant", "content": message.get("content", "")}
            calls = message.get("_tool_calls") or []
            if calls:
                entry["tool_calls"] = [
                    {"function": {"name": c.name, "arguments": c.arguments}} for c in calls
                ]
            out.append(entry)
            continue
        entry = {"role": "user", "content": message.get("content", "")}
        images = message.get("_images") or []
        if images:
            entry["images"] = [b64(i.data) for i in images]
        out.append(entry)
    return out


def _normalise(data: dict[str, Any]) -> LlmResponse:
    message = data.get("message", {}) or {}
    calls: list[ToolCall] = []
    for i, raw in enumerate(message.get("tool_calls") or []):
        fn = raw.get("function", {})
        arguments = fn.get("arguments", {})
        if isinstance(arguments, str):
            import json as _json

            try:
                arguments = _json.loads(arguments)
            except _json.JSONDecodeError:
                arguments = {"__parse_error__": arguments[:500]}
        calls.append(ToolCall(id=f"ollama_{i}", name=fn.get("name", ""), arguments=arguments))

    return LlmResponse(
        text=message.get("content") or "",
        tool_calls=calls,
        stop_reason="tool_use" if calls else "end_turn",
        usage=Usage(
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
        ),
        raw=data,
    )
