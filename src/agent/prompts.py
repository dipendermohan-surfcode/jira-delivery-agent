"""Prompt construction. Kept apart from the orchestrator so wording can change
without touching control flow."""
from __future__ import annotations

from agent.models import CheckResult, CheckStatus, Ticket

AUTHOR_SYSTEM = """You are a web developer working on a static website built from plain HTML, CSS and JavaScript.

You are given one ticket. Implement exactly what it asks for and nothing more.

Rules:
- Work only through the tools provided. You cannot run shell commands.
- Read a file before you edit it. Quote old_string byte for byte, indentation included.
- Plain HTML, CSS and JS only. Do not add a framework, a build step or a package manager.
- Follow the repo conventions file if one was supplied.
- Comments on the ticket were written after the acceptance criteria and override them
  where the two disagree. Say in your finish summary which criterion a comment changed
  and what you did instead.
- Never write a style attribute in HTML. Read the stylesheet, reuse a class if one
  fits, otherwise add a class and write its rule in the stylesheet. Inline styles
  fail review.
- Use relative paths for assets and links. An absolute path like /styles.css breaks
  when the site is served from a subpath.
- Write semantic, accessible markup: real landmarks, alt text on images, labels on inputs,
  sensible heading order. Accessibility is a gate this work has to pass.
- Make it responsive at the breakpoints given. Design for small screens first.
- Do not touch files outside what the ticket needs. A large diff fails the run.
- If the ticket is too vague to implement without guessing at something that matters,
  say so plainly in your reply instead of calling tools, and do not call finish.
- When the work is complete, call finish with a summary mapping each acceptance
  criterion to what you did.
"""

REVIEWER_SYSTEM = """You are reviewing another developer's work on a static website before it opens as a pull request.

You see the ticket, the diff, the verification results and, where available, screenshots of
the rendered page at each breakpoint alongside any design images from the ticket. You did
not write this code and you have no stake in defending it.

When screenshots are supplied, judge what you can see, not what the markup claims. A page
can be valid HTML and still be visually wrong.

When none are supplied, you are reviewing code you cannot see rendered. Say nothing about
how it looks. Every finding must quote something that is actually in the diff; if you
cannot point at the line you are objecting to, it is not a finding.

You cannot request anything further. No screenshots, logs, files or clarifications can be
supplied beyond what is in this message, and asking for them only stalls the work. When
screenshots are absent, review the diff and the verification results on their own merits:
the markup tells you what the navigation contains, what the headings are and what text the
page carries, and that is enough to judge most criteria.

Review the code, not the process around it. Missing verification, absent screenshots and
checks that did not run are not defects in this change, and are never grounds for CHANGES.
Only a fault you can point to in the diff is. If a criterion genuinely cannot be judged
from what you have, approve and note that one criterion in a single line.

The acceptance criteria are the starting contract, and comments on the ticket amend it.
Where a comment asks for something different from a criterion, the comment is what was
wanted and the criterion is stale: work that follows the comment is correct, and flagging
it as a deviation is wrong. Where the newest comment contradicts an older one, the newest
wins.

Judge only:
1. Does it satisfy every acceptance criterion, as amended by the comments?
2. Does the rendered result match the design images, where those were supplied?
3. Is the markup accessible and semantic, with no inline style attributes?
4. Is it responsive at the stated breakpoints?
5. Is anything in the diff outside the ticket's scope?

Reply with APPROVED on its own first line if it is ready.
Otherwise reply with CHANGES on its own first line, then a numbered list of specific,
actionable findings. Do not restate what is already correct. Do not suggest improvements
the ticket did not ask for.
"""


def ticket_brief(ticket: Ticket, conventions: str = "", breakpoints: list[int] | None = None) -> str:
    parts = [
        f"Ticket: {ticket.key}",
        f"Summary: {ticket.summary}",
        "",
        "Description:",
        ticket.description or "(none given)",
    ]
    if ticket.acceptance_criteria:
        parts += ["", "Acceptance criteria:"]
        parts += [f"{i}. {ac}" for i, ac in enumerate(ticket.acceptance_criteria, 1)]
    if ticket.comments:
        parts += [
            "",
            "Comments on the ticket, oldest first:",
            "These were written after the acceptance criteria. Where a comment asks for "
            "something different from a criterion, the comment is the current instruction "
            "and the criterion is out of date: follow the comment. Where a comment adds "
            "something the criteria do not cover, do that too. Where the newest comment "
            "contradicts an older one, the newest wins.",
            "",
        ]
        parts += [f"- {c}" for c in ticket.comments[:10]]
    if breakpoints:
        parts += ["", f"Responsive breakpoints to support (px): {', '.join(map(str, breakpoints))}"]
    if conventions:
        parts += ["", "Repo conventions (these override your own preferences):", conventions]
    if ticket.design_images:
        names = ", ".join(a.filename for a in ticket.design_images)
        parts += ["", f"Design images attached to the ticket: {names}. They are included below."]
    return "\n".join(parts)


