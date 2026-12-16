"""Slack or Teams incoming webhook. One call, no SDK."""
from __future__ import annotations

from agent.http import post


class WebhookNotifier:
    def __init__(self, url: str, flavour: str = "slack"):
        self.url = url
        self.flavour = flavour.lower()

    def notify(self, summary: str, *, outcome: str, detail: str = "") -> None:
        text = f"*{outcome.upper()}* — {summary}"
        if detail:
            text += f"\n{detail}"
        if self.flavour == "teams":
            body = {"text": text.replace("*", "**")}
        else:
            body = {"text": text}
        post(self.url, json_body=body)
