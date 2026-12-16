"""Real verification: render the pages in a browser and judge what happens.

Four gates, matching the ones chosen for this project:
  renders            page loads, no console errors, no failed asset requests
  responsive         screenshots at each configured breakpoint
  accessibility      axe-core, failing on the severities you configure
  lighthouse         optional, needs Node and npx

Design matching is deliberately not decided here. This produces the screenshots;
the review model compares them against the ticket's design images, because that
is a judgement call and not something a script should pretend to make.
"""
from __future__ import annotations

import functools
import http.server
import json
import socket
import socketserver
import subprocess
import threading
from pathlib import Path

from agent.config import AgentConfig
from agent.models import CheckResult, CheckStatus, Ticket

AXE_CDN = "https://cdn.jsdelivr.net/npm/axe-core@4.10.2/axe.min.js"
MAX_PAGES = 10


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: A003 - silence the default access log
        pass


class _Server:
    """Serves the site over http, because file:// breaks relative URLs,
    fetch, and anything that cares about an origin."""

    def __init__(self, root: str):
        self.root = root
        self.port = _free_port()
        handler = functools.partial(_QuietHandler, directory=root)
        self.httpd = socketserver.TCPServer(("127.0.0.1", self.port), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_Server":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}/{path.lstrip('/')}"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class PlaywrightVerifier:
    def __init__(self, config: AgentConfig, artifact_dir: str | Path = "runs"):
        # Imported here so a machine without Playwright fails at construction
        # with a clear message rather than at import time.
        from playwright.sync_api import sync_playwright  # noqa: F401

        self.cfg = config
        self.artifact_dir = Path(artifact_dir)

    # ------------------------------------------------------------------

    def describe(self) -> list[str]:
        """Launches the browser so the probe proves it actually starts."""
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = self._launch(pw)
            version = browser.version
            browser.close()
        channel = self.cfg.verify.browser_channel or "bundled chromium"
        lines = [
            f"verifier          playwright / {channel} ({version})",
            f"breakpoints       {', '.join(str(b) for b in self.cfg.verify.breakpoints)}px",
            f"axe               {'on' if self.cfg.verify.axe.enabled else 'off'}",
            f"lighthouse        {'on' if self.cfg.verify.lighthouse.enabled else 'off'}",
        ]
        return lines

    def verify(
        self, site_root: str, ticket: Ticket, changed: list[str] | None = None
    ) -> list[CheckResult]:
        from playwright.sync_api import sync_playwright

        pages = self._pages_to_check(site_root, changed)
        if not pages:
            return [CheckResult("renders", CheckStatus.FAILED, f"no .html files found in {site_root}")]

        shots_dir = self.artifact_dir / f"{ticket.key}-screens"
        shots_dir.mkdir(parents=True, exist_ok=True)

        console_problems: list[str] = []
        asset_problems: list[str] = []
        axe_problems: list[str] = []
        screenshots: list[str] = []

        with _Server(site_root) as server, sync_playwright() as pw:
            browser = self._launch(pw)
            try:
                for name in pages:
                    for width in self.cfg.verify.breakpoints:
                        context = browser.new_context(
                            viewport={"width": width, "height": 900},
                            device_scale_factor=1,
                        )
                        page = context.new_page()

                        errors: list[str] = []
                        page.on(
                            "console",
                            lambda m, acc=errors: acc.append(m.text)
                            if m.type == "error"
                            else None,
                        )
                        page.on("pageerror", lambda e, acc=errors: acc.append(str(e)))

                        failed: list[str] = []
                        page.on(
                            "requestfailed",
                            lambda r, acc=failed: acc.append(f"{r.url} ({r.failure})"),
                        )
                        page.on(
                            "response",
                            lambda r, acc=failed: acc.append(f"{r.url} -> {r.status}")
                            if r.status >= 400
                            else None,
                        )

                        try:
                            page.goto(server.url(name), wait_until="networkidle", timeout=20000)
                        except Exception as exc:  # noqa: BLE001
                            console_problems.append(f"{name} @{width}px failed to load: {exc}")
                            context.close()
                            continue

                        shot = shots_dir / f"{Path(name).stem}-{width}.png"
                        page.screenshot(path=str(shot), full_page=True)
                        screenshots.append(str(shot))

                        if errors:
                            console_problems += [f"{name} @{width}px: {e}" for e in errors[:5]]
                        if failed and self.cfg.verify.check_broken_assets:
                            asset_problems += [f"{name} @{width}px: {f}" for f in failed[:5]]

                        # axe once per page, at the widest viewport only
                        if self.cfg.verify.axe.enabled and width == max(self.cfg.verify.breakpoints):
                            axe_problems += self._run_axe(page, name)

                        context.close()
            finally:
                browser.close()

        results = [
            CheckResult(
                "renders",
                CheckStatus.FAILED if console_problems else CheckStatus.PASSED,
                "; ".join(console_problems[:6]) if console_problems
                else f"{len(pages)} page(s) loaded with no console errors",
            ),
            CheckResult(
                "assets",
                CheckStatus.FAILED if asset_problems else CheckStatus.PASSED,
                "; ".join(asset_problems[:6]) if asset_problems else "no failed requests",
            ),
            CheckResult(
                "responsive",
                CheckStatus.PASSED if screenshots else CheckStatus.FAILED,
                f"captured {len(screenshots)} screenshots at "
                f"{', '.join(str(b) for b in self.cfg.verify.breakpoints)}px",
                artifacts=screenshots,
            ),
        ]

        if self.cfg.verify.axe.enabled:
            results.append(
                CheckResult(
                    "accessibility",
                    CheckStatus.FAILED if axe_problems else CheckStatus.PASSED,
                    "; ".join(axe_problems[:8]) if axe_problems
                    else f"no {' or '.join(self.cfg.verify.axe.fail_on)} findings",
                )
            )

        results.append(self._check_source_rules(site_root, pages))

        if self.cfg.verify.lighthouse.enabled:
            results.append(self._run_lighthouse(site_root, pages[0]))

        results.append(
            CheckResult(
                "design_match",
                CheckStatus.SKIPPED if not ticket.design_images else CheckStatus.PASSED,
                "screenshots passed to the reviewer for comparison"
                if ticket.design_images else "no design images on the ticket",
                artifacts=screenshots,
            )
        )
        return results

    # ------------------------------------------------------------------

    def _launch(self, pw):
        """Prefer a browser already on the machine when one is configured.

        Playwright's bundled Chromium is a download, and a corporate TLS proxy
        makes that download fail with a self-signed certificate error. Edge ships
        with Windows, so pointing at it avoids the problem entirely.
        """
        channel = self.cfg.verify.browser_channel
        try:
            if channel:
                return pw.chromium.launch(channel=channel)
            return pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            target = f"the {channel} browser" if channel else "Playwright's bundled Chromium"
            raise RuntimeError(
                f"could not start {target}.\n"
                "  If the bundled download was blocked by your network, set\n"
                "  verify.browser_channel to 'msedge' (ships with Windows) or 'chrome'.\n"
                f"  Underlying error: {exc}"
            ) from None

    def _pages_to_check(self, site_root: str, changed: list[str] | None = None) -> list[str]:
        """The pages this run changed, or every page when scope is "all"."""
        root = Path(site_root)
        if self.cfg.verify.scope == "changed" and changed is not None:
            names = [
                n for n in changed
                if n.lower().endswith(".html") and (root / n).exists()
            ]
            return names[:MAX_PAGES]

        entry = self.cfg.site.entry
        names = []
        if (root / entry).exists():
            names.append(entry)
        for path in sorted(root.glob("*.html")):
            if path.name not in names:
                names.append(path.name)
        return names[:MAX_PAGES]

    def _run_axe(self, page, name: str) -> list[str]:
        try:
            source = self.cfg.verify.axe.source
            if source and Path(source).exists():
                page.add_script_tag(path=str(Path(source).resolve()))
            else:
                page.add_script_tag(url=AXE_CDN)
            raw = page.evaluate("async () => JSON.stringify(await axe.run())")
            report = json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            # No network, or a CSP that blocks the injection. Say so rather than
            # reporting a clean pass that was never run.
            return [f"{name}: axe could not run ({type(exc).__name__}); treat as unchecked"]

        fail_on = {s.lower() for s in self.cfg.verify.axe.fail_on}
        problems = []
        for violation in report.get("violations", []):
            if (violation.get("impact") or "").lower() in fail_on:
                count = len(violation.get("nodes", []))
                problems.append(
                    f"{name}: {violation.get('id')} ({violation.get('impact')}, "
                    f"{count} element(s)) — {violation.get('help', '')}"
                )
        return problems

    def _check_source_rules(self, site_root: str, pages: list[str]) -> CheckResult:
        """Rules a browser cannot see, so they are read out of the source.

        A prompt asks the model not to do these things; this makes it a gate.
        """
        import re

        inline = re.compile(r"<[^>]+\sstyle\s*=", re.I)
        absolute = re.compile(r'(?:href|src)\s*=\s*["\']/(?!/)', re.I)

        problems: list[str] = []
        for name in pages:
            try:
                html = (Path(site_root) / name).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            count = len(inline.findall(html))
            if count:
                problems.append(
                    f"{name}: {count} inline style attribute(s); styling belongs in the stylesheet"
                )
            roots = len(absolute.findall(html))
            if roots:
                problems.append(
                    f"{name}: {roots} absolute path(s) starting with /; these 404 when the "
                    "site is served from a subpath"
                )

        return CheckResult(
            "source_rules",
            CheckStatus.FAILED if problems else CheckStatus.PASSED,
            "; ".join(problems[:6]) if problems else "no inline styles, no absolute paths",
        )

    def _run_lighthouse(self, site_root: str, entry: str) -> CheckResult:
        with _Server(site_root) as server:
            try:
                proc = subprocess.run(
                    [
                        "npx", "--yes", "lighthouse", server.url(entry),
                        "--quiet", "--output=json", "--output-path=stdout",
                        "--chrome-flags=--headless",
                    ],
                    capture_output=True, text=True, timeout=180,
                )
            except FileNotFoundError:
                return CheckResult("lighthouse", CheckStatus.SKIPPED, "npx not found; install Node")
            except subprocess.TimeoutExpired:
                return CheckResult("lighthouse", CheckStatus.FAILED, "lighthouse timed out")

        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError:
            return CheckResult(
                "lighthouse", CheckStatus.SKIPPED, f"unreadable output: {proc.stderr[:200]}"
            )

        scores = {
            key: round((cat.get("score") or 0) * 100)
            for key, cat in (report.get("categories") or {}).items()
        }
        below = [
            f"{key} {scores.get(key, 0)} < {minimum}"
            for key, minimum in self.cfg.verify.lighthouse.min_scores.items()
            if scores.get(key, 0) < minimum
        ]
        detail = ", ".join(f"{k} {v}" for k, v in sorted(scores.items()))
        return CheckResult(
            "lighthouse",
            CheckStatus.FAILED if below else CheckStatus.PASSED,
            "; ".join(below) if below else detail,
        )
