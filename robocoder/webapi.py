"""Payloads for `robocoder serve`: `/api/tasks`, `/api/agents`, `/api/health`, session capabilities, `POST /api/spec/check`,
`POST /api/spec/draft`, `POST /api/spec/approve`, `POST /api/spec/preview`, `GET /api/menagerie`, `POST /api/menagerie/<robot_id>/fetch`, `POST /api/tasks/rename`, `POST /api/tasks/delete`, `POST /api/export/lerobot` and `POST /api/submissions/verdicts`.

Everything returned here is safe to send to a same-origin browser page: no secret values, no environment variable
contents, and no host filesystem paths (binary paths, TOML file paths, or spec registry paths).
"""
from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import tomllib
import weakref
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import IO, Any, Callable

import mujoco
import mujoco.gl_context

from robocoder import menagerie_catalog as catalog
from robocoder import openrouter, sandbox, submissions
from robocoder.agents.base import BUILTIN_AGENT_NAMES
from robocoder.agents.generic import AgentConfig, AgentConfigError, agents_dir, parse_config
from robocoder.agents.complete import complete_text
from robocoder.agents.models import models_payload
from robocoder.agents.http_llm import ENDPOINTS, HttpLlmAgent, Transport, urllib_transport
from robocoder.customtasks import (
    REGISTRY_SUBDIR,
    CustomTaskError,
    _write_entry,
    clean_display_name,
    custom_name,
    delete_registered,
    is_custom_name,
    list_registered,
    load_registered,
    read_registered_spec,
    register_spec,
    write_display_name,
)
from robocoder.envlock import LockFileError, all_locked_ok, check_lock
from robocoder.heldout import resolve_heldout_config
from robocoder.menagerie import ROOT_ENV, MenagerieError, MenagerieStore
from robocoder.redact import redact, redact_bytes, redact_obj
from robocoder.runs import MODEL_RE
from robocoder.spec import GATE_SEEDS, MENAGERIE_PREFIX, CustomTaskSpec, SpecError, _menagerie_robot, render_english, spec_hash, validate_gate
from robocoder.specdraft import DEFAULT_MODELS, DRAFT_MAX_TOKENS, DRAFT_TIMEOUT_S, KEY_ENV, DraftError, draft
from robocoder.specpreview import PREVIEWS, PreviewError, Stopped, render_preview
from robocoder.submissions import merge_verdicts, parse_verdicts_index, verdicts_index_text
from robocoder.tasks import TASKS, ladder
from robocoder.types import TaskSpec

_CUSTOM_FILE_RE = re.compile(r"^(custom_[0-9a-f]{12})\.json$")
MAX_CUSTOM_TASKS = 500
MAX_CUSTOM_SCAN = 2000
MAX_TOML_BYTES = 64 * 1024
MAX_TOML_AGENTS = 100
MAX_TOML_SCAN = 200
MAX_KEY_LEN = 4096
PROVIDER_KEY_ENV: dict[str, str] = dict(KEY_ENV)
_SPEC_CHECK_LOCK = threading.Lock()  # the gate simulates episodes: one at a time, whatever the number of requests
_EXPORT_LOCK = threading.Lock()  # an export simulates episodes too: one at a time, a second request gets 429
_PREVIEW_LOCK = threading.Lock()  # EGL is for one thread at a time: a second request gets 429. Its gate runs beside the one of _SPEC_CHECK_LOCK
_preview_gone: Callable[[], bool] = lambda: False  # did the caller of the latest preview hang up?
STOPPED_WAIT_S = 10.0  # how long a new preview waits for a stopped one, whose gate cannot be interrupted, before it gets 429
_PUBLISH_LOCK = threading.Lock()  # a merge reads the published verdicts and writes them back: one at a time
EXIT_WAIT_S = 30.0  # a spec check or export normally takes about a second; this only bounds a hang


class ShuttingDown(Exception):
    """The process is exiting, so no new native work may start."""


