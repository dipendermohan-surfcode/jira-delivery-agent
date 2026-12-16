"""Deployment by GitHub Actions.

The agent never publishes directly. It pushes a branch and watches the workflow
the repo already owns, so deployment stays under the same review and history as
every other change.
"""
from __future__ import annotations

import time

from agent.http import get
from agent.models import DeployResult

API = "https://api.github.com"


class GitHubPagesDeployer:
    def __init__(
        self,
        owner: str,
        repo: str,
        token: str,
        workflow_file: str = ".github/workflows/deploy.yml",
        wait: bool = True,
        timeout_minutes: int = 10,
        poll_seconds: int = 15,
    ) -> None:
        self.owner = owner
        self.repo = repo
        self.workflow = workflow_file.rsplit("/", 1)[-1]
        self.wait = wait
        self.timeout_minutes = timeout_minutes
        self.poll_seconds = poll_seconds
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def deploy(self, branch: str) -> DeployResult:
        """Workflows fire on push, so this watches rather than triggers."""
        if not self.wait:
            return DeployResult(status="queued", detail=f"{self.workflow} will run on push")

        deadline = time.monotonic() + self.timeout_minutes * 60
        run = None
        while time.monotonic() < deadline:
            run = self._latest_run(branch)
            if run and run.get("status") == "completed":
                conclusion = run.get("conclusion", "unknown")
                return DeployResult(
                    status="success" if conclusion == "success" else "failure",
                    url=run.get("html_url", ""),
                    detail=f"{self.workflow} concluded {conclusion}",
                )
            time.sleep(self.poll_seconds)

        return DeployResult(
            status="failure",
            url=(run or {}).get("html_url", ""),
            detail=f"{self.workflow} did not finish within {self.timeout_minutes} minutes",
        )

    def _latest_run(self, branch: str) -> dict | None:
        data = get(
            f"{API}/repos/{self.owner}/{self.repo}/actions/runs"
            f"?branch={branch}&per_page=1",
            headers=self.headers,
        )
        runs = data.get("workflow_runs", [])
        return runs[0] if runs else None

    def pages_url(self) -> str:
        try:
            return get(
                f"{API}/repos/{self.owner}/{self.repo}/pages", headers=self.headers
            ).get("html_url", "")
        except Exception:  # noqa: BLE001
            return ""
