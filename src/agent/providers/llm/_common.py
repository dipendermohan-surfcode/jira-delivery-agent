"""Shared plumbing for every LLM adapter.

The orchestrator keeps one neutral message history. Each adapter translates it
into its vendor's shape on the way out and normalises the reply on the way back.
Nothing vendor-specific leaks past this package.

Neutral message shapes the orchestrator produces:

    {"role": "user",      "content": "text", "_images": [Attachment]}
    {"role": "assistant", "content": "text", "_tool_calls": [ToolCall]}
    {"role": "user",      "content": [{"call_id", "content", "is_error"}],
                          "_tool_results": True}
"""
from __future__ import annotations

import base64
import random
import time
from typing import Any, Callable

from agent.http import HttpError

RETRY_STATUSES = {408, 409, 429, 500, 502, 503, 504}
LLM_TIMEOUT = 300


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def with_retry(call: Callable[[], Any], *, attempts: int = 4, base_delay: float = 2.0) -> Any:
    """Retry transient failures with exponential backoff and jitter.

    A rate limit mid-run would otherwise waste everything done so far, and the
    budget caps already stop this from retrying forever.
    """
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return call()
        except HttpError as exc:
            if exc.status not in RETRY_STATUSES and exc.status != 0:
                raise
            last = exc
            if attempt == attempts - 1:
                break
            delay = base_delay * (2**attempt) + random.uniform(0, 1)
            time.sleep(delay)
    raise last  # type: ignore[misc]


def is_tool_results(message: dict[str, Any]) -> bool:
    return bool(message.get("_tool_results"))


def text_of(message: dict[str, Any]) -> str:
    content = message.get("content")
    return content if isinstance(content, str) else ""
