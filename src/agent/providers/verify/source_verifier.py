"""Verification that needs no browser: rules read straight out of the HTML.

Kept separate from the Playwright verifier so a project can switch browser
checks off and still keep the cheap ones. No subprocess, no download, no
network — a few regexes over the files that changed.

What this cannot tell you: whether the page renders, whether an asset 404s,
whether it looks right at any width, or whether it is accessible. Those need a
browser.
"""
from __future__ import annotations

import re
from pathlib import Path

from agent.config import AgentConfig
from agent.models import CheckResult, CheckStatus, Ticket

INLINE_STYLE = re.compile(r"<[^>]+\sstyle\s*=", re.I)
ABSOLUTE_PATH = re.compile(r'(?:href|src)\s*=\s*["\']/(?!/)', re.I)
MISSING_ALT = re.compile(r"<img(?![^>]*\balt\s*=)[^>]*>", re.I)
MAX_PAGES = 20


class SourceVerifier:
    def __init__(self, config: AgentConfig):
        self.cfg = config

    def describe(self) -> list[str]:
        return [
            "verifier          source rules only, no browser",
            "checks            inline styles, absolute paths, missing img alt",
            "NOT checked       rendering, console errors, broken assets, layout, axe",
        ]

    def verify(
        self, site_root: str, ticket: Ticket, changed: list[str] | None = None
    ) -> list[CheckResult]:
        root = Path(site_root)
        pages = _pages(root, changed, self.cfg.verify.scope)
        if not pages:
            return [
                CheckResult(
                    "source_rules",
                    CheckStatus.SKIPPED,
                    "this run changed no HTML pages",
                )
            ]

        problems: list[str] = []
        for path in pages:
            html = path.read_text(encoding="utf-8", errors="replace")
            name = path.name

            inline = len(INLINE_STYLE.findall(html))
            if inline:
                problems.append(
                    f"{name}: {inline} inline style attribute(s); styling belongs in the stylesheet"
                )

            absolute = len(ABSOLUTE_PATH.findall(html))
            if absolute:
                problems.append(
                    f"{name}: {absolute} path(s) starting with /; these 404 when the site is "
                    "served from a subpath"
                )

            no_alt = len(MISSING_ALT.findall(html))
            if no_alt:
                problems.append(f"{name}: {no_alt} img tag(s) with no alt attribute")

        scope_note = (
            f"{len(pages)} changed page(s)"
            if self.cfg.verify.scope == "changed"
            else f"all {len(pages)} page(s)"
        )
        return [
            CheckResult(
                "source_rules",
                CheckStatus.FAILED if problems else CheckStatus.PASSED,
                "; ".join(problems[:8]) if problems
                else f"{scope_note}: no inline styles, no absolute paths, all images have alt",
            ),
            CheckResult(
                "browser_checks",
                CheckStatus.SKIPPED,
                "browser verification is off: nothing rendered these pages, so console errors, "
                "broken assets, layout and axe findings are unchecked",
            ),
        ]


def _pages(root: Path, changed: list[str] | None, scope: str) -> list[Path]:
    """The pages this run is answerable for.

    With scope "changed", only the HTML files the run touched. A fault in a page
    the ticket never mentioned is somebody else's ticket.
    """
    if scope == "changed" and changed is not None:
        picked = []
        for name in changed:
            path = root / name
            if path.suffix.lower() == ".html" and path.exists():
                picked.append(path)
        return picked[:MAX_PAGES]
    return sorted(root.glob("*.html"))[:MAX_PAGES]
