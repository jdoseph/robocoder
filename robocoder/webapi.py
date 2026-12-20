"""Read-only fact payloads for `robocoder serve` (`/api/tasks`, `/api/agents`, and session capabilities).

Everything returned here is safe to send to a same-origin browser page: no secret values, no environment variable
contents, and no host filesystem paths (binary paths, TOML file paths, or spec registry paths).
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any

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
from robocoder.tasks import TASKS, ladder

_CUSTOM_FILE_RE = re.compile(r"^(custom_[0-9a-f]{12})\.json$")
MAX_CUSTOM_TASKS = 500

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