class NativeWork:
    """Counts the requests that run MuJoCo in their handler thread, so that the process can wait for them at exit.

    Handler threads are daemons. When the interpreter finalizes, CPython 3.12 ends a daemon thread with pthread_exit() as
    soon as it asks for the GIL, and unwinding MuJoCo's C++ frames that way segfaults (#125; #121 for the run worker).
    serve.py holds `with NATIVE_WORK:` until the reply is logged and sent: a thread ended while it holds the lock of
    stderr aborts the process. Code about to enter MuJoCo calls check(), again after it waited for a lock."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._count = 0
        self._closed = False

    def __enter__(self) -> None:
        with self._cond:
            self._count += 1

    def __exit__(self, *exc: object) -> None:
        with self._cond:
            self._count -= 1
            self._cond.notify_all()

    def check(self) -> None:
        if self._closed:
            raise ShuttingDown

    def pause(self) -> None:
        """Exit need not wait for what follows, until resume(): a model call takes minutes and has no C++ frames."""
        self.__exit__()

    def resume(self) -> None:
        self.__enter__()
        self.check()

    def close(self, timeout: float = EXIT_WAIT_S) -> None:
        """Refuse new work and wait for the current work, at most `timeout` seconds."""
        with self._cond:
            self._closed = True
            self._cond.wait_for(lambda: self._count <= 0, timeout)


NATIVE_WORK = NativeWork()
# Exit hooks run last in, first out. weakref.finalize adds its own with the first finalizer, and that one deletes every
# TemporaryDirectory and compiled task, also those in use. Have it added now, so that close() comes before it.
weakref.finalize(NATIVE_WORK, int)
atexit.register(NATIVE_WORK.close)

_BUILTIN_AGENT_META: dict[str, tuple[str, str | None]] = {
    "claude": ("Claude Code CLI (claude -p)", "claude"),
    "agy": ("Google Antigravity CLI (agy -p)", "agy"),
    "grok": ("xAI Grok Build CLI (grok -p)", "grok"),
    "scripted": ("Floor baseline: keeps the zero-action stub", None),
}
_HTTP_PROVIDER_DESC: dict[str, str] = {
    "anthropic": "Anthropic HTTP LLM (zero-tool)",
    "openai": "OpenAI HTTP LLM (zero-tool)",
    "google": "Google Gemini HTTP LLM (zero-tool)",
    "xai": "xAI (Grok) HTTP LLM (zero-tool)",
    "mistral": "Mistral HTTP LLM (zero-tool)",
    "deepseek": "DeepSeek HTTP LLM (zero-tool)",
    "groq": "Groq HTTP LLM (zero-tool)",
    "openrouter": "OpenRouter HTTP LLM (zero-tool)",
}


def _open_subdir_nofollow(base: Path, parts: tuple[str, ...], *, create: bool = False) -> int | None:
    """Open `base / parts...` walking every relative component with O_NOFOLLOW (no uid-0 symlink exemption)."""
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    step_flags = dir_flags | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(base, dir_flags)
    except OSError:
        return None
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
            nxt = os.open(part, step_flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
        out, fd = fd, -1
        return out
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def _credit(robot: catalog.RobotEntry) -> dict[str, str]:
    """The facts of the license line of a Menagerie robot, the same on its card and on the tasks saved for it."""
    return {"display_name": robot.display_name, "license": robot.license, "attribution": robot.attribution, "license_url": robot.license_url}


def _registered_custom_tasks(root: Path) -> list[dict[str, Any]]:
    """The tasks of customtasks.list_registered() in `root/results/custom_specs` that can run here, with what the web app shows.

    Left out: a task whose Menagerie robot is not downloaded, and entries that are not valid, without a word about them.
    Confined to `root` (ignores ROBOCODER_CUSTOM_SPECS_DIR): a symlink at `results` or `custom_specs` is refused, also one
    that uid 0 owns, which list_registered() would follow, so it gets the open directory. The first MAX_CUSTOM_SCAN task files
    in id order are read, and at most MAX_CUSTOM_TASKS tasks are returned.
    """
    reg = Path(root) / "results" / REGISTRY_SUBDIR
    dir_fd = _open_subdir_nofollow(Path(root), ("results", REGISTRY_SUBDIR))
    if dir_fd is None:
        return []
    out: list[dict[str, Any]] = []
    try:
        for task_id, name, rig, _, spec in list_registered(reg, limit=MAX_CUSTOM_SCAN, with_spec=True, dir_fd=dir_fd)[0]:
            if len(out) >= MAX_CUSTOM_TASKS:
                break
            try:
                robot = _menagerie_robot(rig)
                if robot is None:
                    control_hz, action_dim = TASKS[rig].control_hz, TASKS[rig].action_dim
                elif MenagerieStore().path(robot.robot_id) is None:
                    continue  # it cannot run without its robot, and nothing here starts a download
                else:
                    control_hz, action_dim = robot.control_hz, robot.actuators["count"]
                goal = render_english(spec)
            except (CustomTaskError, SpecError, OSError, KeyError, ValueError, RecursionError):
                continue
            out.append({
                "id": task_id,
                "name": name,
                "goal": goal,
                "difficulty": "custom",
                "rig": rig,
                "robot": robot and _credit(robot),  # None for a built-in rig
                "builtin": False,
                "source": "custom",
                "time_limit": spec.time_limit,
                "control_hz": control_hz,
                "action_dim": action_dim,
            })
    except (CustomTaskError, OSError):  # the directory cannot be read
        return []
    finally:
        os.close(dir_fd)
    return out


def load_custom_task(root: Path, name: str) -> TaskSpec | None:
    """The saved custom task `name` ready to run (checked and gated again), from the same directory as the list above."""
    dir_fd = _open_subdir_nofollow(Path(root), ("results", REGISTRY_SUBDIR))
    if dir_fd is None:
        return None
    try:
        with _SPEC_CHECK_LOCK:
            NATIVE_WORK.check()
            return load_registered(name, Path(root) / "results" / REGISTRY_SUBDIR, dir_fd=dir_fd)
    except CustomTaskError:
        return None
    finally:
        os.close(dir_fd)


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


def menagerie_payload() -> dict[str, Any]:
    """Payload for `GET /api/menagerie`: the pinned robots and whether each is on this computer. Downloads nothing."""
    manifest, store = catalog.load_manifest(), MenagerieStore()
    return {"repo": manifest.repo, "commit": manifest.commit, "robots": [
        {
            "robot_id": r.robot_id,
            "rig": MENAGERIE_PREFIX + r.robot_id,
            **_credit(r),
            "category": r.category,
            "dof": r.actuators["count"],
            "download_bytes": r.download_bytes,
            "cached": store.path(r.robot_id) is not None,
        }
        for r in manifest.robots.values()
    ]}


def menagerie_fetch_response(robot_id: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """(status, payload) for `POST /api/menagerie/<robot_id>/fetch`, body `{}`: the only request that downloads a robot.

    What is downloaded comes from the manifest alone. A robot that is already there is not downloaded again.
    """
    if payload:
        return 400, {"error": "unknown field"}
    try:
        robot = catalog.get_robot(robot_id)
    except catalog.ManifestError:
        return 404, {"error": "unknown Menagerie robot"}
    try:
        MenagerieStore().ensure(robot_id)
    except MenagerieError as exc:
        if os.environ.get(ROOT_ENV):  # fixed text here and below: the real one has a path
            return 409, {"error": f"This server uses a local Menagerie checkout ({ROOT_ENV}) without a usable {robot.display_name}. Unset it to download."}
        if exc.__cause__ is not None:
            return 502, {"error": f"{robot.display_name} could not be downloaded. Check the server's internet connection and disk space, then try again."}
        return 502, {"error": str(exc)}  # the archive was refused; the reason has no path
    return 200, {"robot_id": robot_id, "cached": True, "sha256": robot.sha256, "bytes": robot.download_bytes}


def _read_regular_file(dir_fd: int, fname: str, limit: int) -> str | None:
    """Non-blocking, O_NOFOLLOW, size-capped UTF-8 read of a regular file inside `dir_fd`."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(fname, flags, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        with os.fdopen(fd, "rb", closefd=False) as fh:
            raw = fh.read(limit + 1)
        if len(raw) > limit:
            return None
        return raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)


