"""Provenance of a run: which model, CLI and harness build produced a result (RunResult.provenance)."""

from __future__ import annotations

import os
import platform
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

from robocoder import __version__
from robocoder.egress import policy_record
from robocoder.sandbox import resolve_jail_mode
from robocoder.types import Provenance
from robocoder.webrules import policy_record as web_record

VERSION_TIMEOUT_S = 10.0
SCRIPTED_CLI_NAME = "robocoder-scripted"
_REPO = Path(__file__).resolve().parent.parent
_MODEL_ENV = {"claude": "ANTHROPIC_MODEL"}  # CLI name -> env var that overrides its default model


@lru_cache(maxsize=32)
def cli_version(binary: str) -> str | None:
    """First line of `<binary> --version`, cached per process, bounded by VERSION_TIMEOUT_S; None if unavailable."""
    try:
        p = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=VERSION_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = [ln.strip() for ln in (p.stdout or p.stderr or "").splitlines() if ln.strip()]
    return lines[0][:200] if p.returncode == 0 and lines else None


@lru_cache(maxsize=1)
def _git_info_cached() -> tuple[str | None, bool | None]:
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=_REPO, capture_output=True, text=True, check=True, timeout=30).stdout

    try:
        sha = git("rev-parse", "HEAD").strip()
        dirty = bool(git("status", "--porcelain", "--", "robocoder", "pyproject.toml").strip())
        return (sha or None), dirty
    except (OSError, subprocess.SubprocessError):
        return None, None


def harness_git_info() -> tuple[str | None, bool | None]:
    """(full HEAD sha, dirty flag for uncommitted changes under robocoder/), computed once per process."""
    return _git_info_cached()


def _resolve_model(agent: Any, reported_model: str | None, cli: str) -> tuple[str, str]:
    configured = str(getattr(agent, "model", "default") or "default")
    if reported_model:
        return reported_model, "reported"
    if configured != "default":
        return configured, "configured"
    cmd_model = getattr(agent, "command_model", None)
    if isinstance(cmd_model, str) and cmd_model and cmd_model != "default":
        return cmd_model, "configured"
    env_name = _MODEL_ENV.get(Path(cli).name)
    if env_name and os.environ.get(env_name, "").strip():
        return os.environ[env_name].strip(), "env"
    return "default", "unresolved"


def collect_provenance(
    agent: Any,
    max_attempts: int | None,
    reported_model: str | None = None,
    token_budget: int | None = None,
    cost_budget_usd: float | None = None,
    attempt_memory: bool | None = None,
) -> Provenance:
    name = str(getattr(agent, "name", "") or "unknown")
    configured = str(getattr(agent, "model", "default") or "default")
    if name == "scripted":
        cli_name, version = SCRIPTED_CLI_NAME, __version__
        model, source = "scripted", "harness"
    else:
        cfg = getattr(agent, "config", None)
        cli_name = str(getattr(cfg, "binary", None) or name)
        version = cli_version(cli_name)
        model, source = _resolve_model(agent, reported_model, cli_name)
    sha, dirty = harness_git_info()
    return Provenance(
        model=model, model_source=source, model_configured=configured, cli_name=cli_name, cli_version=version,
        max_attempts=max_attempts, token_budget=token_budget, cost_budget_usd=cost_budget_usd,
        harness_version=__version__, harness_git_sha=sha, harness_dirty=dirty, python_version=platform.python_version(),
        egress=policy_record(agent, resolve_jail_mode(str(getattr(agent, "jail", "auto") or "auto"))),
        attempt_memory=attempt_memory, timeout_s=getattr(agent, "timeout", None), web=web_record(agent),
    )
