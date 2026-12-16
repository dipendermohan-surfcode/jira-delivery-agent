"""Domain types. No vendor names appear anywhere in this module."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


# --------------------------------------------------------------------------
# Issue tracker
# --------------------------------------------------------------------------

@dataclass
class Attachment:
    filename: str
    media_type: str
    data: bytes

    @property
    def is_image(self) -> bool:
        return self.media_type.startswith("image/")


@dataclass
class Ticket:
    key: str
    summary: str
    description: str = ""
    acceptance_criteria: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    url: str = ""

    @property
    def design_images(self) -> list[Attachment]:
        return [a for a in self.attachments if a.is_image]


# --------------------------------------------------------------------------
# LLM
# --------------------------------------------------------------------------

@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
        )


@dataclass
class LlmResponse:
    """Vendor-neutral shape every LLM adapter must return."""
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = "end_turn"   # end_turn | tool_use | max_tokens | refusal
    usage: Usage = field(default_factory=Usage)
    raw: Any = None                 # the vendor response, for the run log only


# --------------------------------------------------------------------------
# Verification
# --------------------------------------------------------------------------

class CheckStatus(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class CheckResult:
    name: str
    status: CheckStatus
    detail: str = ""
    artifacts: list[str] = field(default_factory=list)   # paths to screenshots, reports

    @property
    def failed(self) -> bool:
        return self.status is CheckStatus.FAILED


# --------------------------------------------------------------------------
# Source control
# --------------------------------------------------------------------------

@dataclass
class PullRequest:
    number: int
    url: str
    branch: str


@dataclass
class DeployResult:
    status: str          # queued | success | failure | skipped
    url: str = ""
    detail: str = ""


# --------------------------------------------------------------------------
# Run
# --------------------------------------------------------------------------

class Outcome(str, Enum):
    DELIVERED = "delivered"
    BLOCKED = "blocked"
    FAILED = "failed"
    REVERTED = "reverted"


class StopReason(str, Enum):
    AMBIGUOUS_SCOPE = "ambiguous_scope"
    FORBIDDEN_PATH = "forbidden_path"
    BUILD_FAILED = "build_failed"
    VERIFY_FAILED = "verify_failed"
    REVIEW_REJECTED = "review_rejected"
    DIFF_TOO_LARGE = "diff_too_large"
    BUDGET_EXHAUSTED = "budget_exhausted"
    STUCK_IN_LOOP = "stuck_in_loop"
    PROVIDER_ERROR = "provider_error"


class StopRun(Exception):
    """Raised to end a run cleanly with a named reason. Never swallowed silently."""

    def __init__(self, reason: StopReason, message: str, outcome: Outcome = Outcome.BLOCKED):
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.outcome = outcome


@dataclass
class RunResult:
    run_id: str
    issue_key: str
    outcome: Outcome
    reason: Optional[StopReason] = None
    message: str = ""
    pull_request: Optional[PullRequest] = None
    checks: list[CheckResult] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    finished_at: Optional[datetime] = None
    files_changed: list[str] = field(default_factory=list)
    unresolved_findings: str = ""

    @property
    def duration_seconds(self) -> float:
        end = self.finished_at or datetime.now(timezone.utc)
        return (end - self.started_at).total_seconds()

    def summary_line(self) -> str:
        bits = [f"{self.issue_key} {self.outcome.value}"]
        if self.reason:
            bits.append(f"({self.reason.value})")
        if self.pull_request:
            bits.append(self.pull_request.url)
        return " ".join(bits)
