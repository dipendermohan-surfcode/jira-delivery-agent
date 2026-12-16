"""The gates are the point of the orchestrator, so they get tested first.

Run: PYTHONPATH=src python3 -m pytest tests -q
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent.config import AgentConfig
from agent.models import CheckStatus, LlmResponse, Outcome, StopReason, ToolCall, Usage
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


def test_the_model_is_told_to_act_after_planning(tmp_path):
    """The plan turn must be followed by an instruction to use the tools.

    Without it the conversation ends on the model's own plan and the next call
    continues it, so the model restates the plan and nothing is ever written.
    """
    cfg = make_config(tmp_path)
    seen: list[list[dict]] = []

    class Recorder(ScriptedLlm):
        def complete(self, **kwargs):
            seen.append(list(kwargs.get("messages", [])))
            return super().complete(**kwargs)

    author = Recorder([
        LlmResponse(text="Checklist: 1. do the thing", usage=Usage(10, 10)),
        LlmResponse(
            text="writing",
            tool_calls=[ToolCall("c1", "write_file", {"path": "contact.html", "content": "<p>x</p>"})],
            stop_reason="tool_use",
            usage=Usage(10, 10),
        ),
        LlmResponse(
            text="done",
            tool_calls=[ToolCall("c2", "finish", {"summary": "done"})],
            stop_reason="tool_use",
            usage=Usage(10, 10),
        ),
    ])
    build(cfg, author).run("WEB-6")

    # The second call is the first implementation turn; its last message must be
    # a user turn telling the model to act.
    first_impl = seen[1]
    assert first_impl[-1]["role"] == "user"
    assert "Implement it now" in first_impl[-1]["content"]


def test_a_model_that_only_talks_is_nudged_then_stopped(tmp_path):
    cfg = make_config(tmp_path)
    author = ScriptedLlm([
        LlmResponse(text="Checklist: 1. do the thing", usage=Usage(10, 10)),
        LlmResponse(text="Here is the plan again, in prose.", usage=Usage(10, 10)),
    ])
    result = build(cfg, author).run("WEB-7")
    assert result.outcome is Outcome.BLOCKED
    assert result.reason is StopReason.PROVIDER_ERROR
    assert "instead of using the tools" in result.message


def test_an_identical_repeated_call_is_caught_as_a_loop(tmp_path):
    """A model that keeps listing the same folder is stuck, not researching.

    The iteration cap would catch it eventually, but only after spending the
    whole token budget and reporting budget_exhausted, which sends you looking
    at the wrong thing.
    """
    cfg = make_config(tmp_path, max_iterations=50)
    author = ScriptedLlm([
        LlmResponse(text="plan", usage=Usage(10, 10)),
        LlmResponse(
            text="looking around",
            tool_calls=[ToolCall("c1", "list_files", {"path": "."})],
            stop_reason="tool_use",
            usage=Usage(10, 10),
        ),
    ])
    result = build(cfg, author).run("WEB-8")
    assert result.outcome is Outcome.BLOCKED
    assert result.reason is StopReason.STUCK_IN_LOOP
    assert "identical arguments" in result.message
    # and it stops long before the iteration cap
    assert result.usage.total < 200


def test_a_repeat_warning_does_not_stop_a_run_that_recovers(tmp_path):
    """Two identical calls earn a warning; the run continues if the model acts."""
    cfg = make_config(tmp_path)
    look = ToolCall("c1", "list_files", {"path": "."})
    author = ScriptedLlm([
        LlmResponse(text="plan", usage=Usage(10, 10)),
        LlmResponse(text="look", tool_calls=[look], stop_reason="tool_use", usage=Usage(10, 10)),
        LlmResponse(text="look again", tool_calls=[look], stop_reason="tool_use", usage=Usage(10, 10)),
        LlmResponse(
            text="writing",
            tool_calls=[ToolCall("c2", "write_file", {"path": "contact.html", "content": "<p>x</p>"})],
            stop_reason="tool_use",
            usage=Usage(10, 10),
        ),
        LlmResponse(
            text="done",
            tool_calls=[ToolCall("c3", "finish", {"summary": "done"})],
            stop_reason="tool_use",
            usage=Usage(10, 10),
        ),
    ])
    result = build(cfg, author).run("WEB-9")
    assert result.outcome is Outcome.DELIVERED


def _tracker_with_images(images):
    class T(stubs.StubTracker):
        def attachments(self, key):
            return images
    return T()


def _image_run(tmp_path, verifier_factory):
    """Run with a design image attached; return what the author and reviewer saw."""
    from agent.models import Attachment

    png = Attachment("design.png", "image/png", b"\x89PNG-bytes")
    cfg = make_config(tmp_path)
    author_saw, reviewer_saw = [], []

    class Author(stubs.StubLlm):
        supports_images = True
        def complete(self, **kw):
            author_saw.extend(m for m in kw.get("messages", []) if m.get("_images"))
            return super().complete(**kw)

    class Reviewer(stubs.StubLlm):
        supports_images = True
        def complete(self, **kw):
            reviewer_saw.extend(m for m in kw.get("messages", []) if m.get("_images"))
            return super().complete(**kw)

    orch = Orchestrator(
        cfg,
        author=Author(role="author"),
        reviewer=Reviewer(role="reviewer"),
        tracker=_tracker_with_images([png]),
        scm=stubs.StubSourceControl(cfg.workspace_root()),
        verifier=verifier_factory(cfg),
        deployer=stubs.StubDeployer(),
        notifier=stubs.ConsoleNotifier(),
    )
    return orch.run("WEB-10"), author_saw, reviewer_saw


def test_the_author_always_gets_the_design_images(tmp_path):
    result, author_saw, _ = _image_run(
        tmp_path, lambda cfg: stubs.StubVerifier(cfg.verify.breakpoints)
    )
    assert result.outcome is Outcome.DELIVERED
    assert author_saw, "the author model never received the design image"
    assert author_saw[0]["_images"][0].filename == "design.png"


def test_the_reviewer_gets_no_images_when_nothing_was_rendered(tmp_path):
    """A design with no screenshot beside it invites a comparison the reviewer
    cannot make, and it then demands screenshots until the round limit stops
    the run. So send nothing."""
    _, _, reviewer_saw = _image_run(
        tmp_path, lambda cfg: stubs.StubVerifier(cfg.verify.breakpoints)
    )
    assert not reviewer_saw


def test_the_reviewer_gets_design_and_render_together(tmp_path):
    """When screenshots exist, both go: that is the comparison worth making."""
    shot = tmp_path / "terms-1440.png"
    shot.write_bytes(b"\x89PNG-render")

    class Rendering(stubs.StubVerifier):
        def verify(self, site_root, ticket, changed=None):
            from agent.models import CheckResult, CheckStatus
            return [
                CheckResult("responsive", CheckStatus.PASSED, "ok", artifacts=[str(shot)])
            ]

    _, _, reviewer_saw = _image_run(tmp_path, lambda cfg: Rendering())
    assert reviewer_saw
    names = [i.filename for i in reviewer_saw[0]["_images"]]
    assert "design.png" in names and "terms-1440.png" in names


def test_a_ticket_with_no_images_runs_normally(tmp_path):
    """No attachments is not an error: the run proceeds on the written criteria."""
    cfg = make_config(tmp_path)
    result = build(cfg, stubs.StubLlm(role="author")).run("WEB-11")
    assert result.outcome is Outcome.DELIVERED


def test_a_model_without_image_support_still_runs_with_images_attached(tmp_path):
    """The brief says to work from the text instead; nothing fails."""
    from agent.models import Attachment

    png = Attachment("design.png", "image/png", b"\x89PNG")
    cfg = make_config(tmp_path)

    class TextOnly(stubs.StubLlm):
        supports_images = False

    orch = Orchestrator(
        cfg,
        author=TextOnly(role="author"),
        reviewer=TextOnly(role="reviewer"),
        tracker=_tracker_with_images([png]),
        scm=stubs.StubSourceControl(cfg.workspace_root()),
        verifier=stubs.StubVerifier(cfg.verify.breakpoints),
        deployer=stubs.StubDeployer(),
        notifier=stubs.ConsoleNotifier(),
    )
    assert orch.run("WEB-12").outcome is Outcome.DELIVERED


def test_skipped_checks_are_not_shown_to_the_reviewer(tmp_path):
    """A skipped check says nothing about the code. Shown to the reviewer it
    reads as a defect, and the reviewer blocks the run demanding evidence that
    cannot be produced."""
    from agent.models import CheckResult, CheckStatus
    from agent.prompts import review_request
    from agent.models import Ticket

    checks = [
        CheckResult("source_rules", CheckStatus.PASSED, "no inline styles"),
        CheckResult("browser_checks", CheckStatus.SKIPPED,
                    "nothing rendered these pages, so layout and axe are unchecked"),
    ]
    text = review_request(Ticket(key="X", summary="s"), "diff", checks, [375])
    assert "source_rules" in text
    assert "browser_checks" not in text
    assert "unchecked" not in text


def test_the_reviewer_is_told_not_to_block_on_missing_verification(tmp_path):
    from agent.prompts import REVIEWER_SYSTEM

    assert "never grounds for CHANGES" in REVIEWER_SYSTEM


def test_reading_a_file_again_after_editing_it_is_not_a_loop(tmp_path):
    """Read, edit, read again is the correct way to verify an edit. Counting
    the two reads as a repeat stops the model doing the right thing."""
    cfg = make_config(tmp_path)
    read = ToolCall("r", "read_file", {"path": "index.html"})
    author = ScriptedLlm([
        LlmResponse(text="plan", usage=Usage(10, 10)),
        LlmResponse(text="look", tool_calls=[read], stop_reason="tool_use", usage=Usage(10, 10)),
        LlmResponse(
            text="edit",
            tool_calls=[ToolCall("w", "write_file", {"path": "contact.html", "content": "<p>a</p>"})],
            stop_reason="tool_use", usage=Usage(10, 10),
        ),
        LlmResponse(text="look again", tool_calls=[read], stop_reason="tool_use", usage=Usage(10, 10)),
        LlmResponse(
            text="edit again",
            tool_calls=[ToolCall("w2", "write_file", {"path": "contact.html", "content": "<p>b</p>"})],
            stop_reason="tool_use", usage=Usage(10, 10),
        ),
        LlmResponse(text="look once more", tool_calls=[read], stop_reason="tool_use", usage=Usage(10, 10)),
        LlmResponse(
            text="done",
            tool_calls=[ToolCall("f", "finish", {"summary": "done"})],
            stop_reason="tool_use", usage=Usage(10, 10),
        ),
    ])
    result = build(cfg, author).run("WEB-13")
    assert result.outcome is Outcome.DELIVERED, result.message


def test_repeated_reads_with_no_edit_between_still_stop_the_run(tmp_path):
    """The real loop: nothing changes and the same question is asked again."""
    cfg = make_config(tmp_path, max_iterations=50)
    read = ToolCall("r", "read_file", {"path": "index.html"})
    author = ScriptedLlm([
        LlmResponse(text="plan", usage=Usage(10, 10)),
        LlmResponse(text="look", tool_calls=[read], stop_reason="tool_use", usage=Usage(10, 10)),
    ])
    result = build(cfg, author).run("WEB-14")
    assert result.outcome is Outcome.BLOCKED
    assert result.reason is StopReason.STUCK_IN_LOOP


def test_verification_only_covers_what_the_run_changed(tmp_path):
    """A fault in a page this ticket never mentioned is somebody else's ticket."""
    from agent.config import AgentConfig
    from agent.models import Ticket
    from agent.providers.verify.source_verifier import SourceVerifier

    site = tmp_path / "site"
    site.mkdir()
    (site / "untouched.html").write_text(
        '<html><body><p style="color:red">pre-existing problem</p></body></html>',
        encoding="utf-8")
    (site / "new.html").write_text(
        '<html><body><p class="clean">fine</p></body></html>', encoding="utf-8")

    scoped = SourceVerifier(AgentConfig.from_dict({"verify": {"provider": "source"}}))
    results = scoped.verify(str(site), Ticket(key="X", summary="s"), ["new.html"])
    assert results[0].status is CheckStatus.PASSED, results[0].detail

    whole = SourceVerifier(
        AgentConfig.from_dict({"verify": {"provider": "source", "scope": "all"}})
    )
    results = whole.verify(str(site), Ticket(key="X", summary="s"), ["new.html"])
    assert results[0].status is CheckStatus.FAILED
    assert "untouched.html" in results[0].detail


