"""Builds providers from config. The only module that maps a provider name to a class.

Adding a vendor means adding an adapter and one line here. Nothing else changes.
"""
from __future__ import annotations

from agent.config import AgentConfig, ConfigError, LlmConfig, resolve_secret
from agent.providers import stubs


def build_llm(cfg: LlmConfig, *, role: str = "author"):
    provider = (cfg.provider or "stub").lower()

    if provider == "stub":
        return stubs.StubLlm(role=role)

    if provider == "anthropic":
        from agent.providers.llm.anthropic_provider import AnthropicProvider

        return AnthropicProvider(
            model=cfg.model,
            api_key=resolve_secret(cfg.api_key_ref),
            max_tokens=cfg.max_tokens,
            temperature=cfg.temperature,
        )

    if provider in ("openai", "azure_openai"):
        from agent.providers.llm.openai_provider import OpenAIProvider

        return OpenAIProvider(
            model=cfg.model,
            api_key=resolve_secret(cfg.api_key_ref),
            max_tokens=cfg.max_tokens,
            temperature=cfg.temperature,
            endpoint=cfg.endpoint,
            api_version=cfg.api_version,
            azure=(provider == "azure_openai"),
        )

    if provider == "ollama":
        from agent.providers.llm.ollama_provider import OllamaProvider

        return OllamaProvider(
            model=cfg.model,
            endpoint=cfg.endpoint or "http://localhost:11434",
            max_tokens=cfg.max_tokens,
        )

    raise ConfigError(f"unknown llm provider {cfg.provider!r}")


def build_all(cfg: AgentConfig) -> dict:
    author = build_llm(cfg.llm, role="author")
    reviewer = build_llm(cfg.llm.review or cfg.llm, role="reviewer")

    tracker_name = (cfg.tracker.provider or "stub").lower()
    if tracker_name == "stub":
        tracker = stubs.StubTracker()
    elif tracker_name == "local":
        from agent.providers.tracker.local import LocalTracker

        tracker = LocalTracker(cfg.tracker.base_url or "demo/ticket.md")
    elif tracker_name == "jira":
        from agent.providers.tracker.jira import JiraTracker

        tracker = JiraTracker(
            base_url=cfg.tracker.base_url,
            email=resolve_secret(cfg.tracker.email_ref),
            token=resolve_secret(cfg.tracker.token_ref),
            acceptance_criteria_field=getattr(cfg.tracker, "acceptance_criteria_field", None),
        )
    else:
        raise ConfigError(f"unknown issue tracker {cfg.tracker.provider!r}")

    scm_name = (cfg.scm.provider or "stub").lower()
    if scm_name == "stub":
        scm = stubs.StubSourceControl(cfg.workspace_root())
    elif scm_name == "local":
        from agent.providers.scm.local import LocalSourceControl

        scm = LocalSourceControl(cfg.workspace_root() / "demo-site")
    elif scm_name == "github":
        from agent.providers.scm.github import GitHubSourceControl

        scm = GitHubSourceControl(
            owner=cfg.scm.owner,
            repo=cfg.scm.repo,
            token=resolve_secret(cfg.scm.token_ref),
            workspace=cfg.workspace_root(),
            base_branch=cfg.scm.base_branch,
        )
    elif scm_name == "github_rest":
        from agent.providers.scm.github import GitHubRestSourceControl

        scm = GitHubRestSourceControl(
            owner=cfg.scm.owner,
            repo=cfg.scm.repo,
            token=resolve_secret(cfg.scm.token_ref),
            base_branch=cfg.scm.base_branch,
        )
    else:
        raise ConfigError(f"unknown source control {cfg.scm.provider!r}")

    verify_name = (cfg.verify.provider or "playwright").lower()
    if verify_name == "stub":
        verifier = stubs.StubVerifier(cfg.verify.breakpoints)
    elif verify_name == "source":
        # No browser: the rules that can be read out of the HTML, and an honest
        # SKIPPED for everything that cannot.
        from agent.providers.verify.source_verifier import SourceVerifier

        verifier = SourceVerifier(cfg)
    elif verify_name == "playwright":
        try:
            from agent.providers.verify.playwright_verifier import PlaywrightVerifier

            verifier = PlaywrightVerifier(cfg)
        except ImportError as exc:
            # A stub verifier passes everything. Downgrading to it silently would
            # mean opening PRs for pages nobody ever rendered, so this is loud.
            message = (
                "Playwright is not installed, so nothing can actually render the site.\n"
                "  Install it:  pip install playwright && playwright install chromium\n"
                f"  Import error: {exc}"
            )
            if cfg.verify.required:
                raise ConfigError(
                    message + "\n  Or set verify.required: false to run without "
                    "verification (every page then passes unchecked)."
                ) from None
            print(f"WARNING: {message}\n  verify.required is false, so checks will pass unchecked.")
            verifier = stubs.StubVerifier(cfg.verify.breakpoints)
    else:
        raise ConfigError(
            f"unknown verify provider {cfg.verify.provider!r}. "
            "Valid: playwright, source, stub"
        )

    deploy_name = (cfg.deploy.provider or "stub").lower()
    if deploy_name == "stub":
        deployer = stubs.StubDeployer()
    elif deploy_name == "github_pages_actions":
        from agent.providers.deploy.github_pages import GitHubPagesDeployer

        deployer = GitHubPagesDeployer(
            owner=cfg.scm.owner,
            repo=cfg.scm.repo,
            token=resolve_secret(cfg.scm.token_ref),
            workflow_file=cfg.deploy.workflow_file,
            wait=cfg.deploy.wait_for_run,
            timeout_minutes=cfg.deploy.timeout_minutes,
        )
    else:
        raise ConfigError(f"unknown deploy provider {cfg.deploy.provider!r}")

    notify_name = (cfg.notify.provider or "console").lower()
    if notify_name == "console":
        notifier = stubs.ConsoleNotifier()
    else:
        from agent.providers.notify.webhook import WebhookNotifier

        notifier = WebhookNotifier(
            url=resolve_secret(cfg.notify.webhook_ref), flavour=notify_name
        )

    return {
        "author": author,
        "reviewer": reviewer,
        "tracker": tracker,
        "scm": scm,
        "verifier": verifier,
        "deployer": deployer,
        "notifier": notifier,
    }
