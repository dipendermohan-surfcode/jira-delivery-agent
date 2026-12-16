"""Failure cases around the push. These are the ones that bite on a re-run."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent.http import HttpError
from agent.providers.scm import github as gh


def _provider(tmp_path):
    return gh.GitHubSourceControl(
        owner="acme", repo="site", token="t", workspace=tmp_path, base_branch="main"
    )


def test_an_existing_pr_is_reused_not_an_error(tmp_path, monkeypatch=None):
    """GitHub answers 422 when a PR for the branch is already open. The work is
    pushed and the PR exists, so that is a success, not a failed run."""
    p = _provider(tmp_path)

    def fake_post(url, **kw):
        raise HttpError(422, url, "A pull request already exists for acme:feature/KAN-6.")

    def fake_get(url, **kw):
        assert "head=acme:feature/KAN-6" in url
        return [{"number": 7, "html_url": "https://github.com/acme/site/pull/7"}]

    gh.post, gh.get = fake_post, fake_get
    try:
        pr = p.open_pr("feature/KAN-6", "title", "body")
    finally:
        gh.post, gh.get = _real_post, _real_get
    assert pr.number == 7 and pr.branch == "feature/KAN-6"


def test_a_422_with_no_matching_pr_still_raises(tmp_path):
    p = _provider(tmp_path)

    def fake_post(url, **kw):
        raise HttpError(422, url, "Validation failed: base is invalid")

    gh.post, gh.get = fake_post, lambda url, **kw: []
    try:
        p.open_pr("feature/KAN-6", "t", "b")
    except HttpError as exc:
        assert exc.status == 422
    else:
        raise AssertionError("a 422 that is not a duplicate PR must still raise")
    finally:
        gh.post, gh.get = _real_post, _real_get


def test_no_reported_files_refuses_rather_than_adding_everything(tmp_path):
    """`git add -A` would sweep in whatever else is in the worktree."""
    p = _provider(tmp_path)
    try:
        p.commit_and_push("feature/X", "msg", [])
    except gh.GitError as exc:
        assert "nothing to commit" in str(exc)
    else:
        raise AssertionError("an empty file list must not commit")


def test_push_fetches_the_branch_before_leasing(tmp_path):
    """--force-with-lease needs refs/remotes/origin/<branch> or it refuses with
    'stale info' on every re-run."""
    p = _provider(tmp_path)
    calls = []

    def fake_git(*args, check=True):
        calls.append(args)
        if args[:2] == ("status", "--porcelain"):
            return " M index.html"
        return ""

    p._git = fake_git
    p.commit_and_push("feature/KAN-6", "msg", ["index.html"])

    fetch = [c for c in calls if c[0] == "fetch"]
    push = [c for c in calls if c[0] == "push"]
    assert fetch and fetch[0][1:3] == ("origin", "feature/KAN-6")
    assert push and calls.index(fetch[0]) < calls.index(push[0])


_real_post, _real_get = gh.post, gh.get


def test_the_agent_does_not_read_back_its_own_comments():
    """A re-run must not treat its own previous plan as input from a person."""
    from agent import adf
    from agent.providers.tracker import jira as jira_mod

    posted = {}

    def fake_post(url, **kw):
        posted["body"] = adf.to_text(kw["json_body"]["body"]).strip()

    def fake_get(url, **kw):
        return {
            "fields": {
                "summary": "s",
                "description": None,
                "labels": [],
                "comment": {
                    "comments": [
                        {"body": {"type": "doc", "content": [
                            {"type": "paragraph", "content": [
                                {"type": "text", "text": "[agent] Agent plan: do the thing"}]}]}},
                        {"body": {"type": "doc", "content": [
                            {"type": "paragraph", "content": [
                                {"type": "text", "text": "Use the blue from the header, not navy"}]}]}},
                    ]
                },
                "attachment": [],
            }
        }

    real_post, real_get = jira_mod.post, jira_mod.get
    jira_mod.post, jira_mod.get = fake_post, fake_get
    try:
        tracker = jira_mod.JiraTracker("https://x.atlassian.net", "e@x", "tok")
        ticket = tracker.fetch("KAN-6")
        tracker.comment("KAN-6", "Agent plan: something")
    finally:
        jira_mod.post, jira_mod.get = real_post, real_get

    assert ticket.comments == ["Use the blue from the header, not navy"]
    assert posted["body"].startswith("[agent]")
