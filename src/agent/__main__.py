"""CLI entry point.

    python -m agent run WEB-123
    python -m agent check
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from agent.config import AgentConfig, ConfigError
from agent.orchestrator import Orchestrator
from agent.providers.registry import build_all
from agent.watch import Watcher

DEFAULT_CONFIG = "config/agent.yaml"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent", description="Autonomous Jira delivery agent")
    parser.add_argument("--config", default=DEFAULT_CONFIG, help=f"config file (default {DEFAULT_CONFIG})")
    sub = parser.add_subparsers(dest="command", required=True)

    run_cmd = sub.add_parser("run", help="deliver one ticket")
    run_cmd.add_argument("issue_key", help="e.g. WEB-123")
    run_cmd.add_argument("--config", dest="config_after", default=None)
    run_cmd.add_argument(
        "--dry-run", action="store_true",
        help="do everything locally, but push nothing and touch no ticket",
    )
    run_cmd.add_argument(
        "--ambiguity", choices=["ask", "assume_and_record"], default=None,
        help="override policy.ambiguity for this run",
    )
    run_cmd.add_argument(
        "--skip", action="append", default=[], metavar="GATE",
        choices=["ambiguity", "diff_size", "verify", "review", "all"],
        help="turn a gate off for this run. Repeatable. 'all' turns off every gate.",
    )
    run_cmd.add_argument(
        "--no-pr", action="store_true", help="push the branch but do not open a pull request",
    )

    sub.add_parser("check", help="load config, build providers, report what is wired")

    sub.add_parser(
        "selftest", help="run every offline test. No credentials, no network, no pytest."
    )

    sub.add_parser(
        "demo",
        help="watch a real model build a real page in a local folder. "
             "Needs only an LLM key: no Jira, no GitHub.",
    )

    watch_cmd = sub.add_parser(
        "watch",
        help="poll Jira and run every ticket handed to the agent, until stopped",
    )
    watch_cmd.add_argument("--config", dest="config_after", default=None)
    watch_cmd.add_argument(
        "--once", action="store_true", help="check once and exit, instead of looping"
    )
    watch_cmd.add_argument(
        "--dry-run", action="store_true", help="run each ticket without pushing or ticketing"
    )
    watch_cmd.add_argument(
        "--ambiguity", choices=["ask", "assume_and_record"], default=None
    )
    watch_cmd.add_argument(
        "--skip", action="append", default=[], metavar="GATE",
        choices=["ambiguity", "diff_size", "verify", "review", "all"],
    )
    watch_cmd.add_argument("--no-pr", action="store_true")

    probe_cmd = sub.add_parser(
        "probe", help="call Jira and GitHub for real and report what came back"
    )
    probe_cmd.add_argument(
        "issue_key", nargs="?", help="optional ticket to read, e.g. KAN-1"
    )
    probe_cmd.add_argument("--config", dest="config_after", default=None)

    args = parser.parse_args(argv)
    if getattr(args, "config_after", None):
        args.config = args.config_after

    if args.command == "selftest":
        return _selftest()

    if args.command == "demo":
        _load_dotenv()
        return _demo()

    try:
        config = AgentConfig.load(args.config)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    _load_dotenv()

    if args.command in ("run", "watch"):
        _apply_overrides(config, args)
        if config.policy.dry_run:
            print("DRY RUN - files are written locally; nothing is pushed or ticketed.\n")
        off = [g for g in config.policy.GATE_NAMES if not config.policy.gate(g)]
        if off:
            print(f"GATES OFF - {', '.join(off)}. These checks will not run.\n")

    try:
        providers = build_all(config)
    except ConfigError as exc:
        print(f"provider error: {exc}", file=sys.stderr)
        return 2

    if args.command == "check":
        print(f"config    {Path(args.config).resolve()}")
        for role, provider in providers.items():
            print(f"{role:<10} {type(provider).__name__}")
        print(f"workspace {config.workspace_root()}")
        print(f"policy    {config.policy.max_files_changed} files, "
              f"{config.policy.max_runtime_minutes} min, "
              f"{config.policy.max_tokens:,} tokens, ambiguity={config.policy.ambiguity}")
        return 0

    if args.command == "probe":
        return _probe(config, providers, getattr(args, "issue_key", None))

    orchestrator = Orchestrator(config, **providers)

    if args.command == "watch":
        return Watcher(
            config,
            providers["tracker"],
            orchestrator.run,
            once=args.once,
        ).run()

    result = orchestrator.run(args.issue_key)

    print()
    print(f"outcome   {result.outcome.value}")
    if result.reason:
        print(f"reason    {result.reason.value}")
    if result.message:
        print(f"detail    {result.message}")
    if result.pull_request:
        print(f"pr        {result.pull_request.url}")
    print(f"files     {len(result.files_changed)}")
    print(f"tokens    {result.usage.total:,}")
    print(f"duration  {result.duration_seconds:.1f}s")
    print(f"log       runs/{result.run_id}/events.jsonl")

    return 0 if result.outcome.value == "delivered" else 1


def _demo() -> int:
    """Run the whole pipeline against a local folder with the configured model.

    Everything external is removed: the ticket is a text file, the repo is a
    folder, nothing is pushed. What is left is the part worth watching, which is
    the model reading files, editing them, and being made to justify the result.
    """
    import shutil

    root = Path(__file__).resolve().parents[2]
    demo = root / "demo"
    site = root / "workspace" / "demo-site"
    starter = root / "samples" / "starter-site"

    demo.mkdir(exist_ok=True)
    (demo / "designs").mkdir(exist_ok=True)

    ticket_file = demo / "ticket.md"
    if not ticket_file.exists():
        ticket_file.write_text(DEMO_TICKET, encoding="utf-8")

    # Fresh copy of the starter site every time, so a run always starts clean.
    # rmtree on the directory itself is unreliable across mounted and
    # Windows filesystems, so clear the contents and copy over the top.
    if site.exists():
        for child in site.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    child.unlink()
                except OSError:
                    pass
    site.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        starter, site, ignore=shutil.ignore_patterns(".github"), dirs_exist_ok=True
    )

    print(f"ticket    {ticket_file}")
    print(f"site      {site}")
    print(f"designs   drop a .png in {demo / 'designs'} to test image input")
    print()

    base = AgentConfig.load(root / "config" / "agent.yaml")
    raw = {
        "llm": {
            "provider": base.llm.provider,
            "model": base.llm.model,
            "max_tokens": base.llm.max_tokens,
            "temperature": base.llm.temperature,
            "api_key_ref": base.llm.api_key_ref,
            "endpoint": base.llm.endpoint,
            "api_version": base.llm.api_version,
            "review": {
                "provider": base.llm.provider,
                "model": base.llm.model,
                "api_key_ref": base.llm.api_key_ref,
                "endpoint": base.llm.endpoint,
                "api_version": base.llm.api_version,
            },
        },
        "issue_tracker": {"provider": "local", "base_url": str(ticket_file)},
        "source_control": {"provider": "local", "branch_pattern": "feature/{issue_key}"},
        "workspace": {"root": str(root / "workspace"), "conventions_file": ".agent/conventions.md"},
        # Carry the real verify settings through, or the demo would ignore
        # browser_channel and try a download the network may block.
        "verify": {
            "provider": base.verify.provider,
            "required": base.verify.required,
            "browser_channel": base.verify.browser_channel,
            "breakpoints": base.verify.breakpoints,
            "fail_on_console_errors": base.verify.fail_on_console_errors,
            "check_broken_assets": base.verify.check_broken_assets,
            "axe": {
                "enabled": base.verify.axe.enabled,
                "fail_on": base.verify.axe.fail_on,
                "source": base.verify.axe.source,
            },
            "lighthouse": {
                "enabled": base.verify.lighthouse.enabled,
                "min_scores": base.verify.lighthouse.min_scores,
            },
            "design_match": {"enabled": base.verify.design_match_enabled},
        },
        "deploy": {"provider": "stub"},
        "notify": {"provider": "console", "on": ["delivered", "blocked", "failed"]},
        "policy": {
            "max_files_changed": 10,
            "max_runtime_minutes": 15,
            "max_iterations": 30,
            "max_tokens": 300000,
            "forbidden_paths": [".git/**", ".github/**"],
            "ambiguity": "ask",
        },
    }
    config = AgentConfig.from_dict(raw, source_path=root / "config" / "agent.yaml")

    if config.llm.provider == "stub":
        print("llm.provider is 'stub' in config/agent.yaml, so the model is scripted.")
        print("Set it to openai (and OPENAI_API_KEY in .env) to watch a real model work.")
        print()

    try:
        providers = build_all(config)
    except ConfigError as exc:
        print(f"provider error: {exc}", file=sys.stderr)
        return 2

    result = Orchestrator(config, **providers).run("DEMO-1")

    print()
    print(f"outcome   {result.outcome.value}")
    if result.reason:
        print(f"reason    {result.reason.value}")
    if result.message:
        print(f"detail    {result.message}")
    print(f"files     {', '.join(result.files_changed) or 'none'}")
    print(f"tokens    {result.usage.total:,}")
    print(f"log       runs/{result.run_id}/events.jsonl")
    print()
    print("Open this in a browser to see what it built:")
    print(f"  {site / 'contact.html'}")
    return 0 if result.outcome.value == "delivered" else 1


DEMO_TICKET = """# Add a contact page

