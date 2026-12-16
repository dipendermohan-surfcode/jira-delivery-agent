"""Atlassian Document Format helpers.

Jira Cloud REST v3 returns descriptions and comments as ADF, a nested JSON tree,
not text. The agent needs plain text going in and valid ADF coming out.
"""
from __future__ import annotations

from typing import Any


def to_text(node: Any) -> str:
    """Flatten an ADF document to readable plain text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node

    if isinstance(node, list):
        return "".join(to_text(n) for n in node)

    if not isinstance(node, dict):
        return str(node)

    kind = node.get("type")
    children = node.get("content", [])

    if kind == "text":
        return node.get("text", "")
    if kind == "hardBreak":
        return "\n"
    if kind in ("paragraph", "heading"):
        prefix = "#" * int(node.get("attrs", {}).get("level", 1)) + " " if kind == "heading" else ""
        return prefix + to_text(children) + "\n\n"
    if kind == "listItem":
        return "- " + to_text(children).strip() + "\n"
    if kind in ("bulletList", "orderedList"):
        return to_text(children) + "\n"
    if kind == "codeBlock":
        return "```\n" + to_text(children) + "\n```\n\n"
    if kind == "mediaSingle" or kind == "mediaGroup":
        return "[image]\n"
    if kind == "inlineCard":
        return node.get("attrs", {}).get("url", "")

    return to_text(children)


def from_text(text: str) -> dict[str, Any]:
    """Build a minimal valid ADF document from plain text."""
    paragraphs = []
    for block in text.split("\n\n"):
        block = block.strip("\n")
        if not block:
            continue
        content: list[dict[str, Any]] = []
        for i, line in enumerate(block.split("\n")):
            if i:
                content.append({"type": "hardBreak"})
            if line:
                content.append({"type": "text", "text": line})
        paragraphs.append({"type": "paragraph", "content": content or [{"type": "text", "text": " "}]})
    if not paragraphs:
        paragraphs = [{"type": "paragraph", "content": [{"type": "text", "text": " "}]}]
    return {"type": "doc", "version": 1, "content": paragraphs}


def extract_acceptance_criteria(description: str) -> list[str]:
    """Pull an acceptance-criteria list out of a free-text description.

    Looks for a heading containing 'acceptance criteria' and takes the list items
    under it. Returns an empty list when there is no such section, which the
    ambiguity gate then treats as thin criteria.
    """
    lines = description.splitlines()
    criteria: list[str] = []
    collecting = False
    for line in lines:
        stripped = line.strip()
        lowered = stripped.lower().strip("#* ").rstrip(":")
        if "acceptance criteria" in lowered:
            collecting = True
            continue
        if collecting:
            if not stripped:
                if criteria:
                    continue
                continue
            if stripped.startswith("#") or (stripped.endswith(":") and not stripped.startswith(("-", "*"))):
                break
            cleaned = stripped.lstrip("-*•").strip()
            cleaned = cleaned.split(". ", 1)[1] if cleaned[:2].rstrip(".").isdigit() and ". " in cleaned else cleaned
            if cleaned:
                criteria.append(cleaned)
    return criteria
