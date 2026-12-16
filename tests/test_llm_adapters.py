"""Translation tests for the LLM adapters.

No network and no keys: the vendor call is replaced, so what is under test is
the part that actually breaks — turning one neutral history into three different
vendor shapes and normalising three different replies back.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent.models import Attachment, ToolCall

PNG = Attachment(filename="design.png", media_type="image/png", data=b"\x89PNG-bytes")

NEUTRAL = [
    {"role": "user", "content": "Build the contact page", "_images": [PNG]},
    {"role": "assistant", "content": "Writing it", "_tool_calls": [
        ToolCall(id="call_1", name="write_file", arguments={"path": "a.html", "content": "<p>x</p>"})
    ]},
    {"role": "user", "_tool_results": True, "content": [
        {"call_id": "call_1", "content": "created a.html", "is_error": False}
    ]},
]


def test_anthropic_translation():
    from agent.providers.llm.anthropic_provider import _translate

    user, assistant, results = (_translate(m) for m in NEUTRAL)

    assert user["content"][0]["type"] == "text"
    assert user["content"][1]["type"] == "image"
    assert user["content"][1]["source"]["media_type"] == "image/png"

    kinds = [b["type"] for b in assistant["content"]]
    assert kinds == ["text", "tool_use"]
    assert assistant["content"][1]["input"] == {"path": "a.html", "content": "<p>x</p>"}

    assert results["role"] == "user"
    assert results["content"][0]["type"] == "tool_result"
    assert results["content"][0]["tool_use_id"] == "call_1"


def test_openai_translation():
    from agent.providers.llm.openai_provider import _translate_all
    import json

    out = _translate_all(NEUTRAL)
    assert out[0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    # OpenAI wants arguments as a JSON string, not an object
    assert json.loads(out[1]["tool_calls"][0]["function"]["arguments"])["path"] == "a.html"
    # tool results become their own role
    assert out[2]["role"] == "tool" and out[2]["tool_call_id"] == "call_1"


def test_ollama_translation():
    from agent.providers.llm.ollama_provider import _translate_all

    out = _translate_all(NEUTRAL)
    assert out[0]["images"] and isinstance(out[0]["images"][0], str)
    assert out[1]["tool_calls"][0]["function"]["arguments"]["path"] == "a.html"
    assert out[2]["role"] == "tool"


def test_anthropic_normalise():
    from agent.providers.llm.anthropic_provider import _normalise

    r = _normalise({
        "content": [
            {"type": "text", "text": "ok"},
            {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "x"}},
        ],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 120, "output_tokens": 30},
    })
    assert r.text == "ok"
    assert r.tool_calls[0].name == "read_file"
    assert r.usage.total == 150


def test_openai_normalise_handles_truncated_arguments():
    from agent.providers.llm.openai_provider import _normalise

    r = _normalise({
        "choices": [{
            "message": {"content": None, "tool_calls": [
                {"id": "t1", "function": {"name": "write_file", "arguments": '{"path": "a.ht'}}
            ]},
            "finish_reason": "length",
        }],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    })
    # A truncated reply must not crash the run; it surfaces as a parse error
    assert r.stop_reason == "max_tokens"
    assert "__parse_error__" in r.tool_calls[0].arguments


def test_every_adapter_declares_the_interface():
    from agent.providers.base import LlmProvider
    from agent.providers.llm.anthropic_provider import AnthropicProvider
    from agent.providers.llm.openai_provider import OpenAIProvider
    from agent.providers.llm.ollama_provider import OllamaProvider
    from agent.providers import stubs

    for klass, kwargs in [
        (AnthropicProvider, {"model": "m", "api_key": "k"}),
        (OpenAIProvider, {"model": "m", "api_key": "k"}),
        (OllamaProvider, {"model": "m"}),
    ]:
        instance = klass(**kwargs)
        assert isinstance(instance, LlmProvider), klass.__name__
        assert instance.supports_images is True
    assert isinstance(stubs.StubLlm(), LlmProvider)


def test_retry_gives_up_on_a_real_error():
    from agent.http import HttpError
    from agent.providers.llm._common import with_retry

    calls = {"n": 0}

    def boom():
        calls["n"] += 1
        raise HttpError(401, "https://api.example/v1", "bad key")

    try:
        with_retry(boom, attempts=3, base_delay=0)
    except HttpError as exc:
        assert exc.status == 401
    # 401 is not transient, so it must not be retried
    assert calls["n"] == 1
