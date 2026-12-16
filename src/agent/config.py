"""Typed configuration. Secrets are references, resolved at startup, never stored in YAML."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml


class ConfigError(Exception):
    pass


def resolve_secret(ref: Optional[str], *, required: bool = True) -> Optional[str]:
    """Turn a reference such as 'env:GITHUB_TOKEN' into its value.

    Supported: env:NAME, file:/path. A literal value is rejected on purpose so a
    key pasted into YAML fails loudly instead of being committed.
    """
    if ref is None or ref == "":
        if required:
            raise ConfigError("missing secret reference")
        return None
    if ref.startswith("env:"):
        name = ref[4:]
        value = os.environ.get(name)
        if not value and required:
            raise ConfigError(f"environment variable {name} is not set (ref {ref})")
        return value
    if ref.startswith("file:"):
        path = Path(ref[5:])
        if not path.exists():
            if required:
                raise ConfigError(f"secret file not found: {path}")
            return None
        return path.read_text(encoding="utf-8").strip()
    if ref.startswith("vault://"):
        raise ConfigError(f"vault references are not implemented yet: {ref}")
    raise ConfigError(
        f"secret reference {ref!r} looks like a literal value. "
        "Use env:NAME or file:/path so credentials never live in config."
    )


@dataclass
class LlmConfig:
    provider: str = "stub"
    model: str = ""
    max_tokens: int = 16000
    temperature: float = 0.0
    api_key_ref: Optional[str] = None
    endpoint: Optional[str] = None          # azure_openai / ollama
    api_version: Optional[str] = None       # azure_openai
    review: Optional["LlmConfig"] = None

    @classmethod
    def parse(cls, d: dict[str, Any]) -> "LlmConfig":
        review_raw = d.get("review")
        return cls(
            provider=d.get("provider", "stub"),
            model=d.get("model", ""),
            max_tokens=int(d.get("max_tokens", 16000)),
            temperature=float(d.get("temperature", 0.0)),
            api_key_ref=d.get("api_key_ref"),
            endpoint=d.get("endpoint"),
            api_version=d.get("api_version"),
            review=LlmConfig.parse(review_raw) if review_raw else None,
        )


@dataclass
class TrackerConfig:
    provider: str = "stub"
    base_url: str = ""
    project: str = ""
    email_ref: Optional[str] = None
    token_ref: Optional[str] = None
    transitions: dict[str, str] = field(default_factory=dict)
    acceptance_criteria_field: Optional[str] = None   # e.g. customfield_10040


@dataclass
class ScmConfig:
    provider: str = "stub"
    owner: str = ""
    repo: str = ""
    base_branch: str = "main"
    branch_pattern: str = "feature/{issue_key}"
    commit_template: str = "{issue_key} {summary}"
    token_ref: Optional[str] = None
    open_pr: bool = True
    auto_merge: bool = False


@dataclass
class WorkspaceConfig:
    root: str = "./workspace"
    conventions_file: str = ".agent/conventions.md"


@dataclass
class SiteConfig:
    root: str = "."
    entry: str = "index.html"
    build_command: Optional[str] = None
    dist_dir: Optional[str] = None


@dataclass
class AxeConfig:
    enabled: bool = True
    fail_on: list[str] = field(default_factory=lambda: ["critical", "serious"])
    source: Optional[str] = None     # local axe.min.js path, for networks that block the CDN


@dataclass
class LighthouseConfig:
    enabled: bool = False
    min_scores: dict[str, int] = field(default_factory=dict)


@dataclass
class VerifyConfig:
    provider: str = "playwright"     # playwright | source | stub
    required: bool = True            # refuse to run if the verifier is unavailable
    scope: str = "changed"           # changed | all
    browser_channel: Optional[str] = None   # msedge | chrome | None for bundled chromium
    breakpoints: list[int] = field(default_factory=lambda: [375, 768, 1440])
    fail_on_console_errors: bool = True
    check_broken_assets: bool = True
    axe: AxeConfig = field(default_factory=AxeConfig)
    lighthouse: LighthouseConfig = field(default_factory=LighthouseConfig)
    design_match_enabled: bool = True


@dataclass
class DeployConfig:
    provider: str = "stub"
    workflow_file: str = ".github/workflows/deploy.yml"
    wait_for_run: bool = True
    timeout_minutes: int = 10


@dataclass
class TriggerConfig:
    """How watch mode decides a ticket is the agent's to pick up."""
    status: str = "Ready for Agent"
    jql: Optional[str] = None          # overrides status when set
    poll_seconds: int = 60
    max_per_poll: int = 1
    state_file: str = "runs/watch-state.json"
    retry_blocked: bool = False        # re-run a ticket that blocked before

    def query(self, project: str) -> str:
        if self.jql:
            return self.jql
        return (
            f'project = {project} AND status = "{self.status}" '
            "ORDER BY created ASC"
        )


@dataclass
class NotifyConfig:
    provider: str = "console"
    webhook_ref: Optional[str] = None
    on: list[str] = field(default_factory=lambda: ["delivered", "blocked", "failed"])


