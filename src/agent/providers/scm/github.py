"""GitHub source control.

Two implementations behind one interface, as agreed:

  GitHubSourceControl  - a persistent local clone. git does branch/commit/push,
                         REST opens the PR. The only one that can be verified
                         before the PR, because build and test need files on disk.

  GitHubRestSourceControl - no clone, contents pushed through the REST API.
                         Kept for repos with no runner. supports_local_worktree
                         is False, and the orchestrator refuses to use it for a
                         run that has verification gates.

The token never appears in a log line, an exception or the git remote stored on
disk: it is injected per command through an askpass-free credential header.
"""
from __future__ import annotations

import base64
import subprocess
from pathlib import Path

from agent.http import HttpError, basic_auth, get, post, request
from agent.models import PullRequest

API = "https://api.github.com"


class GitError(Exception):
    pass


class GitHubSourceControl:
    supports_local_worktree = True

    def __init__(
        self,
        owner: str,
        repo: str,
        token: str,
        workspace: str | Path,
        base_branch: str = "main",
        author_name: str = "delivery-agent",
        author_email: str = "delivery-agent@users.noreply.github.com",
    ) -> None:
        self.owner = owner
        self.repo = repo
        self.token = token
        self.base_branch = base_branch
        self.root = Path(workspace) / repo
        self.author_name = author_name
        self.author_email = author_email
        self.branch = ""
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    # -------------------------------------------------------------- git

    def _git(self, *args: str, check: bool = True) -> str:
        """Run git with the token supplied through a header, never in the URL.

        Storing the token in the remote URL writes it into .git/config, where it
        outlives the run. The extraheader form keeps it to this process.
        """
        auth = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
        cmd = [
            "git",
            "-c", f"http.extraheader=Authorization: Basic {auth}",
            "-c", f"user.name={self.author_name}",
            "-c", f"user.email={self.author_email}",
            *args,
        ]
        proc = subprocess.run(
            cmd, cwd=str(self.root) if self.root.exists() else None,
            capture_output=True, text=True,
        )
        if check and proc.returncode != 0:
            # Scrub in case git echoed the header back in an error.
            stderr = proc.stderr.replace(auth, "***").replace(self.token, "***")
            raise GitError(f"git {' '.join(args[:2])} failed: {stderr.strip()[:600]}")
        return proc.stdout.strip()

    def prepare(self, base_branch: str) -> str:
        """Clone once, reuse forever. A warm clone is most of the speed."""
        base_branch = base_branch or self.base_branch
        self.root.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://github.com/{self.owner}/{self.repo}.git"

        if not (self.root / ".git").exists():
            self.root.mkdir(parents=True, exist_ok=True)
            self._git("init", "-q")
            self._git("remote", "add", "origin", url)

        try:
            self._git("fetch", "--depth", "50", "origin", base_branch)
        except GitError as exc:
            # A repo with no commits, or a default branch by another name, both
            # land here. Say which, instead of leaving a raw git error.
            raise GitError(
                f"could not fetch '{base_branch}' from {self.owner}/{self.repo}. "
                "Either the repository has no commits yet, or its default branch has "
                "another name — push an initial commit, or set source_control.base_branch "
                f"to the real default. Underlying error: {exc}"
            ) from None

        self._git("checkout", "-B", base_branch, "FETCH_HEAD")
        self._git("reset", "--hard", "FETCH_HEAD")
        self._git("clean", "-fd")
        return str(self.root)

    def create_branch(self, name: str) -> None:
        self.branch = name
        self._git("checkout", "-B", name)

    def commit_and_push(self, branch: str, message: str, files: list[str]) -> str:
        if files:
            self._git("add", "--", *files)
        else:
            # No named files means the run has nothing to show for itself.
            # `git add -A` here would sweep in anything else sitting in the
            # worktree, so refuse instead.
            raise GitError(
                "no files were reported as changed, so there is nothing to commit"
            )

        status = self._git("status", "--porcelain")
        if not status:
            raise GitError(
                "nothing to commit: the files were written but their content is identical "
                "to what is already on the branch"
            )

        self._git("commit", "-m", message)

        # Fetch the remote branch first, if it exists. --force-with-lease
        # compares against refs/remotes/origin/<branch>, and without that ref
        # git refuses the push with "stale info" on any re-run of a ticket.
        self._git("fetch", "origin", branch, check=False)
        self._git("push", "--force-with-lease", "origin", f"HEAD:refs/heads/{branch}")
        return self._git("rev-parse", "HEAD")

    def changed_files(self) -> list[str]:
        out = self._git("diff", "--name-only", f"origin/{self.base_branch}...HEAD", check=False)
        return [line.strip() for line in out.splitlines() if line.strip()]

    def diff(self, max_chars: int = 60_000) -> str:
        out = self._git("diff", f"origin/{self.base_branch}...HEAD", check=False)
        if len(out) > max_chars:
            return out[:max_chars] + f"\n...[diff truncated, {len(out)} chars total]"
        return out

    # ------------------------------------------------------------- REST

    def open_pr(self, branch: str, title: str, body: str) -> PullRequest:
        """Open a PR, or return the one already open for this branch.

        Re-running a ticket is normal: the push updates the branch, and GitHub
        answers 422 because a pull request for it already exists. That is not a
        failure — the work is pushed and the PR is there.
        """
        try:
            data = post(
                f"{API}/repos/{self.owner}/{self.repo}/pulls",
                headers=self.headers,
                json_body={
                    "title": title,
                    "head": branch,
                    "base": self.base_branch,
                    "body": body,
                    "maintainer_can_modify": True,
                },
            )
        except HttpError as exc:
            if exc.status != 422:
                raise
            existing = self.find_open_pr(branch)
            if existing is None:
                raise
            return existing
        return PullRequest(number=data["number"], url=data["html_url"], branch=branch)

    def find_open_pr(self, branch: str) -> PullRequest | None:
        try:
            found = get(
                f"{API}/repos/{self.owner}/{self.repo}/pulls"
                f"?head={self.owner}:{branch}&state=open",
                headers=self.headers,
            )
        except HttpError:
            return None
        if not found:
            return None
        pr = found[0]
        return PullRequest(number=pr["number"], url=pr["html_url"], branch=branch)

    def whoami(self) -> str:
        return get(f"{API}/user", headers=self.headers).get("login", "unknown")

    def default_branch(self) -> str:
        return get(f"{API}/repos/{self.owner}/{self.repo}", headers=self.headers).get(
            "default_branch", ""
        )


