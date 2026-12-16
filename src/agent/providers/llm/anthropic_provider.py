"""Claude, over the Messages API."""
from __future__ import annotations

from typing import Any

from agent.http import post
from agent.models import LlmResponse, ToolCall, Usage
from agent.providers.llm._common import LLM_TIMEOUT, b64, is_tool_results, with_retry

ENDPOINT = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"


class AnthropicProvider:
    name = "anthropic"
    supports_images = True

    def __init__(
        self,
        model: str,
        api_key: str,
        max_tokens: int = 16000,
        temperature: float = 0.0,
        endpoint: str = ENDPOINT,
    ) -> None:
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.endpoint = endpoint
        self.headers = {
            "x-api-key": api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }

    def complete(self, *, system, messages, tools=None, max_tokens=None) -> LlmResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens or self.max_tokens,
            "temperature": self.temperature,
            "system": system,
            "messages": [_translate(m) for m in messages],
        }
        if tools:
            payload["tools"] = tools          # already in Anthropic's shape

        data = with_retry(
            lambda: post(self.endpoint, headers=self.headers, json_body=payload, timeout=LLM_TIMEOUT)
        )
        return _normalise(data)


def _translate(message: dict[str, Any]) -> dict[str, Any]:
    role = message["role"]

    if is_tool_results(message):
        return {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": r["call_id"],
                    "content": r["content"],
                    "is_error": r.get("is_error", False),
                }
                for r in message["content"]
            ],
        }

    if role == "assistant":
        blocks: list[dict[str, Any]] = []
        if message.get("content"):
            blocks.append({"type": "text", "text": message["content"]})
        for call in message.get("_tool_calls", []) or []:
            blocks.append(
                {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
            )
        return {"role": "assistant", "content": blocks or [{"type": "text", "text": "(no output)"}]}

    blocks = [{"type": "text", "text": message.get("content", "")}]
    for image in message.get("_images", []) or []:
        blocks.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.media_type,
                    "data": b64(image.data),
                },
            }
        )
    return {"role": "user", "content": blocks}


def _normalise(data: dict[str, Any]) -> LlmResponse:
    text_parts: list[str] = []
    calls: list[ToolCall] = []
    for block in data.get("content", []):
        if block.get("type") == "text":
            text_parts.append(block.get("text", ""))
        elif block.get("type") == "tool_use":
            calls.append(
                ToolCall(id=block["id"], name=block["name"], arguments=block.get("input", {}))
            )
    usage_raw = data.get("usage", {})
    return LlmResponse(
        text="\n".join(p for p in text_parts if p),
        tool_calls=calls,
        stop_reason=data.get("stop_reason", "end_turn"),
        usage=Usage(
            input_tokens=usage_raw.get("input_tokens", 0),
            output_tokens=usage_raw.get("output_tokens", 0),
        ),
        raw=data,
    )