def test_comments_are_presented_as_overriding_the_criteria(tmp_path):
    """A comment written after the criteria is the current instruction."""
    from agent.models import Ticket
    from agent.prompts import AUTHOR_SYSTEM, REVIEWER_SYSTEM, review_request, ticket_brief

    ticket = Ticket(
        key="KAN-6",
        summary="Add a terms page",
        acceptance_criteria=["The Terms link goes after Privacy"],
        comments=["Actually put Terms before Privacy"],
    )

    brief = ticket_brief(ticket)
    assert "Actually put Terms before Privacy" in brief
    assert "the comment is the current instruction" in brief

    # the reviewer sees the comments too, and is told they amend the criteria
    review = review_request(ticket, "diff", [], [375])
    assert "Actually put Terms before Privacy" in review
    assert "as amended by the comments" in REVIEWER_SYSTEM
    assert "override them" in AUTHOR_SYSTEM


def test_the_reviewer_is_told_when_it_has_no_images(tmp_path):
    """Without this the reviewer writes findings about spacing and colour it
    never saw, and the run blocks on fabricated evidence."""
    from agent.models import Ticket
    from agent.prompts import review_request

    with_none = review_request(Ticket(key="X", summary="s"), "diff", [], [375])
    assert "NO IMAGES ARE ATTACHED" in with_none
    assert "fabrication" in with_none

    with_images = review_request(
        Ticket(key="X", summary="s"), "diff", [], [375], ["rendered: a.png"]
    )
    assert "NO IMAGES ARE ATTACHED" not in with_images


