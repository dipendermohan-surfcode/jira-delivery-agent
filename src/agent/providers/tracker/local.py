"""A ticket in a local text file, for watching the agent work without Jira.

Format: first line is '# <summary>', the rest is the description. Acceptance
criteria are read from an 'Acceptance Criteria' heading, exactly as with Jira.
"""
from __future__ import annotations

from pathlib import Path

from agent import adf
from agent.models import Attachment, Ticket

IMAGE_SUFFIXES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif"}


class LocalTracker:
    def __init__(self, ticket_file: str | Path, images_dir: str | Path | None = None):
        self.path = Path(ticket_file)
        self.images_dir = Path(images_dir) if images_dir else self.path.parent / "designs"

    def fetch(self, key: str) -> Ticket:
        text = self.path.read_text(encoding="utf-8")
        lines = text.splitlines()
        summary = lines[0].lstrip("# ").strip() if lines else key
        description = "\n".join(lines[1:]).strip()
        return Ticket(
            key=key,
            summary=summary,
            description=description,
            acceptance_criteria=adf.extract_acceptance_criteria(description),
            url=str(self.path),
        )

    def attachments(self, key: str) -> list[Attachment]:
        """Any image dropped in designs/ is treated as a design attachment."""
        if not self.images_dir.is_dir():
            return []
        out = []
        for path in sorted(self.images_dir.iterdir()):
            media = IMAGE_SUFFIXES.get(path.suffix.lower())
            if media:
                out.append(Attachment(path.name, media, path.read_bytes()))
        return out

    def comment(self, key: str, body: str) -> None:
        print(f"\n  --- would comment on {key} ---")
        for line in body.splitlines():
            print(f"  | {line}")
        print("  ---")

    def transition(self, key: str, state: str) -> None:
        print(f"  [ticket] {key} -> {state}")
