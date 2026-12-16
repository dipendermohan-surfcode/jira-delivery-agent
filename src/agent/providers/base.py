"""The six provider interfaces. The orchestrator talks only to these."""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from agent.models import (
    Attachment,
    CheckResult,
    DeployResult,
    LlmResponse,
    PullRequest,
    Ticket,
)


@runtime_checkable
class LlmProvider(Protocol):
    """Any model, any vendor. Adapters normalise to LlmResponse."""

    name: str
    supports_images: bool

    def complete(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
    ) -> LlmResponse:
        ...


@runtime_checkable
class IssueTracker(Protocol):
    def fetch(self, key: str) -> Ticket: ...

    def attachments(self, key: str) -> list[Attachment]: ...

    def comment(self, key: str, body: str) -> None: ...

    def transition(self, key: str, state: str) -> None: ...


@runtime_checkable
class SourceControl(Protocol):
    """Two implementations exist: a local git clone, and REST-only.

    Only the local one can be verified before the PR opens, because the checks
    need files on disk. The REST one is kept for repos with no runner.
    """

    supports_local_worktree: bool

    def prepare(self, base_branch: str) -> str:
        """Make a working tree ready at base_branch. Returns its path, or '' if REST-only."""

    def create_branch(self, name: str) -> None: ...

    def commit_and_push(self, branch: str, message: str, files: list[str]) -> str: ...

    def open_pr(self, branch: str, title: str, body: str) -> PullRequest: ...

    def changed_files(self) -> list[str]: ...


@runtime_checkable
class SiteVerifier(Protocol):
    """Renders the site and returns one CheckResult per gate."""

    def verify(
        self, site_root: str, ticket: Ticket, changed: list[str] | None = None
    ) -> list[CheckResult]:
        """`changed` lists the files this run touched, relative to the repo root.

        A run is answerable for what it changed, not for the whole site. Checking
        every page means a pre-existing fault in a file the ticket never
        mentioned fails the run, and the agent then "fixes" work nobody asked
        it to touch.
        """


@runtime_checkable
class Deployer(Protocol):
    def deploy(self, branch: str) -> DeployResult: ...


@runtime_checkable
class Notifier(Protocol):
    def notify(self, summary: str, *, outcome: str, detail: str = "") -> None: ...
