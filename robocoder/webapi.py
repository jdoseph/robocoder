"""Read-only fact payloads for `robocoder serve` (`/api/tasks`, `/api/agents`, and session capabilities).

Everything returned here is safe to send to a same-origin browser page: no secret values, no environment variable
contents, and no host filesystem paths (binary paths, TOML file paths, or spec registry paths).
"""
from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from robocoder import sandbox
from robocoder.agents.base import BUILTIN_AGENT_NAMES
from robocoder.agents.generic import load_all as load_toml_agents
from robocoder.agents.http_llm import ENDPOINTS
from robocoder.customtasks import (
    CustomTaskError,
    _open_registry_dir,
    _read_entry,
    custom_name,
    registry_for_results,
)
from robocoder.spec import CustomTaskSpec, SpecError, render_english
from robocoder.specdraft import KEY_ENV
from robocoder.tasks import TASKS, ladder

_CUSTOM_FILE_RE = re.compile(r"^(custom_[0-9a-f]{12})\.json$")
MAX_CUSTOM_TASKS = 500
PROVIDER_KEY_ENV: dict[str, str] = dict(KEY_ENV)

_BUILTIN_AGENT_META: dict[str, tuple[str, str | None]] = {
    "claude": ("Claude Code CLI (claude -p)", "claude"),
    "agy": ("Google Antigravity CLI (agy -p)", "agy"),
    "scripted": ("Floor baseline: keeps the zero-action stub", None),
}
_HTTP_PROVIDER_DESC: dict[str, str] = {
    "anthropic": "Anthropic HTTP LLM (zero-tool)",
    "openai": "OpenAI HTTP LLM (zero-tool)",
}


def _registered_custom_tasks(root: Path) -> list[dict[str, Any]]:
    """List valid registered custom specs under root/results/custom_specs (or ROBOCODER_CUSTOM_SPECS_DIR).

    Untrusted directory/files: refuses symlinks via O_NOFOLLOW, enforces the 64 KiB cap, re-parses each JSON
    through CustomTaskSpec.from_json, verifies the filename matches its content hash, and silently skips any
    unreadable, corrupt, oversized, or tampered entry without leaking paths or file contents.
    """
    reg = registry_for_results(Path(root) / "results")
    try:
        dir_fd = _open_registry_dir(reg, create=False)
    except (CustomTaskError, OSError):
        return []
    if dir_fd is None:
        return []
    out: list[dict[str, Any]] = []
    try:
        try:
            names = sorted(os.listdir(dir_fd))
        except OSError:
            return []
        for fname in names:
            if len(out) >= MAX_CUSTOM_TASKS:
                break
            m = _CUSTOM_FILE_RE.fullmatch(fname)
            if not m:
                continue
            task_id = m.group(1)
            try:
                text = _read_entry(dir_fd, fname, reg / fname)
                if text is None:
                    continue
                spec = CustomTaskSpec.from_json(text)
            except (CustomTaskError, SpecError, OSError):
                continue
            if custom_name(spec) != task_id:
                continue
            base = TASKS[spec.rig]
            out.append({
                "id": task_id,
                "goal": render_english(spec),
                "difficulty": "custom",
                "rig": spec.rig,
                "builtin": False,
                "source": "custom",
                "time_limit": spec.time_limit,
                "control_hz": base.control_hz,
                "action_dim": base.action_dim,
            })
    finally:
        os.close(dir_fd)
    return out


def tasks_payload(root: Path) -> dict[str, Any]:
    """Payload for `GET /api/tasks`: built-in tasks (ladder order) followed by valid registered custom tasks."""
    rows: list[dict[str, Any]] = [
        {
            "id": task.name,
            "goal": task.goal,
            "difficulty": task.difficulty,
            "rig": task.name,
            "builtin": True,
            "source": "builtin",
            "time_limit": task.time_limit,
            "control_hz": task.control_hz,
            "action_dim": task.action_dim,
        }
        for task in ladder()
    ]
    rows.extend(_registered_custom_tasks(root))
    return {"tasks": rows}


