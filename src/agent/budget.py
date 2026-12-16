"""A run is capped in three dimensions. One cap is not enough: a run can sit well
inside its time limit while spending a fortune going in circles."""
from __future__ import annotations

import time
from dataclasses import dataclass

from agent.models import StopReason, StopRun, Usage


@dataclass
class RunBudget:
    max_iterations: int
    max_runtime_minutes: int
    max_tokens: int

    iterations: int = 0
    usage: Usage = None  # type: ignore[assignment]
    started: float = 0.0

    def __post_init__(self) -> None:
        self.usage = Usage()
        self.started = time.monotonic()

    @property
    def elapsed_seconds(self) -> float:
        return time.monotonic() - self.started

    def spend(self, usage: Usage) -> None:
        self.usage = self.usage + usage

    def tick(self) -> None:
        self.iterations += 1
        self.check()

    def check(self) -> None:
        if self.iterations > self.max_iterations:
            raise StopRun(
                StopReason.BUDGET_EXHAUSTED,
                f"hit the iteration cap of {self.max_iterations}",
            )
        if self.elapsed_seconds > self.max_runtime_minutes * 60:
            raise StopRun(
                StopReason.BUDGET_EXHAUSTED,
                f"hit the runtime cap of {self.max_runtime_minutes} minutes",
            )
        if self.usage.total > self.max_tokens:
            raise StopRun(
                StopReason.BUDGET_EXHAUSTED,
                f"hit the token cap of {self.max_tokens:,} (spent {self.usage.total:,})",
            )

    def describe(self) -> str:
        return (
            f"{self.iterations} iterations, {self.elapsed_seconds / 60:.1f} min, "
            f"{self.usage.total:,} tokens"
        )