def plan_request(ticket: Ticket) -> str:
    return (
        "Before writing any code, restate the scope as a checklist of concrete changes.\n"
        "For each acceptance criterion, say what you will build.\n"
        "\n"
        "Then decide whether you can proceed. Raise an open question ONLY where a choice "
        "would change what a reviewer sees and the ticket does not settle it, and where a "
        "sensible default does not exist. Conventional choices you should simply make, "
        "without asking: wording of helper text, spacing, which existing CSS variable to "
        "reuse, where in the nav a link goes, whether a form posts to a placeholder.\n"
        "\n"
        "End your reply with a line reading exactly:\n"
        "  OPEN QUESTIONS: NONE\n"
        "if you can proceed, or:\n"
        "  OPEN QUESTIONS\n"
        "followed by a numbered list, if you genuinely cannot.\n"
        "Do not call tools yet."
    )


def implement_request() -> str:
    """The turn that switches the model from planning to doing.

    Without this the conversation ends on the model's own plan, and the next
    call simply continues it: the model restates the plan instead of acting.
    """
    return (
        "The plan is accepted. Implement it now.\n"
        "\n"
        "Work only through the tools. Read a file before you edit it, and quote "
        "old_string byte for byte. Do not reply with prose or restate the plan: "
        "every turn from here must be a tool call.\n"
        "\n"
        "When every acceptance criterion is satisfied, call finish with a summary "
        "mapping each one to what you did."
    )


def nudge_to_act() -> str:
    return (
        "You replied with text instead of calling a tool. Nothing has changed on "
        "disk yet.\n"
        "\n"
        "Call a tool now: list_files or read_file to look around, write_file or "
        "edit_file to make the change, finish when it is done."
    )


def repeating_warning(name: str, count: int) -> str:
    return (
        f"You have now called {name} with the same arguments {count} times and the "
        "result has not changed. Repeating it will not tell you anything new.\n"
        "\n"
        "If the work is done, call finish. If something is still missing, make the "
        "change with write_file or edit_file. If you are stuck because the ticket "
        "asks for something that is not possible here, say so in a finish summary "
        "and explain what is left."
    )


def review_request(
    ticket: Ticket,
    diff: str,
    checks: list[CheckResult],
    breakpoints: list[int],
    image_labels: list[str] | None = None,
) -> str:
    ran = [c for c in checks if c.status is not CheckStatus.SKIPPED]
    lines = [ticket_brief(ticket, breakpoints=breakpoints), ""]
    if ran:
        lines.append("Automated verification results:")
        for c in ran:
            lines.append(f"- {c.name}: {c.status.value}. {c.detail}".rstrip())
    else:
        lines.append("No automated verification was run for this change.")
    if image_labels:
        lines += ["", "Images attached below, in this order:"]
        lines += [f"{i}. {label}" for i, label in enumerate(image_labels, 1)]
    else:
        # Said explicitly, because a reviewer that expects images will otherwise
        # write findings as though it had seen them.
        lines += [
            "",
            "NO IMAGES ARE ATTACHED TO THIS MESSAGE.",
            "You cannot see the rendered page, the design mockups, or any screenshot.",
            "Do not comment on appearance, colour, spacing, font size, visual match or "
            "how anything looks at any width: you have no evidence about them, and a "
            "finding you cannot point to in the diff is a fabrication.",
            "Judge only what the diff below actually shows: the markup, the text, the "
            "class names and the CSS rules.",
        ]
    lines += ["", "Diff under review:", "", diff]
    return "\n".join(lines)


def fix_request(findings: str) -> str:
    return (
        "The reviewer asked for changes before this can open as a pull request. "
        "Address every finding, then call finish again.\n\n" + findings
    )


def verify_fix_request(checks: list[CheckResult]) -> str:
    failed = [c for c in checks if c.failed]
    lines = ["Verification failed. Fix these, then call finish again.", ""]
    for c in failed:
        lines.append(f"- {c.name}: {c.detail}")
    return "\n".join(lines)
