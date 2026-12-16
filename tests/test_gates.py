"""The gates are the point of the orchestrator, so they get tested first.

Run: PYTHONPATH=src python3 -m pytest tests -q
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent.config import AgentConfig
from agent.models import LlmResponse, Outcome, StopReason, ToolCall, Usage
from agent.orchestrator import Orchestrator
from agent.providers import stubs


def make_config(tmp_path: Path, **policy: Any) -> AgentConfig:
    raw = {
        "llm": {"provider": "stub", "max_tokens": 1000},
        "issue_tracker": {"provider": "stub", "transitions": {"start": "In Progress", "blocked": "Blocked", "done": "Ready for QA"}},
        "source_control": {"provider": "stub", "branch_pattern": "feature/{issue_key}", "commit_template": "{issue_key} {summary}"},
        "workspace": {"root": str(tmp_path)},
        "notify": {"provider": "console", "on": ["delivered", "blocked", "failed"]},
        "policy": {"forbidden_paths": [".github/workflows/**"], **policy},
    }
    return AgentConfig.from_dict(raw, source_path=tmp_path / "agent.yaml")


def build(cfg: AgentConfig, author) -> Orchestrator:
    return Orchestrator(
        cfg,
        author=author,
        reviewer=stubs.StubLlm(role="reviewer"),
        tracker=stubs.StubTracker(),
        scm=stubs.StubSourceControl(cfg.workspace_root()),
        verifier=stubs.StubVerifier(cfg.verify.breakpoints),
        deployer=stubs.StubDeployer(),
        notifier=stubs.ConsoleNotifier(),
    )


class ScriptedLlm:
    name = "scripted"
    supports_images = False

    def __init__(self, responses: list[LlmResponse]):
        self.responses = responses
        self.i = 0

    def complete(self, **kwargs) -> LlmResponse:
        response = self.responses[min(self.i, len(self.responses) - 1)]
        self.i += 1
        return response


def test_happy_path_delivers(tmp_path):
    cfg = make_config(tmp_path)
    result = build(cfg, stubs.StubLlm(role="author")).run("WEB-1")
    assert result.outcome is Outcome.DELIVERED
    assert result.pull_request is not None
    assert "contact.html" in result.files_changed


def test_ambiguous_scope_stops_before_any_code(tmp_path):
    cfg = make_config(tmp_path)
    author = ScriptedLlm([
        LlmResponse(text="Checklist:\n1. Something\n\nOPEN QUESTIONS\n- Which email address receives the form?", usage=Usage(10, 10)),
    ])
    result = build(cfg, author).run("WEB-2")
    assert result.outcome is Outcome.BLOCKED
    assert result.reason is StopReason.AMBIGUOUS_SCOPE
    assert not result.files_changed


def test_forbidden_path_stops_the_run(tmp_path):
    cfg = make_config(tmp_path)
    author = ScriptedLlm([
        LlmResponse(text="plan only", usage=Usage(10, 10)),
        LlmResponse(
            text="editing the workflow",
            tool_calls=[ToolCall("c1", "write_file", {"path": ".github/workflows/deploy.yml", "content": "x"})],
            stop_reason="tool_use",
            usage=Usage(10, 10),
        ),
    ])
    result = build(cfg, author).run("WEB-3")
    assert result.outcome is Outcome.BLOCKED
    assert result.reason is StopReason.FORBIDDEN_PATH


def test_iteration_cap_stops_a_spinning_run(tmp_path):
    cfg = make_config(tmp_path, max_iterations=3)
    author = ScriptedLlm([
        LlmResponse(text="plan only", usage=Usage(10, 10)),
        LlmResponse(
            text="reading again",
            tool_calls=[ToolCall("c1", "read_file", {"path": "index.html"})],
            stop_reason="tool_use",
            usage=Usage(10, 10),
        ),
    ])
    result = build(cfg, author).run("WEB-4")
    assert result.outcome is Outcome.BLOCKED
    assert result.reason is StopReason.BUDGET_EXHAUSTED


def test_diff_size_cap_catches_scope_creep(tmp_path):
    cfg = make_config(tmp_path, max_files_changed=1)
    calls = [ToolCall(f"c{i}", "write_file", {"path": f"page{i}.html", "content": "<p>x</p>"}) for i in range(3)]
    author = ScriptedLlm([
        LlmResponse(text="plan only", usage=Usage(10, 10)),
        LlmResponse(text="writing", tool_calls=calls, stop_reason="tool_use", usage=Usage(10, 10)),
        LlmResponse(text="done", tool_calls=[ToolCall("cf", "finish", {"summary": "s"})], stop_reason="tool_use", usage=Usage(10, 10)),
    ])
    result = build(cfg, author).run("WEB-5")
    assert result.outcome is Outcome.BLOCKED
    assert result.reason is StopReason.DIFF_TOO_LARGE