class GitHubRestSourceControl:
    """No working tree. Cannot be verified before the PR, by construction."""

    supports_local_worktree = False

    def __init__(self, owner: str, repo: str, token: str, base_branch: str = "main", **_: object):
        self.owner = owner
        self.repo = repo
        self.base_branch = base_branch
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        self.branch = ""

    def prepare(self, base_branch: str) -> str:
        self.base_branch = base_branch or self.base_branch
        return ""

    def create_branch(self, name: str) -> None:
        ref = get(
            f"{API}/repos/{self.owner}/{self.repo}/git/ref/heads/{self.base_branch}",
            headers=self.headers,
        )
        post(
            f"{API}/repos/{self.owner}/{self.repo}/git/refs",
            headers=self.headers,
            json_body={"ref": f"refs/heads/{name}", "sha": ref["object"]["sha"]},
        )
        self.branch = name

    def put_file(self, path: str, content: str, message: str, branch: str) -> None:
        existing_sha = None
        try:
            existing = get(
                f"{API}/repos/{self.owner}/{self.repo}/contents/{path}?ref={branch}",
                headers=self.headers,
            )
            existing_sha = existing.get("sha")
        except Exception:  # noqa: BLE001 - absent file is the normal case
            pass
        payload = {
            "message": message,
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
            "branch": branch,
        }
        if existing_sha:
            payload["sha"] = existing_sha
        request(
            "PUT",
            f"{API}/repos/{self.owner}/{self.repo}/contents/{path}",
            headers=self.headers,
            json_body=payload,
        )

    def commit_and_push(self, branch: str, message: str, files: list[str]) -> str:
        raise NotImplementedError(
            "the REST provider writes files one at a time through put_file; "
            "it has no local tree to commit"
        )

    def open_pr(self, branch: str, title: str, body: str) -> PullRequest:
        data = post(
            f"{API}/repos/{self.owner}/{self.repo}/pulls",
            headers=self.headers,
            json_body={"title": title, "head": branch, "base": self.base_branch, "body": body},
        )
        return PullRequest(number=data["number"], url=data["html_url"], branch=branch)

    def changed_files(self) -> list[str]:
        return []
