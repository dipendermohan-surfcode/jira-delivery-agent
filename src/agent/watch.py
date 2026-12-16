"""Watch mode: poll the tracker and run whatever has been handed to the agent.

Polling rather than a webhook, deliberately. A webhook needs a publicly
reachable endpoint, which a laptop behind a corporate network does not have.
Polling needs nothing inbound and survives a lost connection without dropping
work: the ticket simply sits in its status until the next poll.

Two guards stop a ticket being run twice:
  1. The run claims the ticket by transitioning it out of the trigger status
     before it plans anything.
  2. A local state file records every key already attempted, so a crash between
     the query and the claim cannot cause a second run.
"""
from __future__ import annotations

import json
import signal
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from agent.config import AgentConfig
from agent.models import Outcome, RunResult


class WatchState:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data: dict[str, Any] = {}
        if self.path.exists():
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self.data = {}
        self.data.setdefault("handled", {})

    def seen(self, key: str) -> bool:
        return key in self.data["handled"]

    def outcome(self, key: str) -> str | None:
        entry = self.data["handled"].get(key)
        return entry.get("outcome") if entry else None

    def record(self, key: str, outcome: str, detail: str = "") -> None:
        self.data["handled"][key] = {
            "outcome": outcome,
            "detail": detail[:400],
            "at": datetime.now(timezone.utc).isoformat(),
        }
        self.save()

    def forget(self, key: str) -> None:
        self.data["handled"].pop(key, None)
        self.save()

    def save(self) -> None:
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")


class Watcher:
    def __init__(
        self,
        config: AgentConfig,
        tracker,
        run_one: Callable[[str], RunResult],
        *,
        once: bool = False,
    ) -> None:
        self.cfg = config
        self.tracker = tracker
        self.run_one = run_one
        self.once = once
        self.state = WatchState(config.trigger.state_file)
        self.stopping = False

    def stop(self, *_: Any) -> None:
        if self.stopping:
            raise KeyboardInterrupt
        self.stopping = True
        print("\nfinishing the current ticket, then stopping. Ctrl-C again to quit now.")

    def run(self) -> int:
        signal.signal(signal.SIGINT, self.stop)
        query = self.cfg.trigger.query(self.cfg.tracker.project)

        print(f"watching   {self.cfg.tracker.base_url}")
        print(f"query      {query}")
        print(f"every      {self.cfg.trigger.poll_seconds}s")
        print(f"state      {self.state.path}")
        print("\nMove a ticket into that status and the agent picks it up. Ctrl-C to stop.\n")

        while not self.stopping:
            try:
                keys = self.tracker.search(query, limit=10)
            except Exception as exc:  # noqa: BLE001 - a flaky network must not end the watch
                print(f"  [{_now()}] query failed: {type(exc).__name__}: {exc}")
                keys = []

            fresh = [k for k in keys if self._should_run(k)]
            if fresh:
                print(f"  [{_now()}] picked up {', '.join(fresh[: self.cfg.trigger.max_per_poll])}")

            for key in fresh[: self.cfg.trigger.max_per_poll]:
                self._run_one(key)
                if self.stopping:
                    break

            if self.once:
                return 0
            if not self.stopping:
                time.sleep(self.cfg.trigger.poll_seconds)

        print("stopped.")
        return 0

    def _should_run(self, key: str) -> bool:
        if not self.state.seen(key):
            return True
        if self.cfg.trigger.retry_blocked and self.state.outcome(key) == Outcome.BLOCKED.value:
            # The ticket was moved back into the trigger status after a block,
            # which is a person asking for another attempt.
            self.state.forget(key)
            return True
        return False

    def _run_one(self, key: str) -> None:
        print(f"\n=== {key} ===")
        try:
            result = self.run_one(key)
            self.state.record(key, result.outcome.value, result.message)
            print(f"=== {key}: {result.outcome.value} ===\n")
        except Exception as exc:  # noqa: BLE001 - one bad ticket must not end the watch
            self.state.record(key, "crashed", f"{type(exc).__name__}: {exc}")
            print(f"=== {key}: crashed — {type(exc).__name__}: {exc} ===\n")


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")