def agents_payload() -> dict[str, Any]:
    """Payload for `GET /api/agents`: built-ins, valid TOML CLI agents, and HTTP LLM providers.

    Reports only booleans (`on_path`, `available`, `needs_key`) and public metadata — never binary paths,
    config file paths, invalid-file diagnostics, or environment variable values.
    """
    rows: list[dict[str, Any]] = []
    for name in BUILTIN_AGENT_NAMES:
        desc, binary = _BUILTIN_AGENT_META[name]
        on_path = None if binary is None else (shutil.which(binary) is not None)
        rows.append({
            "name": name,
            "kind": "builtin",
            "description": desc,
            "binary": binary,
            "on_path": on_path,
            "available": True if binary is None else bool(on_path),
            "needs_key": False,
        })
    configs, _ = load_toml_agents()
    for name, cfg in sorted(configs.items()):
        on_path = shutil.which(cfg.binary) is not None
        rows.append({
            "name": name,
            "kind": "toml",
            "description": cfg.description,
            "binary": cfg.binary,
            "on_path": on_path,
            "available": on_path,
            "needs_key": False,
        })
    for provider in sorted(ENDPOINTS):
        rows.append({
            "name": provider,
            "kind": "http",
            "description": _HTTP_PROVIDER_DESC.get(provider, f"{provider} HTTP LLM (zero-tool)"),
            "binary": None,
            "on_path": None,
            "available": True,
            "needs_key": True,
        })
    return {"agents": rows}


def _usable_env_key(var: str, env: Mapping[str, str] | None = None) -> bool:
    """True iff env[var] is non-empty printable ASCII without whitespace (matches HttpLlmAgent); never returns the value."""
    src = os.environ if env is None else env
    val = src.get(var, "").strip()
    return bool(val) and all(33 <= ord(c) <= 126 for c in val)


def provider_env_keys(
    *,
    use_env_keys: bool,
    allow_non_loopback: bool,
    env: Mapping[str, str] | None = None,
) -> dict[str, bool]:
    """Per-provider booleans indicating whether the server has a usable env key enabled for that provider."""
    allow = bool(use_env_keys) and not bool(allow_non_loopback)
    return {
        provider: (allow and _usable_env_key(PROVIDER_KEY_ENV[provider], env))
        if provider in PROVIDER_KEY_ENV
        else False
        for provider in sorted(ENDPOINTS)
    }


def session_capabilities(*, allow_non_loopback: bool, use_env_keys: bool) -> dict[str, bool]:
    """Boolean server capabilities for `/api/session` (never secret values)."""
    loopback = not bool(allow_non_loopback)
    env_ok = bool(use_env_keys) and loopback
    return {
        "loopback": loopback,
        "use_env_keys": env_ok,
        "bwrap": bool(sandbox.bwrap_available()),
        "cli_agents": loopback,
        "official_runs": loopback,
        "eval_upload": loopback,
        "job_list": loopback,
        "salt_manage": loopback,
        "regrade_apply": loopback,
    }


def session_payload(server: Any) -> dict[str, Any]:
    """Payload for `GET /api/session`: csrf, tasks, providers, active_run_id, isolation_mode, env_keys, capabilities."""
    allow_non_loopback = bool(getattr(server, "allow_non_loopback", False))
    use_env_keys = bool(getattr(server, "use_env_keys", False)) and not allow_non_loopback
    return {
        "csrf": server.csrf,
        "tasks": sorted(TASKS),
        "providers": sorted(ENDPOINTS),
        "active_run_id": server.manager.active_id(),
        "isolation_mode": str(sandbox.isolation_mode()),
        "env_keys": provider_env_keys(use_env_keys=use_env_keys, allow_non_loopback=allow_non_loopback),
        "capabilities": session_capabilities(allow_non_loopback=allow_non_loopback, use_env_keys=use_env_keys),
    }
