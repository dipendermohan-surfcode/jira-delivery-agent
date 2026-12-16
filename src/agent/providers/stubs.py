"""Stub providers so the whole pipeline runs end to end with no API key and no network.

This is the milestone that matters first: if the run works with a scripted model,
swapping in a real one is small. If it does not, no model quality rescues it.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from agent.models import (
    Attachment,
    CheckResult,
    CheckStatus,
    DeployResult,
    LlmResponse,
    PullRequest,
    Ticket,
    ToolCall,
    Usage,
)

DEMO_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Contact us</title>
<link rel="stylesheet" href="styles.css">
</head>
<body>
<main>
  <h1>Contact us</h1>
  <form action="#" method="post">
    <label for="name">Your name</label>
    <input id="name" name="name" type="text" required>
    <label for="email">Email address</label>
    <input id="email" name="email" type="email" required>
    <label for="message">Message</label>
    <textarea id="message" name="message" rows="5" required></textarea>
    <button type="submit">Send message</button>
  </form>
</main>
</body>
</html>
"""


class StubLlm:
    """Plays a fixed script: plan, write a file, finish. Enough to exercise every gate."""

    name = "stub"
    supports_images = True

    def __init__(self, role: str = "author"):
        self.role = role
        self.turn = 0

    def complete(self, *, system: str, messages: list[dict[str, Any]], tools=None, max_tokens=None) -> LlmResponse:
        self.turn += 1
        usage = Usage(input_tokens=900, output_tokens=180)

        if self.role == "reviewer":
            return LlmResponse(
                text="APPROVED\nMeets the acceptance criteria. Markup is semantic and labelled.",
                stop_reason="end_turn",
                usage=usage,
            )

        if tools is None:
            return LlmResponse(
                text=(
                    "Checklist:\n"
                    "1. Add a contact page at contact.html with name, email and message fields.\n"
                    "2. Label every field and keep heading order sane.\n"
                    "3. Style it to match the existing site stylesheet."
                ),
                stop_reason="end_turn",
                usage=usage,
            )

        if self.turn <= 2:
            return LlmResponse(
                text="Writing the contact page.",
                tool_calls=[
                    ToolCall(
                        id=f"call_{self.turn}",
                        name="write_file",
                        arguments={"path": "contact.html", "content": DEMO_PAGE},
                    )
                ],
                stop_reason="tool_use",
                usage=usage,
            )

        return LlmResponse(
            text="Done.",
            tool_calls=[
                ToolCall(
                    id=f"call_{self.turn}",
                    name="finish",
                    arguments={
                        "summary": (
                            "Added contact.html with a labelled name/email/message form, "
                            "reusing styles.css. AC1 and AC2 covered."
                        )
                    },
                )
            ],
            stop_reason="tool_use",
            usage=usage,
        )


class StubTracker:
    def __init__(self, transitions: dict[str, str] | None = None):
        self.transitions_applied: list[str] = []
        self.comments: list[str] = []

    def fetch(self, key: str) -> Ticket:
        return Ticket(
            key=key,
            summary="Add a contact page",
            description="Visitors need a way to get in touch from the site.",
            acceptance_criteria=[
                "A contact page exists with name, email and message fields",
                "Every field has a visible label",
                "The page works at 375px, 768px and 1440px",
            ],
            url=f"https://example.atlassian.net/browse/{key}",
        )

    def attachments(self, key: str) -> list[Attachment]:
        return []

    def search(self, jql: str, limit: int = 20) -> list[str]:
        return []

    def comment(self, key: str, body: str) -> None:
        self.comments.append(body)
        print(f"  [jira:stub] comment on {key}: {body.splitlines()[0][:70]}")

    def transition(self, key: str, state: str) -> None:
        self.transitions_applied.append(state)
        print(f"  [jira:stub] {key} -> {state}")


class StubSourceControl:
    """Creates a throwaway worktree on disk so the tool loop has real files to edit."""

    supports_local_worktree = True

    def __init__(self, root: str | Path):
        self.root = Path(root) / "stub-repo"
        self.branch = ""

    def prepare(self, base_branch: str) -> str:
        if self.root.exists():
            shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "index.html").write_text(
            "<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<title>Home</title></head><body><h1>Home</h1></body></html>\n",
            encoding="utf-8",
        )
        (self.root / "styles.css").write_text("body { font-family: system-ui; }\n", encoding="utf-8")
        return str(self.root)

    def create_branch(self, name: str) -> None:
        self.branch = name
        print(f"  [git:stub] branch {name}")

    def commit_and_push(self, branch: str, message: str, files: list[str]) -> str:
        print(f"  [git:stub] commit '{message}' ({len(files)} files) and push {branch}")
        return "0000000"

    def open_pr(self, branch: str, title: str, body: str) -> PullRequest:
        return PullRequest(number=1, url=f"https://github.example/pull/1 ({branch})", branch=branch)

    def changed_files(self) -> list[str]:
        return []


class StubVerifier:
    def __init__(self, breakpoints: list[int] | None = None):
        self.breakpoints = breakpoints or [375, 768, 1440]

    def describe(self) -> list[str]:
        return ["verifier          stub - nothing renders, every check passes unchecked"]

    def verify(self, site_root: str, ticket: Ticket, changed=None) -> list[CheckResult]:
        entry = Path(site_root) / "contact.html"
        rendered = CheckResult(
            name="renders",
            status=CheckStatus.PASSED if entry.exists() else CheckStatus.FAILED,
            detail="contact.html present" if entry.exists() else "contact.html missing",
        )
        return [
            rendered,
            CheckResult("console_errors", CheckStatus.PASSED, "no console errors"),
            CheckResult(
                "responsive",
                CheckStatus.PASSED,
                f"checked at {', '.join(map(str, self.breakpoints))}px",
            ),
            CheckResult("accessibility", CheckStatus.PASSED, "no critical or serious axe findings"),
            CheckResult("design_match", CheckStatus.SKIPPED, "no design images on the ticket"),
        ]  # stub only: these are fixtures for the tests, never a real verdict


class StubDeployer:
    def deploy(self, branch: str) -> DeployResult:
        return DeployResult(status="skipped", detail="stub deployer", url="")


class ConsoleNotifier:
    def notify(self, summary: str, *, outcome: str, detail: str = "") -> None:
        print(f"\n  NOTIFY [{outcome}] {summary}")
        if detail:
            print(f"         {detail}")
