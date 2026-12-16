"""The run. Owns state and the stop rule, and names no vendor anywhere.

Every run ends in exactly one of: delivered, blocked with a named reason, or failed.
A run that half-finishes and stays quiet is the case this is designed against.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent.budget import RunBudget
from agent.config import AgentConfig
from agent.models import (
    Attachment,
    CheckResult,
    CheckStatus,
    Outcome,
    RunResult,
    StopReason,
    StopRun,
    Ticket,
    ToolCall,
)
from agent.prompts import (
    AUTHOR_SYSTEM,
    REVIEWER_SYSTEM,
    fix_request,
    implement_request,
    nudge_to_act,
    plan_request,
    repeating_warning,
    review_request,
    ticket_brief,
    verify_fix_request,
)
from agent.providers.base import (
    Deployer,
    IssueTracker,
    LlmProvider,
    Notifier,
    SiteVerifier,
    SourceControl,
)
from agent.runlog import RunLog, new_run_id
from agent.tools import TOOL_SCHEMAS, ForbiddenPath, ToolBox, ToolError

# Images are the expensive part of a review call, so they are capped.
MAX_REVIEW_DESIGNS = 3
MAX_REVIEW_IMAGES = 7

# How many times to remind the author model to use its tools before giving up.
MAX_NUDGES = 2

# Tool results are resent on every later call, so the cost of one file read is
# paid once per remaining turn. The newest results are what the model is
# working from; older ones only need to say what happened.
KEEP_FULL_RESULTS = 3
COMPACTED_LENGTH = 160

# An identical tool call repeated this many times is a loop, not research. The
# iteration cap would eventually catch it, but only after spending the whole
# token budget and reporting the wrong reason.
REPEAT_WARN = 3
REPEAT_STOP = 5


class Orchestrator:
    def __init__(
        self,
        config: AgentConfig,
        *,
        author: LlmProvider,
        reviewer: LlmProvider,
        tracker: IssueTracker,
        scm: SourceControl,
        verifier: SiteVerifier,
        deployer: Deployer,
        notifier: Notifier,
    ) -> None:
        self.cfg = config
        self.author = author
        self.reviewer = reviewer
        self.tracker = tracker
        self.scm = scm
        self.verifier = verifier
        self.deployer = deployer
        self.notifier = notifier

    @property
    def _writes(self) -> bool:
        """False in a dry run: do all the work, change nothing outside this machine."""
        return not self.cfg.policy.dry_run

    def _say_skipped(self, what: str, log: RunLog) -> None:
        log.event("dry_run_skipped", action=what)

    # ---------------------------------------------------------------- run

    def run(self, issue_key: str) -> RunResult:
        run_id = new_run_id(issue_key)
        result = RunResult(run_id=run_id, issue_key=issue_key, outcome=Outcome.FAILED)
        budget = RunBudget(
            max_iterations=self.cfg.policy.max_iterations,
            max_runtime_minutes=self.cfg.policy.max_runtime_minutes,
            max_tokens=self.cfg.policy.max_tokens,
        )

        with RunLog(run_id) as log:
            log.event("run_started", issue_key=issue_key, config=str(self.cfg.source_path))
            try:
                self._execute(issue_key, result, budget, log)
            except StopRun as stop:
                result.outcome = stop.outcome
                result.reason = stop.reason
                result.message = stop.message
                log.event("run_stopped", reason=stop.reason.value, message=stop.message)
                self._report_block(issue_key, stop, log)
            except Exception as exc:  # noqa: BLE001 - a crash must still notify
                result.outcome = Outcome.FAILED
                result.reason = StopReason.PROVIDER_ERROR
                result.message = f"{type(exc).__name__}: {exc}"
                log.event("run_crashed", error=result.message)
            finally:
                result.finished_at = datetime.now(timezone.utc)
                result.usage = budget.usage
                log.event(
                    "run_finished",
                    outcome=result.outcome.value,
                    reason=result.reason.value if result.reason else None,
                    budget=budget.describe(),
                )
                self._notify(result)
        return result

    # ------------------------------------------------------------ the steps

    def _execute(self, issue_key: str, result: RunResult, budget: RunBudget, log: RunLog) -> None:
        # 1. Read the ticket.
        ticket = self.tracker.fetch(issue_key)
        ticket.attachments = self.tracker.attachments(issue_key)
        log.event(
            "ticket_read",
            summary=ticket.summary,
            acceptance_criteria=len(ticket.acceptance_criteria),
            images=len(ticket.design_images),
        )

        # 2. Prepare a working tree.
        worktree = self.scm.prepare(self.cfg.scm.base_branch)
        if not self.scm.supports_local_worktree:
            raise StopRun(
                StopReason.PROVIDER_ERROR,
                "this source-control provider has no local worktree, so the site cannot be "
                "built or verified before the PR. Switch to the local-git provider.",
            )
        site_root = str((Path(worktree) / self.cfg.site.root).resolve())
        conventions = self._read_conventions(worktree)
        log.event("worktree_ready", path=worktree, site_root=site_root)

        # Claim the ticket before any thinking happens. A run that blocks at the
        # plan gate would otherwise leave the ticket in its trigger status, and a
        # watcher would pick it up again on the next poll, forever.
        if self._writes:
            self.tracker.transition(
                issue_key, self.cfg.tracker.transitions.get("start", "In Progress")
            )
            log.event("claimed", status=self.cfg.tracker.transitions.get("start"))
        else:
            self._say_skipped("claim the ticket", log)

        toolbox = ToolBox(worktree, self.cfg.policy.forbidden_paths)
        messages: list[dict[str, Any]] = []
        brief = ticket_brief(ticket, conventions, self.cfg.verify.breakpoints)
        messages.append(self._user_message(brief, ticket))

        # 3. GATE: plan and scope.
        self._gate_plan(ticket, messages, budget, log)

        # 4. Branch.
        branch = self.cfg.scm.branch_pattern.format(issue_key=issue_key)
        self.scm.create_branch(branch)
        log.event("branch_created", branch=branch)

        # The plan is agreed; tell it to act. Without this turn the conversation
        # ends on the model's own plan and the next call just continues it.
        messages.append({"role": "user", "content": implement_request()})

        # 5-7. Implement, then verify, with a bounded repair loop.
        checks: list[CheckResult] = []
        for attempt in range(1, self.cfg.policy.max_build_fix_attempts + 1):
            self._implement(messages, toolbox, budget, log)
            self._gate_diff_size(toolbox, log)

            if not self.cfg.policy.gate("verify"):
                log.event("gate_disabled", gate="verify")
                checks = []
                break

            checks = self.verifier.verify(site_root, ticket, sorted(toolbox.touched))
            result.checks = checks
            failed = [c for c in checks if c.failed]
            log.event(
                "verified",
                attempt=attempt,
                passed=len(checks) - len(failed),
                failed=[c.name for c in failed],
            )
            if not failed:
                break
            if attempt == self.cfg.policy.max_build_fix_attempts:
                raise StopRun(
                    StopReason.VERIFY_FAILED,
                    "verification still failing after "
                    f"{attempt} attempts: "
                    + "; ".join(f"{c.name} ({c.detail})" for c in failed),
                )
            messages.append({"role": "user", "content": verify_fix_request(checks)})
            toolbox.finished_summary = None

        # 8. GATE: review by a second model with its own context.
        diff = self._diff(toolbox)
        result.unresolved_findings = self._gate_review(
            ticket, diff, checks, messages, toolbox, budget, log
        )

        # 9. Commit, push, open the PR. Never merge.
        files = sorted(toolbox.touched)
        result.files_changed = files
        message = self.cfg.scm.commit_template.format(issue_key=issue_key, summary=ticket.summary)

        if not self._writes:
            self._say_skipped(f"commit and push {len(files)} file(s) to {branch}", log)
            self._say_skipped("open a pull request", log)
            self._say_skipped("deploy", log)
            self._say_skipped("comment and transition the ticket", log)
            log.event("dry_run_complete", files=files, worktree=worktree)
            result.outcome = Outcome.DELIVERED
            result.message = (
                f"dry run: files written to {worktree} but nothing was pushed "
                "and the ticket was not touched"
            )
            return

        sha = self.scm.commit_and_push(branch, message, files)
        log.event("pushed", branch=branch, sha=sha, files=len(files))

        pr = None
        if self.cfg.scm.open_pr:
            pr = self.scm.open_pr(
                branch,
                message,
                self._pr_body(ticket, toolbox, checks, result.unresolved_findings),
            )
            result.pull_request = pr
            log.event("pr_opened", url=pr.url, number=pr.number)

        # 10. Deploy, transition, done.
        deployment = self.deployer.deploy(branch)
        log.event("deployed", status=deployment.status, url=deployment.url)

        self.tracker.comment(
            issue_key,
            self._ticket_comment(toolbox, checks, pr, deployment, result.unresolved_findings),
        )
        self.tracker.transition(issue_key, self.cfg.tracker.transitions.get("done", "Ready for QA"))
        result.outcome = Outcome.DELIVERED

    # ------------------------------------------------------------- the gates

    def _gate_plan(self, ticket: Ticket, messages: list[dict[str, Any]], budget: RunBudget, log: RunLog) -> None:
        messages.append({"role": "user", "content": plan_request(ticket)})
        response = self.author.complete(
            system=AUTHOR_SYSTEM, messages=messages, max_tokens=self.cfg.llm.max_tokens
        )
        budget.spend(response.usage)
        budget.tick()
        messages.append({"role": "assistant", "content": response.text})
        log.event("plan", text=response.text)

        if self._writes:
            self.tracker.comment(ticket.key, f"Agent plan:\n\n{response.text}")
        else:
            self._say_skipped("comment plan on the ticket", log)

        questions = _open_questions(response.text)
        log.event("ambiguity_check", questions=len(questions))
        if questions and not self.cfg.policy.gate("ambiguity"):
            log.event("gate_disabled", gate="ambiguity", questions=len(questions))
        elif questions:
            if self.cfg.policy.ambiguity == "ask":
                raise StopRun(
                    StopReason.AMBIGUOUS_SCOPE,
                    "the ticket leaves "
                    + (f"{len(questions)} choice(s)" if len(questions) > 1 else "a choice")
                    + " that would have to be invented, so nothing was written. "
                    "Answer on the ticket and run again, or set policy.ambiguity to "
                    "assume_and_record.\n\n" + "\n".join(f"- {q}" for q in questions),
                )
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Proceed on your best reading. State each assumption plainly in your "
                        "finish summary so it is recorded on the ticket."
                    ),
                }
            )
            log.event("ambiguity_assumed", policy="assume_and_record")

    def _gate_diff_size(self, toolbox: ToolBox, log: RunLog) -> None:
        if not self.cfg.policy.gate("diff_size"):
            log.event("gate_disabled", gate="diff_size")
            return
        count = len(toolbox.touched)
        if count > self.cfg.policy.max_files_changed:
            raise StopRun(
                StopReason.DIFF_TOO_LARGE,
                f"{count} files changed, over the cap of {self.cfg.policy.max_files_changed}. "
                "This looks like scope creep.",
            )
        log.event("diff_size_ok", files=count)

    def _gate_review(
        self,
        ticket: Ticket,
        diff: str,
        checks: list[CheckResult],
        messages: list[dict[str, Any]],
        toolbox: ToolBox,
        budget: RunBudget,
        log: RunLog,
    ) -> str:
        """Returns "" when approved, or the outstanding findings when the
        reviewer is still unhappy and policy says to deliver anyway."""
        if not self.cfg.policy.gate("review"):
            log.event("gate_disabled", gate="review")
            return ""

        for round_no in range(1, self.cfg.policy.max_review_rounds + 1):
            images, labels = self._review_images(ticket, checks)
            review_message: dict[str, Any] = {
                "role": "user",
                "content": review_request(
                    ticket, diff, checks, self.cfg.verify.breakpoints, labels
                ),
            }
            if images:
                review_message["_images"] = images

            # A fresh message list every round: the reviewer must never inherit
            # the author's reasoning, or it starts defending the work.
            review = self.reviewer.complete(
                system=REVIEWER_SYSTEM,
                messages=[review_message],
                max_tokens=self.cfg.llm.max_tokens,
            )
            budget.spend(review.usage)
            budget.tick()
            verdict = review.text.strip().splitlines()[0].strip().upper() if review.text.strip() else ""
            log.event("review", round=round_no, verdict=verdict, findings=review.text)

            if verdict.startswith("APPROVED"):
                return ""
            if round_no == self.cfg.policy.max_review_rounds:
                if self.cfg.policy.unresolved_review == "block":
                    raise StopRun(
                        StopReason.REVIEW_REJECTED,
                        f"the reviewer still wants changes after {round_no} rounds:\n"
                        f"{review.text}",
                    )
                # Deliver anyway. The author has had its rounds and fixed what
                # it could; throwing the work away leaves you with nothing to
                # look at, and a human reviews the pull request regardless.
                log.event("review_unresolved", rounds=round_no, findings=review.text)
                return review.text
            messages.append({"role": "user", "content": fix_request(review.text)})
            toolbox.finished_summary = None
            self._implement(messages, toolbox, budget, log)
            diff = self._diff(toolbox)

    # -------------------------------------------------------- the tool loop

    def _implement(
        self, messages: list[dict[str, Any]], toolbox: ToolBox, budget: RunBudget, log: RunLog
    ) -> None:
        """The agent loop proper: call the model, run what it asks for, feed results back."""
        nudges = 0
        repeats: dict[str, int] = {}
        while True:
            budget.tick()
            _compact_history(messages)
            response = self.author.complete(
                system=AUTHOR_SYSTEM,
                messages=messages,
                tools=TOOL_SCHEMAS,
                max_tokens=self.cfg.llm.max_tokens,
            )
            budget.spend(response.usage)
            messages.append(self._assistant_message(response))

            if not response.tool_calls:
                if toolbox.finished_summary:
                    return
                log.event(
                    "author_stopped_without_tools", nudged=nudges, text=response.text[:500]
                )
                if nudges < MAX_NUDGES:
                    # One reminder costs a turn. Failing the run here costs the
                    # whole ticket, and a model that drifts into prose usually
                    # recovers when told plainly to act.
                    nudges += 1
                    messages.append({"role": "user", "content": nudge_to_act()})
                    continue
                raise StopRun(
                    StopReason.PROVIDER_ERROR,
                    "the author model kept replying with text instead of using the tools, "
                    f"after {nudges} reminder(s). Last reply: " + response.text[:400],
                )

            results = []
            for call in response.tool_calls:
                signature = _signature(call, toolbox.generation)
                repeats[signature] = repeats.get(signature, 0) + 1
                seen = repeats[signature]

                if seen >= REPEAT_STOP:
                    log.event("stuck", tool=call.name, repeats=seen)
                    raise StopRun(
                        StopReason.STUCK_IN_LOOP,
                        f"the author model called {call.name} with identical arguments "
                        f"{seen} times without making progress. "
                        + (
                            f"Work was written first: {', '.join(sorted(toolbox.touched))}. "
                            "It is on the branch but was never finished."
                            if toolbox.touched
                            else "Nothing was written."
                        ),
                    )

                if seen >= REPEAT_WARN:
                    log.event("repeat_warning", tool=call.name, repeats=seen)
                    results.append(
                        {
                            "call_id": call.id,
                            "content": repeating_warning(call.name, seen),
                            "is_error": True,
                        }
                    )
                    continue

                results.append(self._run_tool(call, toolbox, log))

            messages.append({"role": "user", "content": results, "_tool_results": True})

            if toolbox.finished_summary:
                log.event("implementation_finished", summary=toolbox.finished_summary)
                return

    def _run_tool(self, call: ToolCall, toolbox: ToolBox, log: RunLog) -> dict[str, Any]:
        try:
            output = toolbox.dispatch(call.name, call.arguments)
            log.event("tool", name=call.name, args=_brief_args(call.arguments), ok=True)
            return {
                "call_id": call.id,
                "content": output,
                "is_error": False,
                "_about": f"{call.name}:{call.arguments.get('path', '')}",
            }
        except ForbiddenPath as exc:
            log.event("tool_forbidden", name=call.name, args=_brief_args(call.arguments))
            raise StopRun(StopReason.FORBIDDEN_PATH, str(exc)) from exc
        except ToolError as exc:
            log.event("tool", name=call.name, args=_brief_args(call.arguments), ok=False, error=str(exc))
            return {"call_id": call.id, "content": str(exc), "is_error": True}

    # ------------------------------------------------------------- helpers

    def _user_message(self, text: str, ticket: Ticket) -> dict[str, Any]:
        """Attach design images when the model can see them."""
        if ticket.design_images and getattr(self.author, "supports_images", False):
            return {
                "role": "user",
                "content": text,
                "_images": [_shrink(i) for i in ticket.design_images],
            }
        if ticket.design_images:
            text += (
                "\n\nNote: design images are attached to the ticket but this model cannot "
                "read images, so work from the written description alone."
            )
        return {"role": "user", "content": text}

    def _assistant_message(self, response) -> dict[str, Any]:
        return {
            "role": "assistant",
            "content": response.text,
            "_tool_calls": response.tool_calls,
        }

    def _review_images(self, ticket: Ticket, checks: list[CheckResult]):
        """Design images from the ticket, then screenshots of what was built.

        This is the comparison a human would make by eye, and the reason image
        input is not optional on the LLM interface.
        """
        if not getattr(self.reviewer, "supports_images", False):
            return [], []

        # Load the screenshots the verifier produced first. Design images are
        # only useful next to these: sending a design with nothing rendered to
        # compare it to makes the reviewer ask for screenshots that cannot
        # exist, and it withholds approval until the round limit stops the run.
        rendered: list[Attachment] = []
        seen: set[str] = set()
        for check in checks:
            for path_str in check.artifacts:
                if path_str in seen:
                    continue
                seen.add(path_str)
                path = Path(path_str)
                try:
                    rendered.append(Attachment(path.name, "image/png", path.read_bytes()))
                except OSError:
                    continue

        if not rendered:
            return [], []

        images: list[Attachment] = []
        labels: list[str] = []
        for design in ticket.design_images[:MAX_REVIEW_DESIGNS]:
            images.append(design)
            labels.append(f"design from the ticket: {design.filename}")
        for shot in rendered[: MAX_REVIEW_IMAGES - len(images)]:
            images.append(shot)
            labels.append(f"rendered: {shot.filename}")

        return images, labels

    def _read_conventions(self, worktree: str) -> str:
        path = Path(worktree) / self.cfg.workspace.conventions_file
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def _diff(self, toolbox: ToolBox) -> str:
        """A real unified diff when the provider can make one; a file list otherwise.

        The reviewer is far better with the diff than with a list of names.
        """
        producer = getattr(self.scm, "diff", None)
        if callable(producer):
            try:
                text = producer()
                if text.strip():
                    return text
            except Exception:  # noqa: BLE001 - fall back rather than fail the run
                pass
        files = self.scm.changed_files() or sorted(toolbox.touched)
        return "\n".join(files) or "(no files changed)"

    def _pr_body(
        self,
        ticket: Ticket,
        toolbox: ToolBox,
        checks: list[CheckResult],
        unresolved: str = "",
    ) -> str:
        lines = [
            f"Delivers {ticket.key}: {ticket.summary}",
            "",
            ticket.url or "",
            "",
            "## What changed",
            toolbox.finished_summary or "(no summary)",
            "",
            "## Verification",
        ]
        for c in checks:
            mark = {"passed": "PASS", "failed": "FAIL", "skipped": "SKIP"}[c.status.value]
            lines.append(f"- {mark} {c.name}. {c.detail}".rstrip())
        if unresolved:
            lines += [
                "",
                "## Review findings not resolved",
                "",
                "The reviewer still wanted these after the agent's repair rounds. "
                "They may be real or may be wrong; judge them yourself.",
                "",
                unresolved,
            ]
        lines += ["", "_Opened by the delivery agent. Not merged automatically._"]
        return "\n".join(lines)

    def _ticket_comment(
        self, toolbox: ToolBox, checks: list[CheckResult], pr, deployment, unresolved: str = ""
    ) -> str:
        lines = ["Agent delivered this ticket.", "", toolbox.finished_summary or ""]
        if pr:
            lines += ["", f"Pull request: {pr.url}"]
        if deployment and deployment.url:
            lines += [f"Preview: {deployment.url}"]
        passed = sum(1 for c in checks if c.status is CheckStatus.PASSED)
        lines += ["", f"Checks passed: {passed}/{len(checks)}"]
        if unresolved:
            lines += ["", "The reviewer still had findings, listed on the pull request."]
        return "\n".join(lines)

    def _report_block(self, issue_key: str, stop: StopRun, log: RunLog) -> None:
        if not self._writes:
            self._say_skipped(f"report '{stop.reason.value}' on the ticket", log)
            return

        """A blocked run with a clear question is a good outcome. A silent one is not."""
        # The comment matters more than the move: a blocked run whose reason
        # never reaches the ticket is the silent failure this design exists to
        # prevent. So they are attempted separately.
        try:
            self.tracker.comment(
                issue_key,
                f"Agent stopped: {stop.reason.value}\n\n{stop.message}",
            )
        except Exception as exc:  # noqa: BLE001
            log.event("block_comment_failed", error=str(exc))

        target = self.cfg.tracker.transitions.get("blocked")
        if target:
            try:
                self.tracker.transition(issue_key, target)
            except Exception as exc:  # noqa: BLE001
                log.event("block_transition_failed", target=target, error=str(exc))

    def _notify(self, result: RunResult) -> None:
        if result.outcome.value not in self.cfg.notify.on:
            return
        try:
            self.notifier.notify(
                result.summary_line(), outcome=result.outcome.value, detail=result.message
            )
        except Exception:  # noqa: BLE001 - never let notification failure mask the result
            pass


def _open_questions(plan: str) -> list[str]:
    """Pull real questions out of a plan, ignoring an empty or 'none' section.

    Matching the heading alone blocked runs where the model had asked nothing,
    which trains people to switch the gate off entirely.
    """
    upper = plan.upper()
    marker = upper.rfind("OPEN QUESTIONS")
    if marker == -1:
        return []

    tail = plan[marker + len("OPEN QUESTIONS"):].lstrip(":").strip()
    if not tail:
        return []
    if tail.split("\n", 1)[0].strip().upper().rstrip(".") in {"NONE", "N/A", "NO", "NOT APPLICABLE"}:
        return []

    questions = []
    for line in tail.splitlines():
        cleaned = line.strip().lstrip("-*• ").strip()
        if cleaned[:3].rstrip(".").isdigit() and ". " in cleaned:
            cleaned = cleaned.split(". ", 1)[1]
        # Check for "none" after stripping the bullet, not before: a model
        # writing "- None" means the same as "None".
        if not cleaned or cleaned.upper().rstrip(".") in {"NONE", "N/A", "NO", "NOT APPLICABLE"}:
            continue
        questions.append(cleaned)
    return questions


MAX_IMAGE_EDGE = 1024


def _shrink(image: Attachment) -> Attachment:
    """Downscale a design image once, before it enters the history.

    The first user message is resent on every call, so each image is paid for
    every turn. A 1440px mockup carries no more layout information than a
    1024px one. Pillow is optional: without it the image goes as it is.
    """
    try:
        import io

        from PIL import Image  # type: ignore
    except ImportError:
        return image

    try:
        with Image.open(io.BytesIO(image.data)) as img:
            if max(img.size) <= MAX_IMAGE_EDGE:
                return image
            ratio = MAX_IMAGE_EDGE / max(img.size)
            resized = img.convert("RGB").resize(
                (max(1, int(img.width * ratio)), max(1, int(img.height * ratio)))
            )
            buffer = io.BytesIO()
            resized.save(buffer, format="PNG", optimize=True)
    except Exception:  # noqa: BLE001 - a bad image must not end the run
        return image

    return Attachment(image.filename, "image/png", buffer.getvalue())


def _compact_history(messages: list[dict[str, Any]]) -> None:
    """Shrink stale tool results, keeping the ones still being worked from.

    The whole history is resent on every call, so a file read costs its tokens
    once per remaining turn. But trimming the latest read of a file the model is
    still editing makes it guess the markup from memory, and edit_file demands a
    byte-exact match, so the edit fails and it reads the file again. Keeping the
    newest result per file costs a little and saves that whole cycle.
    """
    indexes = [i for i, m in enumerate(messages) if m.get("_tool_results")]
    recent = set(indexes[-KEEP_FULL_RESULTS:])
    freshest: set[int] = set()

    # Walk newest first and keep the first result seen for each file.
    seen_about: set[str] = set()
    for i in reversed(indexes):
        for result in messages[i]["content"]:
            about = result.get("_about")
            if about and about not in seen_about:
                seen_about.add(about)
                freshest.add(id(result))

    for i in indexes:
        if i in recent:
            continue
        for result in messages[i]["content"]:
            if id(result) in freshest:
                continue
            body = result.get("content", "")
            if len(body) > COMPACTED_LENGTH and not result.get("_compacted"):
                result["content"] = (
                    body[:COMPACTED_LENGTH]
                    + f"\n...[{len(body)} chars, trimmed from the history. "
                    "Read the file again if you still need it.]"
                )
                result["_compacted"] = True


def _signature(call: ToolCall, generation: int) -> str:
    """Identifies a tool call for loop detection.

    The generation is part of the identity: reading a file, editing it, then
    reading it again is three different questions, and counting the two reads
    as a repeat stops a model doing exactly what it should.
    """
    import json

    try:
        rendered = json.dumps(call.arguments, sort_keys=True)
    except TypeError:
        rendered = str(call.arguments)
    return f"{generation}:{call.name}:{rendered[:500]}"


def _brief_args(args: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in args.items():
        text = str(v)
        out[k] = text if len(text) <= 80 else text[:77] + "..."
    return out