def _load_toml_agents_safe() -> dict[str, AgentConfig]:
    """Defensively load valid TOML agent configs without blocking on FIFOs, following symlinks, or OOMing."""
    directory = agents_dir()
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        dir_fd = os.open(directory, dir_flags)
    except OSError:
        return {}
    configs: dict[str, AgentConfig] = {}
    inspected = 0
    try:
        try:
            names = sorted(os.listdir(dir_fd))
        except OSError:
            return {}
        for fname in names:
            if len(configs) >= MAX_TOML_AGENTS or inspected >= MAX_TOML_SCAN:
                break
            if not fname.endswith(".toml"):
                continue
            inspected += 1
            text = _read_regular_file(dir_fd, fname, MAX_TOML_BYTES)
            if text is None:
                continue
            try:
                data = tomllib.loads(text)
                cfg = parse_config(data, source=None)
            except (AgentConfigError, tomllib.TOMLDecodeError, RecursionError, ValueError):
                continue
            if cfg.name in configs or cfg.name in BUILTIN_AGENT_NAMES or cfg.name in ENDPOINTS:
                continue
            configs[cfg.name] = cfg
    finally:
        os.close(dir_fd)
    return configs


def agents_payload(*, allow_non_loopback: bool = False) -> dict[str, Any]:
    """Payload for `GET /api/agents`: built-ins, valid TOML CLI agents, and HTTP LLM providers.

    Reports only booleans (`on_path`, `available`, `needs_key`) and public metadata — never binary paths,
    config file paths, invalid-file diagnostics, or environment variable values. Under `allow_non_loopback=True`,
    host `$PATH` is not probed, local TOML agents are omitted, and non-HTTP agents report `available: False`.
    """
    non_loop = bool(allow_non_loopback)
    rows: list[dict[str, Any]] = []
    for name in BUILTIN_AGENT_NAMES:
        desc, binary = _BUILTIN_AGENT_META.get(name, (name, None))
        if non_loop:
            on_path = None
            available = False
        else:
            on_path = None if binary is None else (shutil.which(binary) is not None)
            available = True if binary is None else bool(on_path)
        rows.append({
            "name": name,
            "kind": "builtin",
            "description": desc,
            "binary": binary,
            "on_path": on_path,
            "available": available,
            "needs_key": False,
        })
    if not non_loop:
        for name, cfg in sorted(_load_toml_agents_safe().items()):
            has_sep = "/" in cfg.binary or "\\" in cfg.binary
            binary_name = cfg.binary.replace("\\", "/").rsplit("/", 1)[-1] or None
            on_path = False if has_sep else (shutil.which(cfg.binary) is not None)
            rows.append({
                "name": name,
                "kind": "toml",
                "description": cfg.description,
                "binary": binary_name,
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
    """True iff env[var] is a non-empty printable ASCII key without whitespace (strictly matches HttpLlmAgent)."""
    src = os.environ if env is None else env
    val = src.get(var, "")
    return bool(val) and len(val) <= MAX_KEY_LEN and all(33 <= ord(c) <= 126 for c in val)


def server_env_key(provider: object) -> str:
    """The server's own key for a provider, for `--use-env-keys` starts; "" without a usable one."""
    var = PROVIDER_KEY_ENV.get(provider, "") if isinstance(provider, str) else ""
    return os.environ[var] if _usable_env_key(var) else ""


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
    """Boolean server capabilities for `/api/session` (never secret values).

    `loopback` reflects loopback-only policy (`not allow_non_loopback`), matching docs/WEB_FIRST.md section 4.
    """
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
    """Payload for `GET /api/session`: csrf, tasks, task_names, providers, models, active_run_id, isolation_mode, openrouter (connected or not, and where the key is kept), env_keys, capabilities,
    sandbox (whether a CLI agent can be isolated on this computer)."""
    allow_non_loopback = bool(getattr(server, "allow_non_loopback", False) or getattr(server, "ip_literals_ok", False))
    use_env_keys = bool(getattr(server, "use_env_keys", False)) and not allow_non_loopback
    root = getattr(server, "root", None)
    custom = _registered_custom_tasks(root) if root is not None else []
    kept_in = None if allow_non_loopback else openrouter.kept_in()  # where the key is, never the key
    return {
        "csrf": server.csrf,
        "tasks": sorted(TASKS) + [row["id"] for row in custom],
        "task_names": {row["id"]: row["name"] for row in custom if row["name"]},
        "providers": sorted(ENDPOINTS),
        "models": models_payload(),
        "active_run_id": None if allow_non_loopback else server.manager.active_id(),  # ids are capabilities
        "isolation_mode": str(sandbox.isolation_mode()),
        "openrouter": {"available": not allow_non_loopback, "connected": kept_in is not None, "kept_in": kept_in},
        "env_keys": provider_env_keys(use_env_keys=use_env_keys, allow_non_loopback=allow_non_loopback),
        "capabilities": session_capabilities(allow_non_loopback=allow_non_loopback, use_env_keys=use_env_keys),
        "sandbox": sandbox.agent_jail_status(),
    }


def runs_payload(manager: Any) -> dict[str, Any]:
    """Payload for `GET /api/runs`: a snapshot of every job the server still holds, newest first, without cancel tokens."""
    with manager._lock:  # one consistent view: the worker moves the queue under this lock
        rows = [run.snapshot() for run in reversed(manager.runs.values())]
    return {"runs": redact_obj(rows)}  # a key pasted as the model name passes the model pattern


def _env_check() -> dict[str, Any]:
    """Result of `robocoder env-check`. A lock error is fixed text: the real one quotes the file and its path."""
    try:
        entries = check_lock()
    except (OSError, LockFileError):
        return {"ok": False, "packages": [],
                "error": "requirements.lock is missing or invalid; run `robocoder env-check` to see why"}
    return {"ok": all_locked_ok(entries), "packages": [e.to_dict() for e in entries], "error": None}


def _salt_status() -> dict[str, str | None]:
    """Fingerprint of the held-out salt that runs of this server use (None: no salt), never the salt itself."""
    try:
        return {"fingerprint": resolve_heldout_config().salt_fingerprint, "error": None}
    except (OSError, ValueError):  # fixed text: the real one has the file's path
        return {"fingerprint": None, "error": "the held-out salt file is empty or cannot be read; fix or remove it"}


def health_payload(*, allow_non_loopback: bool = False) -> dict[str, Any]:
    """Payload for `GET /api/health`: agents (as `/api/agents`), env-check result, isolation mode, salt fingerprint."""
    return {
        **agents_payload(allow_non_loopback=allow_non_loopback),
        "env_check": _env_check(),
        "isolation_mode": str(sandbox.isolation_mode()),
        "salt": _salt_status(),
    }


def _spec_payload(spec: CustomTaskSpec) -> dict[str, Any]:
    return {
        "valid": True,
        "english": render_english(spec),
        "spec_hash": spec_hash(spec),
        "task_id": custom_name(spec),
        "spec": spec.to_dict(),
    }


def spec_check_response(text: str) -> tuple[int, dict[str, Any]]:
    """(status, payload) for `POST /api/spec/check`, body `{"spec": <object or JSON string>}`.

    Runs the same parser and zero-action gate as `robocoder spec check`, so an invalid spec gets the CLI's reason
    (key-shaped strings redacted). A string is spec JSON, never a path; nothing is registered or saved.
    `text` must already be known to be a JSON object (the server's guard chain checks that).
    """
    members = json.loads(text, object_pairs_hook=list, parse_int=str)
    names = [k for k, _ in members]
    if set(names) - {"spec"}:
        return 400, {"error": "unknown field"}
    if not names:
        return 400, {"error": "missing spec"}
    if len(names) > 1:
        return 400, {"error": "bad request"}
    # Exactly one member, so its source text is what lies between the first ":" and the last "}". Passing the source
    # on (not a re-dump) keeps duplicate keys, NaN and over-long integers visible to the spec parser.
    spec_text = text[text.index(":") + 1:text.rindex("}")].strip()
    if spec_text.startswith('"'):
        spec_text = json.loads(spec_text)
    try:
        NATIVE_WORK.check()
        spec = CustomTaskSpec.from_json(spec_text)
        with _SPEC_CHECK_LOCK:
            NATIVE_WORK.check()
            validate_gate(spec)
    except SpecError as exc:
        return 400, {"valid": False, "error": redact(str(exc))}
    return 200, _spec_payload(spec)


_display_open = False


def _open_display() -> None:
    """MuJoCo's first GL context registers an exit hook that closes the display. Exit hooks run last in, first out, so it
    would run while a preview is being drawn. Make that context now and register our wait again, after it."""
    global _display_open
    if _display_open:
        return
    try:
        mujoco.gl_context.GLContext(1, 1).free()
    except Exception:  # no GL: render_preview() reports it
        return
    atexit.register(NATIVE_WORK.close)
    _display_open = True


def _stopper(gone: Callable[[], bool]) -> Callable[[], None]:
    def check() -> None:
        if gone():
            raise Stopped
    return check


def spec_preview_response(payload: dict[str, Any], gone: Callable[[], bool] = lambda: False) -> tuple[int, dict[str, Any]]:
    """(status, payload) for `POST /api/spec/preview`, body `{"spec": <as in check>}`.

    Same parser and gate as `POST /api/spec/check`, then the start of an episode without a controller is drawn. The files
    are in PREVIEWS under `token`, which is null, with a reason in `preview_error`, when only the drawing failed. No model
    is called, nothing is registered, and a Menagerie robot that is not cached is refused, not downloaded.
    Raises Stopped, with nothing kept, soon after gone() is true: at the next step or frame, but not during the gate.
    """
    global _preview_gone
    if set(payload) - {"spec"}:
        return 400, {"error": "unknown field"}
    if "spec" not in payload:
        return 400, {"error": "missing spec"}
    raw = payload["spec"]
    check, give_up = _stopper(gone), time.monotonic() + STOPPED_WAIT_S
    while not _PREVIEW_LOCK.acquire(timeout=0.05):
        check()
        if not _preview_gone() or time.monotonic() > give_up:
            return 429, {"error": "another preview is being drawn; try again in a moment"}
    try:
        _preview_gone = gone
        check()
        NATIVE_WORK.check()
        spec = CustomTaskSpec.from_json(raw if isinstance(raw, str) else json.dumps(raw))
        reply = {**_spec_payload(spec), "gate": {"seeds": len(GATE_SEEDS), "passed_zero": 0}}
        _open_display()
        try:
            return 200, {**reply, "token": render_preview(spec, check=check).token}
        except PreviewError:  # raised only after the gate; fixed text: the real one may have a path
            return 200, {**reply, "token": None, "preview_error": "the task is valid, but its pictures could not be drawn on this server"}
    except SpecError as exc:
        check()
        return 400, {"valid": False, "error": redact(str(exc))}
    except RecursionError:
        return 400, {"error": "bad request"}
    finally:
        _PREVIEW_LOCK.release()


def spec_approve_response(root: Path, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """(status, payload) for `POST /api/spec/approve`, body `{"spec": <as in check>, "confirmed_spec_hash": <64 hex>}`.

    Saves the spec as `root/results/custom_specs/custom_<hash12>.json` after the same checks as `POST /api/spec/check`,
    if it is the one the user confirmed. The file name comes from the hash. Saving the same spec again changes nothing.
    """
    if set(payload) - {"spec", "confirmed_spec_hash"}:
        return 400, {"error": "unknown field"}
    for field in ("spec", "confirmed_spec_hash"):
        if field not in payload:
            return 400, {"error": f"missing {field}"}
    confirmed = payload["confirmed_spec_hash"]
    if not isinstance(confirmed, str) or not re.fullmatch(r"[0-9a-f]{64}", confirmed):
        return 400, {"error": "confirmed_spec_hash must be 64 lowercase hex digits"}
    raw = payload["spec"]
    dir_fd = None
    try:
        with _SPEC_CHECK_LOCK:
            NATIVE_WORK.check()
            spec = CustomTaskSpec.from_json(raw if isinstance(raw, str) else json.dumps(raw))
            if spec_hash(spec) != confirmed:
                return 409, {"error": "this spec does not have the confirmed hash. Draft the task again."}
            validate_gate(spec)
            name = custom_name(spec)
            dir_fd = _open_subdir_nofollow(Path(root), ("results", REGISTRY_SUBDIR), create=True)
            if dir_fd is None:
                raise OSError("results/custom_specs cannot be opened")
            names = {f for f in os.listdir(dir_fd) if _CUSTOM_FILE_RE.fullmatch(f)}
            if f"{name}.json" not in names and len(names) >= MAX_CUSTOM_TASKS:  # the task list would not show it
                return 409, {"error": f"results/custom_specs has {MAX_CUSTOM_TASKS} task files, the most that the web app lists. "
                                      "Delete some first."}
            register_spec(spec, Path("results") / REGISTRY_SUBDIR, dir_fd=dir_fd)
    except SpecError as exc:
        return 400, {"error": redact(str(exc))}
    except RecursionError:
        return 400, {"error": "bad request"}
    except (CustomTaskError, OSError):  # fixed text: the real one may have a path
        return 500, {"error": "the task could not be saved in results/custom_specs on the server"}
    finally:
        if dir_fd is not None:
            os.close(dir_fd)
    return 200, {"task_id": name, "spec_hash": confirmed}


def _saved_task_request(payload: dict[str, Any], *fields: str) -> str | None:
    """Why `payload` is not a request about one custom task with exactly these fields, or None if it is."""
    if set(payload) - set(fields):
        return "unknown field"
    for field in fields:
        if field not in payload:
            return f"missing {field}"
    if not isinstance(payload["task_id"], str) or not is_custom_name(payload["task_id"]):
        return "task_id must be the id of a saved custom task"
    return None


_NO_SAVED_TASK = (404, {"error": "no saved custom task has this id"})


def task_rename_response(root: Path, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """(status, payload) for `POST /api/tasks/rename`, body `{"task_id": <custom id>, "name": <text>}`; "" removes the name.

    The name goes into a file of its own beside the spec: the id is the hash of the spec, which must not change.
    """
    error = _saved_task_request(payload, "task_id", "name")
    if error:
        return 400, {"error": error}
    task_id = payload["task_id"]
    try:
        display = clean_display_name(payload["name"])
    except CustomTaskError as exc:
        return 400, {"error": str(exc)}
    dir_fd = _open_subdir_nofollow(Path(root), ("results", REGISTRY_SUBDIR))
    if dir_fd is None:
        return _NO_SAVED_TASK
    try:
        with _SPEC_CHECK_LOCK:  # also held to save and to delete a task
            NATIVE_WORK.check()
            try:
                read_registered_spec(task_id, Path("results") / REGISTRY_SUBDIR, dir_fd=dir_fd)
            except CustomTaskError:
                return _NO_SAVED_TASK
            write_display_name(dir_fd, task_id, display)
    except OSError:  # fixed text: the real one may have a path
        return 500, {"error": "the name could not be saved in results/custom_specs on the server"}
    finally:
        os.close(dir_fd)
    return 200, {"task_id": task_id, "name": display or None}


def task_delete_response(root: Path, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """(status, payload) for `POST /api/tasks/delete`, body `{"task_id": <custom id>}`. Runs of the task are left alone."""
    error = _saved_task_request(payload, "task_id")
    if error:
        return 400, {"error": error}
    dir_fd = _open_subdir_nofollow(Path(root), ("results", REGISTRY_SUBDIR))
    if dir_fd is None:
        return _NO_SAVED_TASK
    try:
        with _SPEC_CHECK_LOCK:
            if not delete_registered(dir_fd, payload["task_id"]):
                return _NO_SAVED_TASK
    except OSError:
        return 500, {"error": "the task could not be deleted from results/custom_specs on the server"}
    finally:
        os.close(dir_fd)
    return 200, {"task_id": payload["task_id"]}


def _published_verdicts(dir_fd: int) -> list[submissions.SubmissionVerdict] | None:
    """The verdicts in `index.json` of the open directory, None if there is no such file. Raises ValueError or OSError."""
    try:
        fd = os.open("index.json", os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("index.json is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            raw = fh.read(submissions.MAX_RESULT_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > submissions.MAX_RESULT_BYTES:
        raise ValueError("index.json is too large")
    return parse_verdicts_index(raw)


def publish_verdicts_response(root: Path, raw: bytes, mode: str = "merge") -> tuple[int, dict[str, Any]]:
    """(status, payload) for `POST /api/submissions/verdicts`; the body is the verdicts index itself.

    The index must be one that `robocoder leaderboard --verdicts` accepts. `merge` puts its verdicts into
    `root/results/verdicts/index.json` by submission name, and is refused if that file is there but cannot be read.
    `replace`, or a merge when nothing is published, saves the body byte for byte.
    """
    if mode not in ("merge", "replace"):
        return 400, {"error": "X-Publish-Mode must be merge or replace"}
    try:
        sent = parse_verdicts_index(raw)
    except ValueError as exc:
        return 400, {"error": redact(str(exc))[:300]}
    with _PUBLISH_LOCK:
        return _publish_verdicts(Path(root), raw, sent, mode)


def _publish_verdicts(root: Path, raw: bytes, sent: list[submissions.SubmissionVerdict], mode: str) -> tuple[int, dict[str, Any]]:
    text, reply = raw.decode("utf-8"), {"published": len(sent)}
    dir_fd = _open_subdir_nofollow(Path(root), ("results", "verdicts"), create=True)
    try:
        if dir_fd is None:
            raise OSError("results/verdicts cannot be opened")
        if mode == "merge":
            try:
                published = _published_verdicts(dir_fd)
            except (ValueError, OSError) as exc:  # the text of an OSError may have a path
                why = redact(str(exc))[:200] if isinstance(exc, ValueError) else "index.json cannot be opened"
                return 409, {"error": f"the published verdicts cannot be read, so nothing was merged ({why}). You can replace them instead."}
            verdicts, changes = merge_verdicts(published or [], sent)
            if published is not None:
                try:
                    text = verdicts_index_text(verdicts)
                except ValueError as exc:
                    return 409, {"error": f"the merged verdicts cannot be saved ({redact(str(exc))[:200]}). You can replace the published ones instead."}
                reply = {"published": len(verdicts)}
            reply |= changes
        _write_entry(dir_fd, "index.json", text)
    except (CustomTaskError, OSError):  # fixed text: the real one may have a path
        return 500, {"error": "the verdicts could not be saved in results/verdicts on the server"}
    finally:
        if dir_fd is not None:
            os.close(dir_fd)
    return 200, reply


def spec_draft_response(payload: dict[str, Any], keys: list[str], transport: Transport | None = None, *,
                        use_env_keys: bool = False, gone: Callable[[], bool] = lambda: False) -> tuple[int, dict[str, Any]]:
    """(status, payload) for `POST /api/spec/draft`, body `{"goal", "rig"?, "drafter"?, "model"?}`.

    Same drafter as `robocoder spec draft`, by default without an LLM. `keys` are the request's X-Api-Key headers. A
    model is called with one of them or, if there is none and `use_env_keys` is set, with the server's own key for the
    named drafter; never with a CLI login. A key never picks the drafter: without a named one, a request with a key is
    refused and one without a key is drafted by keywords, also when the server has keys. The reply is only a draft:
    nothing is registered or saved, and a Menagerie robot that is not cached is refused, not downloaded.
    Raises Stopped when gone() is true before the draft starts, after a model call (one in flight is not cut off, but no
    other follows) or at the end.
    """
    check = _stopper(gone)
    if set(payload) - {"goal", "rig", "drafter", "model"}:
        return 400, {"error": "unknown field"}
    if "goal" not in payload:
        return 400, {"error": "missing goal"}
    goal, rig, drafter, model = (payload.get(k) for k in ("goal", "rig", "drafter", "model"))
    if not isinstance(goal, str):
        return 400, {"error": "goal must be a string"}
    if rig is not None and not isinstance(rig, str):
        return 400, {"error": "rig must be a string"}
    if drafter not in (None, "keywords", *DEFAULT_MODELS):
        return 400, {"error": f"drafter must be one of keywords, {', '.join(DEFAULT_MODELS)}"}
    if model is not None and not (isinstance(model, str) and MODEL_RE.fullmatch(model)):
        return 400, {"error": "bad model"}
    if drafter is None and keys:  # never guess which provider gets the key
        return 400, {"error": f"name the drafter the api key is for: one of {', '.join(DEFAULT_MODELS)}"}
    completer = None
    if drafter in DEFAULT_MODELS:
        if use_env_keys and not keys:
            keys = [server_env_key(drafter)]

        def refuse_key(text: str, what: str) -> None:  # JSON-escaped, so the redaction in `send` does not see it
            if keys[0] in re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), text):
                raise RuntimeError(f"the {what} contained the api key")

        def _is_wrapped_error(raw: bytes) -> bool:
            if drafter != "openrouter":
                return False
            try:
                doc = json.loads(raw)
                return bool(isinstance(doc, dict) and (doc.get("error") or (doc.get("choices") or [{}])[0].get("error")))
            except (ValueError, AttributeError, LookupError, TypeError, RecursionError):
                return False

        def send(*request: Any) -> tuple[int, bytes]:
            status, raw = (transport or urllib_transport)(*request)
            redacted = redact_bytes(raw, keys)
            if status != 200 or _is_wrapped_error(redacted):
                refuse_key(redacted.decode("utf-8", errors="replace"), "provider's error")
            return status, redacted  # before HttpLlmAgent shortens an error, which could cut the key in two

        try:
            agent = HttpLlmAgent(drafter, model or DEFAULT_MODELS[drafter], keys[0] if len(keys) == 1 else "",
                                 transport=send, max_tokens=DRAFT_MAX_TOKENS)
        except ValueError:
            return 400, {"error": "missing or malformed api key"}

        def completer(system: str, user: str) -> str:
            check()
            NATIVE_WORK.pause()
            _SPEC_CHECK_LOCK.release()  # held by the `with` below for the gate; do not hold it while the model answers
            try:
                reply = complete_text(agent, system, user, timeout=DRAFT_TIMEOUT_S)
                refuse_key(reply, "model's reply")
                return reply
            finally:
                _SPEC_CHECK_LOCK.acquire()
                NATIVE_WORK.resume()
                check()

    try:
        with _SPEC_CHECK_LOCK:
            NATIVE_WORK.check()
            check()
            d = draft(goal, completer=completer, rig=rig)
    except DraftError as exc:
        return 400, {"error": redact(str(exc), keys)}
    except RuntimeError as exc:  # the provider call failed
        return 502, {"error": redact(str(exc), keys)}
    check()
    return 200, {**_spec_payload(d.spec), "source": d.source, "notes": d.notes}


def lerobot_export_response(root: Path, payload: dict[str, Any], out: IO[bytes]) -> tuple[int, dict[str, Any]]:
    """(status, payload) for `POST /api/export/lerobot`, body `{"run_id": "<id>"}`; on 200 the zip is in `out`.

    Same exporter and defaults as `robocoder export-lerobot results/controllers/<stem>.py`: the run's last attempt's
    controller is re-run in the sandbox on the visible seeds. `run_id` is only compared with the ids in `root/results`.
    """
    from robocoder.export_lerobot import SUPPORTED_TASKS, ExportError, export_controller
    from robocoder.leaderboard import load_results

    if set(payload) - {"run_id"}:
        return 400, {"error": "unknown field"}
    run_id = payload.get("run_id", "")
    if not isinstance(run_id, str):
        return 400, {"error": "run_id must be a string"}
    if not run_id:
        return 400, {"error": "missing run_id"}
    run = next((r for r in load_results(Path(root) / "results") if r.run_id == run_id), None)
    if run is None:
        return 404, {"error": "no saved run with that id in results/"}
    if run.task not in SUPPORTED_TASKS:
        return 400, {"error": f"only {', '.join(SUPPORTED_TASKS)} runs can be exported to LeRobot; this run is {run.task}"}
    code = run.attempts[-1].controller_code if run.attempts else ""
    if not code.strip():
        return 400, {"error": "this run has no controller to export"}
    if not _EXPORT_LOCK.acquire(blocking=False):
        return 429, {"error": "another export is running; try again in a moment"}
    try:
        with tempfile.TemporaryDirectory(prefix="robocoder_web_export_") as tmp:
            controller, dataset = Path(tmp) / "controller.py", Path(tmp) / "dataset"
            controller.write_text(code, encoding="utf-8")
            try:
                export_controller(controller, dataset)
            except ExportError as exc:
                return 400, {"error": redact(str(exc).replace(f"{tmp}/", ""))}
            name = f"{run.task}_{re.sub(r'[^A-Za-z0-9_-]+', '_', run_id)[:64]}_lerobot"
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
                for path in sorted(p for p in dataset.rglob("*") if p.is_file()):
                    zf.write(path, f"{name}/{path.relative_to(dataset).as_posix()}")
    finally:
        _EXPORT_LOCK.release()
    return 200, {"filename": f"{name}.zip"}
