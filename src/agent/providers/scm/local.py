"""A plain folder standing in for a repo. No git, no remote, no PR.

For watching a run end to end when the point is the model's output, not the
plumbing around it.
"""
from __future__ import annotations

from pathlib import Path

from agent.models import PullRequest


class LocalSourceControl:
    supports_local_worktree = True

    def __init__(self, path: str | Path):
        self.root = Path(path)
        self.branch = ""

    def prepare(self, base_branch: str) -> str:
        self.root.mkdir(parents=True, exist_ok=True)
        return str(self.root)

    def create_branch(self, name: str) -> None:
        self.branch = name
        print(f"  [local] working in {self.root}")

    def commit_and_push(self, branch: str, message: str, files: list[str]) -> str:
        print(f"  [local] would commit: {message}")
        for f in files:
            print(f"          {f}")
        return "local"

    def open_pr(self, branch: str, title: str, body: str) -> PullRequest:
        return PullRequest(number=0, url=str(self.root), branch=branch)

    def changed_files(self) -> list[str]:
        return []