Visitors have no way to get in touch from the site. Add a contact page reachable
from the main navigation. It should match the look of the existing pages and reuse
the shared stylesheet.

Acceptance Criteria
- A page exists at contact.html with the heading "Contact us"
- The page has a form with three fields: name, email, and message
- Every field has a visible label bound to its input
- The email field uses type="email" and all three fields are required
- The submit button reads "Send message"
- A link to the contact page is added to the main navigation on index.html and about.html
- The page is readable and usable at 375px, 768px and 1440px wide
- The page reuses the existing CSS custom properties and adds no new colour literals
"""


def _selftest() -> int:
    """Run the test suite without pytest.

    A build runner should be able to prove the agent works before anyone issues
    it a credential, so this depends on nothing.
    """
    import importlib.util
    import inspect
    import tempfile
    import traceback

    root = Path(__file__).resolve().parents[2]
    test_dir = root / "tests"
    if not test_dir.is_dir():
        print(f"no tests folder at {test_dir}", file=sys.stderr)
        return 2

    sys.path.insert(0, str(root / "src"))
    passed: list[str] = []
    failed: list[tuple[str, str]] = []

    for path in sorted(test_dir.glob("test_*.py")):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)          # type: ignore[arg-type]
        try:
            spec.loader.exec_module(module)                      # type: ignore[union-attr]
        except Exception:
            failed.append((path.name, traceback.format_exc(limit=3)))
            continue

        for name, fn in sorted(vars(module).items()):
            if not name.startswith("test_") or not callable(fn):
                continue
            label = f"{path.stem}.{name}"
            try:
                if inspect.signature(fn).parameters:
                    fn(Path(tempfile.mkdtemp(prefix="agent-selftest-")))
                else:
                    fn()
                passed.append(label)
            except Exception:
                failed.append((label, traceback.format_exc(limit=4)))

    print()
    for label in passed:
        print(f"  pass  {label}")
    for label, tb in failed:
        print(f"  FAIL  {label}")
        print("        " + tb.strip().replace("\n", "\n        "))

    print(f"\n{len(passed)} passed, {len(failed)} failed")
    return 0 if not failed else 1


def _apply_overrides(config, args) -> None:
    """Command-line flags beat the config file, for this run only."""
    if getattr(args, "dry_run", False):
        config.policy.dry_run = True
    if getattr(args, "ambiguity", None):
        config.policy.ambiguity = args.ambiguity
    if getattr(args, "no_pr", False):
        config.scm.open_pr = False

    skips = list(getattr(args, "skip", []) or [])
    if "all" in skips:
        skips = list(config.policy.GATE_NAMES)
    for gate in skips:
        config.policy.gates[gate] = False

    # Skipping verification means nothing renders the page, so the verifier
    # itself is no longer required to exist.
    if not config.policy.gate("verify"):
        config.verify.provider = "stub"
        config.verify.required = False


def _probe(config, providers, issue_key: str | None) -> int:
    """Hit the real systems once each and say plainly what worked.

    Run this before the first unattended run. Most first failures are a token
    scope or a transition name, and this finds both in seconds.
    """
    import os

    failures = 0

    print("Credentials from .env")
    for name in ("JIRA_EMAIL", "JIRA_API_TOKEN", "GITHUB_TOKEN", "OPENAI_API_KEY"):
        value = os.environ.get(name)
        if not value:
            print(f"  {name:<18} NOT SET")
        elif name == "JIRA_EMAIL":
            print(f"  {name:<18} {value}")
        else:
            print(f"  {name:<18} {value[:6]}... ({len(value)} chars)")

    print("\nJira")
    tracker = providers["tracker"]
    try:
        who = tracker.whoami() if hasattr(tracker, "whoami") else "(stub)"
        print(f"  connected as      {who}")
        if issue_key:
            ticket = tracker.fetch(issue_key)
            print(f"  ticket            {ticket.key}  {ticket.summary}")
            print(f"  description       {len(ticket.description)} chars")
            print(f"  criteria found    {len(ticket.acceptance_criteria)}")
            for c in ticket.acceptance_criteria:
                print(f"                    - {c}")
            images = tracker.attachments(issue_key)
            print(f"  design images     {len(images)}"
                  + (": " + ", ".join(i.filename for i in images) if images else ""))
            if hasattr(tracker, "available_transitions"):
                names = [t["name"] for t in tracker.available_transitions(issue_key)]
                print(f"  transitions now   {', '.join(names) or '(none)'}")
                wanted = [v for v in config.tracker.transitions.values() if v]
                missing = [w for w in wanted if w.lower() not in {n.lower() for n in names}]
                if missing:
                    print(f"  NOT REACHABLE     {', '.join(missing)}"
                          " (fine if they are reachable from a later status)")
            if not ticket.acceptance_criteria:
                print("  WARNING           no acceptance criteria found; "
                      "with ambiguity=ask every run on this ticket will block")
    except Exception as exc:  # noqa: BLE001
        failures += 1
        print(f"  FAILED            {type(exc).__name__}: {exc}")

    print("\nGitHub")
    scm = providers["scm"]
    try:
        who = scm.whoami() if hasattr(scm, "whoami") else "(stub)"
        print(f"  connected as      {who}")
        if hasattr(scm, "default_branch"):
            actual = scm.default_branch()
            print(f"  default branch    {actual}")
            if actual and actual != config.scm.base_branch:
                print(f"  MISMATCH          config says base_branch: {config.scm.base_branch}")
        print(f"  cloning into      {config.workspace_root()}")
        path = scm.prepare(config.scm.base_branch)
        if path:
            from pathlib import Path as _P
            entries = sorted(x.name for x in _P(path).iterdir() if x.name != ".git")
            print(f"  worktree ready    {len(entries)} entries: {', '.join(entries[:8])}")
    except Exception as exc:  # noqa: BLE001
        failures += 1
        print(f"  FAILED            {type(exc).__name__}: {exc}")

    print("\nLLM")
    author = providers["author"]
    try:
        name = getattr(author, "name", type(author).__name__)
        print(f"  author            {name} / {config.llm.model or '(stub)'}")
        if name != "stub":
            reply = author.complete(
                system="Reply with the single word READY and nothing else.",
                messages=[{"role": "user", "content": "Are you reachable?"}],
                max_tokens=16,
            )
            print(f"  replied           {reply.text.strip()[:40] or '(empty)'}")
            print(f"  tokens            {reply.usage.total}")
        reviewer = providers["reviewer"]
        print(f"  reviewer          {getattr(reviewer, 'name', type(reviewer).__name__)}"
              f" / {(config.llm.review or config.llm).model or '(stub)'}")
    except Exception as exc:  # noqa: BLE001
        failures += 1
        print(f"  FAILED            {type(exc).__name__}: {exc}")

    print("\nBrowser")
    verifier = providers["verifier"]
    kind = type(verifier).__name__
    if kind == "StubVerifier":
        print("  verifier          stub — nothing renders, every check passes unchecked")
    else:
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                browser = verifier._launch(pw)
                version = browser.version
                browser.close()
            channel = config.verify.browser_channel or "bundled chromium"
            print(f"  browser           {channel} ({version})")
            print(f"  breakpoints       {', '.join(str(b) for b in config.verify.breakpoints)}px")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"  FAILED            {exc}")

    print()
    print("probe passed" if not failures else f"probe found {failures} problem(s)")
    return 0 if not failures else 1


def _load_dotenv(path: str = ".env") -> None:
    """Minimal .env support so no extra dependency is needed."""
    import os

    env = Path(path)
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:]
        key, _, value = line.partition("=")
        value = value.strip()
        # Quotes around a value are a habit from shell scripts. Carrying them
        # into an auth header produces a 401 that looks like a wrong token.
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        key = key.strip()
        if key and value:
            os.environ[key] = value


if __name__ == "__main__":
    raise SystemExit(main())