@dataclass
class PolicyConfig:
    max_files_changed: int = 40
    max_runtime_minutes: int = 45
    max_iterations: int = 40
    max_tokens: int = 400_000
    max_build_fix_attempts: int = 3
    max_review_rounds: int = 2
    unresolved_review: str = "deliver"   # deliver | block
    forbidden_paths: list[str] = field(default_factory=list)
    ambiguity: str = "ask"          # ask | assume_and_record
    dry_run: bool = False           # do the work, write nothing to Jira or GitHub
    gates: dict[str, bool] = field(default_factory=dict)

    # forbidden_paths is deliberately absent: it is not a gate you can switch
    # off, because the whole point is that some files need a human decision.
    GATE_NAMES = ("ambiguity", "diff_size", "verify", "review")

    def gate(self, name: str) -> bool:
        return bool(self.gates.get(name, True))


@dataclass
class AgentConfig:
    llm: LlmConfig = field(default_factory=LlmConfig)
    tracker: TrackerConfig = field(default_factory=TrackerConfig)
    scm: ScmConfig = field(default_factory=ScmConfig)
    workspace: WorkspaceConfig = field(default_factory=WorkspaceConfig)
    site: SiteConfig = field(default_factory=SiteConfig)
    verify: VerifyConfig = field(default_factory=VerifyConfig)
    deploy: DeployConfig = field(default_factory=DeployConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    trigger: TriggerConfig = field(default_factory=TriggerConfig)
    policy: PolicyConfig = field(default_factory=PolicyConfig)
    source_path: Optional[Path] = None

    @classmethod
    def load(cls, path: str | Path) -> "AgentConfig":
        path = Path(path)
        if not path.exists():
            raise ConfigError(
                f"config not found: {path}. Copy config/agent.example.yaml to config/agent.yaml."
            )
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls.from_dict(raw, source_path=path)

    @classmethod
    def from_dict(cls, raw: dict[str, Any], source_path: Optional[Path] = None) -> "AgentConfig":
        v = raw.get("verify", {}) or {}
        axe_raw = v.get("axe", {}) or {}
        lh_raw = v.get("lighthouse", {}) or {}
        dm_raw = v.get("design_match", {}) or {}

        cfg = cls(
            llm=LlmConfig.parse(raw.get("llm", {}) or {}),
            tracker=_build(TrackerConfig, raw.get("issue_tracker", {}) or {}),
            scm=_build(ScmConfig, raw.get("source_control", {}) or {}),
            workspace=_build(WorkspaceConfig, raw.get("workspace", {}) or {}),
            site=_build(SiteConfig, raw.get("site", {}) or {}),
            verify=VerifyConfig(
                provider=v.get("provider", "playwright"),
                required=v.get("required", True),
                scope=v.get("scope", "changed"),
                browser_channel=v.get("browser_channel"),
                breakpoints=v.get("breakpoints", [375, 768, 1440]),
                fail_on_console_errors=v.get("fail_on_console_errors", True),
                check_broken_assets=v.get("check_broken_assets", True),
                axe=AxeConfig(
                    enabled=axe_raw.get("enabled", True),
                    fail_on=axe_raw.get("fail_on", ["critical", "serious"]),
                    source=axe_raw.get("source"),
                ),
                lighthouse=LighthouseConfig(
                    enabled=lh_raw.get("enabled", False),
                    min_scores=lh_raw.get("min_scores", {}) or {},
                ),
                design_match_enabled=dm_raw.get("enabled", True),
            ),
            deploy=_build(DeployConfig, raw.get("deploy", {}) or {}),
            notify=_build(NotifyConfig, raw.get("notify", {}) or {}),
            trigger=_build(TriggerConfig, raw.get("trigger", {}) or {}),
            policy=_build(PolicyConfig, raw.get("policy", {}) or {}),
            source_path=source_path,
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if self.scm.auto_merge:
            raise ConfigError("source_control.auto_merge must be false. The agent never merges.")
        if self.policy.unresolved_review not in ("deliver", "block"):
            raise ConfigError("policy.unresolved_review must be 'deliver' or 'block'")
        if self.policy.ambiguity not in ("ask", "assume_and_record"):
            raise ConfigError("policy.ambiguity must be 'ask' or 'assume_and_record'")
        unknown = set(self.policy.gates) - set(PolicyConfig.GATE_NAMES)
        if unknown:
            raise ConfigError(
                f"unknown gate(s) in policy.gates: {', '.join(sorted(unknown))}. "
                f"Valid: {', '.join(PolicyConfig.GATE_NAMES)}"
            )
        if self.policy.max_iterations < 1:
            raise ConfigError("policy.max_iterations must be at least 1")

    def workspace_root(self) -> Path:
        base = self.source_path.parent.parent if self.source_path else Path.cwd()
        root = Path(self.workspace.root)
        return root if root.is_absolute() else (base / root).resolve()


def _build(klass, d: dict[str, Any]):
    """Construct a dataclass from a dict, ignoring unknown keys so config can run ahead of code."""
    known = {f for f in klass.__dataclass_fields__}
    return klass(**{k: val for k, val in d.items() if k in known})
