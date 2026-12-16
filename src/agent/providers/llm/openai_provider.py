"""OpenAI and Azure OpenAI, over Chat Completions.

Two differences from Anthropic that the adapter has to absorb:
  - tool arguments arrive as a JSON *string*, not an object, and a truncated
    reply can make that string unparseable
  - tool results are their own message role, not blocks inside a user message
"""
from __future__ import annotations

import json
from typing import Any

from agent.http import HttpError, post
from agent.models import LlmResponse, ToolCall, Usage
from agent.providers.llm._common import LLM_TIMEOUT, b64, is_tool_results, with_retry

PUBLIC_ENDPOINT = "https://api.openai.com/v1/chat/completions"


class OpenAIProvider:
    name = "openai"
    supports_images = True

    def __init__(
        self,
        model: str,
        api_key: str,
        max_tokens: int = 16000,
        temperature: float = 0.0,
        endpoint: str | None = None,
        api_version: str | None = None,
        azure: bool = False,
    ) -> None:
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.azure = azure
        self._use_max_completion_tokens = False
        self._drop_temperature = False

        if azure:
            if not endpoint:
                raise ValueError("azure_openai needs llm.endpoint, e.g. https://x.openai.azure.com")
            version = api_version or "2024-10-21"
            self.url = (
                f"{endpoint.rstrip('/')}/openai/deployments/{model}"
                f"/chat/completions?api-version={version}"
            )
            self.headers = {"api-key": api_key, "content-type": "application/json"}
        else:
            self.url = endpoint or PUBLIC_ENDPOINT
            self.headers = {
                "Authorization": f"Bearer {api_key}",
                "content-type": "application/json",
            }

    def complete(self, *, system, messages, tools=None, max_tokens=None) -> LlmResponse:
        payload: dict[str, Any] = {
            "messages": [{"role": "system", "content": system}]
            + _translate_all(messages),
        }
        limit = max_tokens or self.max_tokens
        if self._use_max_completion_tokens:
            payload["max_completion_tokens"] = limit
        else:
            payload["max_tokens"] = limit
        if not self._drop_temperature:
            payload["temperature"] = self.temperature
        if not self.azure:
            payload["model"] = self.model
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

        data = with_retry(lambda: self._send(payload))
        return _normalise(data)

    def _send(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Send, and adapt once to the newer parameter rules if the API objects.

        Newer OpenAI models reject `max_tokens` in favour of
        `max_completion_tokens`, and reject any temperature other than 1. Rather
        than make the user know which model is which, adapt on the 400 and
        remember the answer for the rest of the run.
        """
        try:
            return post(self.url, headers=self.headers, json_body=payload, timeout=LLM_TIMEOUT)
        except HttpError as exc:
            if exc.status != 400:
                raise
            body = exc.body.lower()
            adjusted = dict(payload)
            changed = False
            if "max_completion_tokens" in body and "max_tokens" in adjusted:
                adjusted["max_completion_tokens"] = adjusted.pop("max_tokens")
                self._use_max_completion_tokens = True
                changed = True
            if "temperature" in body and "temperature" in adjusted:
                adjusted.pop("temperature")
                self._drop_temperature = True
                changed = True
            if not changed:
                raise
            return post(self.url, headers=self.headers, json_body=adjusted, timeout=LLM_TIMEOUT)


def _translate_all(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in messages:
        if is_tool_results(message):
            for r in message["content"]:
                out.append(
                    {
                        "role": "tool",
                        "tool_call_id": r["call_id"],
                        "content": ("ERROR: " if r.get("is_error") else "") + r["content"],
                    }
                )
            continue

        if message["role"] == "assistant":
            entry: dict[str, Any] = {"role": "assistant", "content": message.get("content") or None}
            calls = message.get("_tool_calls") or []
            if calls:
                entry["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                    }
                    for c in calls
                ]
            out.append(entry)
            continue

        images = message.get("_images") or []
        if images:
            content: list[dict[str, Any]] = [{"type": "text", "text": message.get("content", "")}]
            for image in images:
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{image.media_type};base64,{b64(image.data)}"},
                    }
                )
            out.append({"role": "user", "content": content})
        else:
            out.append({"role": "user", "content": message.get("content", "")})
    return out


def _normalise(data: dict[str, Any]) -> LlmResponse:
    choice = (data.get("choices") or [{}])[0]
    message = choice.get("message", {}) or {}

    calls: list[ToolCall] = []
    for raw in message.get("tool_calls") or []:
        fn = raw.get("function", {})
        try:
            arguments = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            # A truncated reply produces invalid JSON. Surface it as a failing
            # tool call rather than crashing the run.
            arguments = {"__parse_error__": fn.get("arguments", "")[:500]}
        calls.append(ToolCall(id=raw.get("id", ""), name=fn.get("name", ""), arguments=arguments))

    finish = choice.get("finish_reason", "stop")
    usage_raw = data.get("usage", {}) or {}
    return LlmResponse(
        text=message.get("content") or "",
        tool_calls=calls,
        stop_reason={"tool_calls": "tool_use", "length": "max_tokens"}.get(finish, "end_turn"),
        usage=Usage(
            input_tokens=usage_raw.get("prompt_tokens", 0),
            output_tokens=usage_raw.get("completion_tokens", 0),
        ),
        raw=data,
    )
