"""Jira Cloud issue tracker (REST v3).

Auth is email + API token over basic auth. Create a token at
https://id.atlassian.com/manage-profile/security/api-tokens
"""
from __future__ import annotations

from typing import Any

from agent import adf
from agent.http import HttpError, basic_auth, get, post
from agent.models import Attachment, Ticket

IMAGE_TYPES = ("image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp")

# Every comment the agent posts carries this prefix, and every comment carrying
# it is filtered out when reading. Without that, a re-run reads back its own
# previous plans and stop messages as if a person had written them, and after a
# few attempts they crowd out the comments that actually matter.
AGENT_MARKER = "[agent]"


class JiraTracker:
    def __init__(
        self,
        base_url: str,
        email: str,
        token: str,
        *,
        acceptance_criteria_field: str | None = None,
        max_attachment_bytes: int = 8_000_000,
    ) -> None:
        self.base = base_url.rstrip("/")
        self.headers = {"Authorization": basic_auth(email, token)}
        self.ac_field = acceptance_criteria_field
        self.max_attachment_bytes = max_attachment_bytes

    # ------------------------------------------------------------------

    def fetch(self, key: str) -> Ticket:
        fields = ["summary", "description", "labels", "comment", "attachment"]
        if self.ac_field:
            fields.append(self.ac_field)
        url = f"{self.base}/rest/api/3/issue/{key}?fields={','.join(fields)}"
        data = get(url, headers=self.headers)
        f = data.get("fields", {})

        description = adf.to_text(f.get("description")).strip()

        criteria: list[str] = []
        if self.ac_field and f.get(self.ac_field):
            criteria = [
                line.strip("-*• ").strip()
                for line in adf.to_text(f[self.ac_field]).splitlines()
                if line.strip()
            ]
        if not criteria:
            criteria = adf.extract_acceptance_criteria(description)

        comments = [
            adf.to_text(c.get("body")).strip()
            for c in (f.get("comment", {}) or {}).get("comments", [])
        ]
        comments = [c for c in comments if not c.lstrip().startswith(AGENT_MARKER)]

        return Ticket(
            key=key,
            summary=f.get("summary", ""),
            description=description,
            acceptance_criteria=criteria,
            labels=f.get("labels", []) or [],
            comments=[c for c in comments if c][-10:],
            url=f"{self.base}/browse/{key}",
        )

    def attachments(self, key: str) -> list[Attachment]:
        """Design images, fetched with the same authenticated session.

        Jira attachment content needs auth, which is why a model cannot be handed
        the URL and left to fetch it itself.
        """
        url = f"{self.base}/rest/api/3/issue/{key}?fields=attachment"
        data = get(url, headers=self.headers)
        out: list[Attachment] = []
        for item in data.get("fields", {}).get("attachment", []) or []:
            media_type = (item.get("mimeType") or "").lower()
            if media_type not in IMAGE_TYPES:
                continue
            if int(item.get("size", 0)) > self.max_attachment_bytes:
                continue
            try:
                blob = get(item["content"], headers=self.headers, raw=True)
            except HttpError:
                continue
            out.append(
                Attachment(filename=item.get("filename", "design"), media_type=media_type, data=blob)
            )
        return out

    def comment(self, key: str, body: str) -> None:
        if not body.lstrip().startswith(AGENT_MARKER):
            body = f"{AGENT_MARKER} {body.lstrip()}"
        post(
            f"{self.base}/rest/api/3/issue/{key}/comment",
            headers=self.headers,
            json_body={"body": adf.from_text(body)},
        )

    def transition(self, key: str, state: str) -> None:
        """Transitions are moved by id, not name, so the name is resolved first.

        An unknown state is a loud failure: a silent no-op would leave the ticket
        sitting in the wrong column with work already done.
        """
        if not state:
            return
        available = self.available_transitions(key)
        match = next((t for t in available if t["name"].lower() == state.lower()), None)
        if match is None:
            names = ", ".join(sorted(t["name"] for t in available)) or "(none available)"
            raise HttpError(
                400,
                f"{self.base}/rest/api/3/issue/{key}/transitions",
                f"no transition named {state!r} from the current status. Available: {names}",
            )
        post(
            f"{self.base}/rest/api/3/issue/{key}/transitions",
            headers=self.headers,
            json_body={"transition": {"id": match["id"]}},
        )

    def available_transitions(self, key: str) -> list[dict[str, Any]]:
        data = get(f"{self.base}/rest/api/3/issue/{key}/transitions", headers=self.headers)
        return [{"id": t["id"], "name": t["name"]} for t in data.get("transitions", [])]

    def search(self, jql: str, limit: int = 20) -> list[str]:
        """Return issue keys matching a JQL query, oldest first."""
        import urllib.parse

        url = (
            f"{self.base}/rest/api/3/search/jql"
            f"?jql={urllib.parse.quote(jql)}&maxResults={limit}&fields=key"
        )
        try:
            data = get(url, headers=self.headers)
        except HttpError as exc:
            if exc.status == 404:
                # Older Jira Cloud sites still serve the previous search path.
                url = (
                    f"{self.base}/rest/api/3/search"
                    f"?jql={urllib.parse.quote(jql)}&maxResults={limit}&fields=key"
                )
                data = get(url, headers=self.headers)
            else:
                raise
        return [issue["key"] for issue in data.get("issues", [])]

    def whoami(self) -> str:
        try:
            data = get(f"{self.base}/rest/api/3/myself", headers=self.headers)
        except HttpError as exc:
            if exc.status == 401:
                raise HttpError(
                    401,
                    exc.url,
                    "Jira rejected the credentials. Check that JIRA_API_TOKEN is an API "
                    "token from id.atlassian.com (Security -> API tokens), not your "
                    "account password, and that JIRA_EMAIL is the exact email on that "
                    "Atlassian account.",
                ) from None
            raise
        return data.get("displayName") or data.get("emailAddress") or "unknown"