def _reviewer_that_never_approves(cfg, author):
    class NeverHappy(stubs.StubLlm):
        def complete(self, **kw):
            return LlmResponse(
                text="CHANGES\n1. The heading colour is wrong.",
                usage=Usage(10, 10),
            )
    return Orchestrator(
        cfg,
        author=author,
        reviewer=NeverHappy(role="reviewer"),
        tracker=stubs.StubTracker(),
        scm=stubs.StubSourceControl(cfg.workspace_root()),
        verifier=stubs.StubVerifier(cfg.verify.breakpoints),
        deployer=stubs.StubDeployer(),
        notifier=stubs.ConsoleNotifier(),
    )


def test_unresolved_findings_still_produce_a_pull_request(tmp_path):
    """The author fixed what it could. Throwing the work away leaves nothing to
    look at, and a person reviews the PR anyway."""
    cfg = make_config(tmp_path)
    result = _reviewer_that_never_approves(cfg, stubs.StubLlm(role="author")).run("WEB-15")
    assert result.outcome is Outcome.DELIVERED
    assert result.pull_request is not None
    assert "heading colour is wrong" in result.unresolved_findings


def test_block_is_still_available_for_unresolved_reviews(tmp_path):
    cfg = make_config(tmp_path, unresolved_review="block")
    result = _reviewer_that_never_approves(cfg, stubs.StubLlm(role="author")).run("WEB-16")
    assert result.outcome is Outcome.BLOCKED
    assert result.reason is StopReason.REVIEW_REJECTED


def test_compaction_keeps_the_newest_read_of_each_file(tmp_path):
    """Trimming the latest read of a file the model is still editing makes it
    guess the markup, and edit_file then fails on a byte-exact mismatch."""
    from agent.orchestrator import _compact_history

    def msg(about, body):
        return {"role": "user", "_tool_results": True,
                "content": [{"call_id": about, "content": body, "_about": about}]}

    msgs = [
        msg("read_file:index.html", "A" * 5000),    # superseded
        msg("read_file:about.html", "B" * 5000),
        msg("read_file:index.html", "C" * 5000),    # newest for index.html
        msg("list_files:", "D" * 5000),
        msg("read_file:styles.css", "E" * 5000),
        msg("read_file:terms.html", "F" * 5000),
        msg("list_files:", "G" * 5000),
    ]
    _compact_history(msgs)
    kept = {m["content"][0]["_about"]: len(m["content"][0]["content"]) for m in msgs
            if not m["content"][0].get("_compacted")}
    assert "read_file:index.html" in kept
    assert "read_file:about.html" in kept
    assert "read_file:styles.css" in kept
    # the superseded read of the same file is the one that goes
    assert sum(1 for m in msgs if m["content"][0].get("_compacted")) == 2
