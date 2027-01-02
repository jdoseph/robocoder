"""Run manager behind `robocoder serve` POST /api/runs (slice 4 step 3; W3a FIFO queue).

One worker at a time (MuJoCo/EGL and hide_salt_env are process-wide), backed by a bounded FIFO queue (cap MAX_QUEUE=5,
then 429). The API key lives only on the HttpLlmAgent instance until its run completes or is cancelled: it is never
written to disk by this module, never logged, and every event/snapshot/error that leaves the manager goes through
redact_obj. A body with `"agent": "scripted"` is the keyless demo: the zero-action baseline, with no provider, model or
network, on the same queue and solve() path. `"agent": "claude"` or another of CLI_AGENTS starts that CLI with the host's own login, no
API key, and the `robocoder run` defaults (jail auto, which refuses to start without bwrap or, on macOS, sandbox-exec, and the egress allowlist);
neither can be changed by a request. A body may name several `tasks` and `trials`: one job runs them all in order. Events are buffered (bounded) so an SSE client can resume with
Last-Event-ID. Each graded attempt is drawn: its attempt_finished event has `clip`, the number of an MP4 that
GET /api/runs/<id>/clips/<n> sends (an animated GIF, with `clip_gif`, when ffmpeg made none), or `no_clip`, the reason in plain words.
Every attempt_finished event has `output`, the number of the model output (robocoder/model_output.py) that
GET /api/runs/<id>/outputs/<n> sends. Runs write to .robocoder/playground_runs/<run_id>/ only, never to results/index.json.

Cleanup: a new manager deletes run dirs left by an earlier process, unless another live server holds the flock on
playground_runs/. After that expiry is lazy: there is no timer, so a finished run stays listed and on disk past
FINISHED_TTL_S until the next get() or start().

Exit: every manager is closed by an atexit hook, see RunManager.close()."""
from __future__ import annotations

import atexit
from collections import deque
import fcntl
import math
import os
import re
import secrets
import shutil
import sys
import threading
import time
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from robocoder.agents.models import resolve_model
from robocoder.redact import redact, redact_obj
from robocoder.types import EpisodeReport, TaskSpec

MAX_EVENTS = 2000
MAX_ATTEMPTS = 8
MAX_TRIALS = 8
MAX_QUEUE = 5
FINISHED_TTL_S = 3600.0
CLOSE_WAIT_S = 30.0  # an evaluation sees a cancel within a step or one MuJoCo call; this only bounds a hang
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")
RUN_ID_RE = re.compile(r"[0-9a-f]{48}")  # secrets.token_hex(24)
BODY_KEYS = {"kind", "task_id", "tasks", "trials", "max_attempts"}  # what every kind "run" body may have; by who solves it:
HTTP_BODY_KEYS = BODY_KEYS | {"provider", "model"}
CLI_AGENTS = ("claude", "agy", "grok", "codex", "gemini", "cursor", "aider")  # the last four are agents/*.toml files
AGENT_BODY_KEYS = {"scripted": BODY_KEYS | {"agent"}, **dict.fromkeys(CLI_AGENTS, BODY_KEYS | {"agent", "model"})}
TRY_OUT_KEYS = {"kind", "task_id", "provider", "model", "max_attempts"}
# event type -> fields that may leave the server (solve()'s own run_id stays internal; ids here are server-minted)
EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    "queued": ("position",),
    "run_started": ("task", "tasks", "trials", "agent", "model", "max_attempts"),
    "trial_started": ("agent", "model", "max_attempts"),
    "attempt_started": ("attempt", "call"),
    "agent_done": ("attempt", "ok", "seconds", "input_tokens", "output_tokens", "cost_usd"),
    "eval_progress": ("attempt", "seed", "passed", "score", "index", "total"),
    "eval_done": ("attempt", "passed", "seconds", "seeds"),
    "attempt_finished": ("attempt", "passed", "score", "error", "message", "cause", "clip", "clip_gif", "clip_seed", "clip_seed_passed", "no_clip", "output"),
    "cancelled": ("attempts_used",),
    "trial_finished": ("solved", "attempts_used", "stopped_reason"),
    "run_finished": ("solved", "attempts_used", "stopped_reason"),
}


def _finite(obj):
    """Non-finite floats become None: NaN/Infinity are not JSON and would break the browser's JSON.parse."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    return obj


def explain_no_clip(error: str | None) -> dict[str, str]:
    """Why a graded attempt has no clip and what to do, for the page. `error`: the render error; None when drawing worked."""
    again = "start robocoder serve again, then start a new run."
    if error is None and shutil.which("ffmpeg") is None and not _has_imageio_ffmpeg():
        return {"headline": "This computer has no ffmpeg, the program that makes the video file.",
                "fix": f"Install it (Debian or Ubuntu: sudo apt install ffmpeg), {again}", "detail": ""}
    if error is None:
        return {"headline": "The video file could not be made from the pictures.",
                "fix": f"Check that the disk is not full and that ffmpeg works, {again}", "detail": ""}
    gl = os.environ.get("MUJOCO_GL", "").strip().lower()
    wrong = next((name for name in ("MUJOCO_EGL_DEVICE_ID", "PYOPENGL_PLATFORM") if name in error), None)
    if gl in ("disable", "disabled", "off", "false", "0"):
        headline, fix = f"Drawing is turned off on this server (MUJOCO_GL={gl}).", "Start robocoder serve again without MUJOCO_GL, then start a new run."
    elif wrong:
        headline, fix = f"The setting {wrong} does not fit this computer.", f"Start robocoder serve again without {wrong}, then start a new run."
    elif re.search(r"EGL|GLContext|OpenGL|GLError|gladLoad|OSMesa|GLFW", error, re.IGNORECASE):
        headline = f"This computer has no working graphics driver for drawing (MUJOCO_GL={gl or 'not set'})."
        fix = (f"Install one (Debian or Ubuntu: sudo apt install libegl1 libegl-mesa0), {again}" if gl == "egl" and sys.platform == "linux"
               else f"Set MUJOCO_GL to a renderer that works here (egl on Linux, cgl or glfw on macOS), {again}")
    else:
        headline, fix = "The video could not be drawn.", "Open the details for the exact error."
    return {"headline": headline, "fix": fix, "detail": re.sub(r"(?<=['\"])/[^'\"]*/|(?<![\w/.])/(?:[^\s'\"/]+/)+", "", error)}  # file names, no directories


def _has_imageio_ffmpeg() -> bool:
    try:
        import imageio_ffmpeg  # solve() prefers its ffmpeg

        imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError):  # RuntimeError: installed, but it finds no binary (#141)
        return False
    return True


class RunError(Exception):
    """Carries an HTTP status and a fixed (non-echoing) reason."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status, self.reason = status, reason


def is_try_out(payload: dict) -> bool:
    """One HTTP-LLM run of one task: the only start a server with --allow-non-loopback accepts. Anything else, a field or
    kind added later included, is refused there until it is listed here."""
    return payload.get("kind", "run") == "run" and set(payload) <= TRY_OUT_KEYS


@dataclass(frozen=True)
class RunRequest:
    """A validated POST /api/runs body of kind "run". `provider` is the agent name when an agent, not a provider, solves it."""
    tasks: tuple[str, ...]
    trials: int
    provider: str
    model: str
    max_attempts: int


class Run:
    def __init__(self, run_id: str, cancel_token: str, run_dir: Path, task: str, provider: str, model: str, max_attempts: int,
                 *, kind: str = "run", status: str = "running", position: int | None = None,
                 tasks: tuple[str, ...] = (), trials: int = 1,
                 custom: dict[str, TaskSpec] | None = None) -> None:
        self.id, self.cancel_token, self.dir = run_id, cancel_token, run_dir
        self.task, self.provider, self.model, self.max_attempts = task, provider, model, max_attempts
        self.kind = kind
        self.tasks, self.trials = tasks or (task,), trials  # `task` is the first of them
        self.custom = custom or {}  # the custom ones of `tasks`, loaded once: a saved file may change before the run starts
        self.status = status  # queued | running | finished | cancelled | error
        self.position: int | None = position
        self.error: str | None = None
        self.summary: dict[str, Any] | None = None
        self.cancel = threading.Event()
        self.cond = threading.Condition()
        self.events: list[tuple[int, dict]] = []
        self.next_id = 1
        self.finished_at: float | None = None
        self.thread: threading.Thread | None = None
        self.clips: list[Path] = []  # clip n of the events is clips[n - 1]
        self.outputs: list[Path] = []  # model output n of the events is outputs[n - 1]
        self.in_agent_call = False  # solve() is waiting for the model, not simulating

    def push(self, event: dict) -> None:
        event = _finite(event)
        with self.cond:
            self.events.append((self.next_id, event))
            self.next_id += 1
            if len(self.events) > MAX_EVENTS:
                del self.events[: len(self.events) - MAX_EVENTS]
            self.cond.notify_all()

    @property
    def done(self) -> bool:
        return self.status not in ("queued", "running")

    def events_after(self, last_id: int, timeout: float) -> tuple[list[tuple[int, dict]], bool]:
        """(events with id > last_id, run_is_done); waits up to timeout when nothing is new."""
        with self.cond:
            if not any(i > last_id for i, _ in self.events) and not self.done:
                self.cond.wait(timeout)
            return [(i, e) for i, e in self.events if i > last_id], self.done

    def clip_fields(self, out_dir: Path, solve_id: str, attempt: int) -> dict[str, Any]:
        """The clip that solve() saved for a graded attempt, or why there is none."""
        from robocoder.loop import pick_clip_seed
        try:
            report = EpisodeReport.from_json((out_dir / f"attempt_{attempt}" / "eval" / "report.json").read_text(encoding="utf-8"))
            chosen = pick_clip_seed(report)
        except (OSError, ValueError, TypeError, KeyError):
            return {"no_clip": explain_no_clip("The report of this attempt could not be read.")}
        if chosen is None:
            error = next((s.render_error for s in report.seeds if s.render_error), None)
            if error is None:  # it failed while it was loaded
                return {"no_clip": {"headline": "The controller stopped before its first step, so there is nothing to show.", "fix": "", "detail": ""}}
            return {"no_clip": explain_no_clip(error)}
        path = self.dir / "results" / "clips" / f"{solve_id}_a{attempt}.mp4"
        try:
            playable = b"moov" in path.read_bytes()  # the index of an MP4: a file that ffmpeg did not finish has none
        except OSError:
            playable = False
        extra = {}
        if not playable:  # the GIF it is made from is there: solve() copied it with the workdir
            gif = Path(chosen.gif)
            path, extra = out_dir / f"attempt_{attempt}" / "eval" / gif.parent.name / gif.name, {"clip_gif": True, "no_clip": explain_no_clip(None)}
        self.clips.append(path)
        return {"clip": len(self.clips), "clip_seed": chosen.seed, "clip_seed_passed": chosen.passed, **extra}

    def snapshot(self) -> dict:
        with self.cond:
            return {"run_id": self.id, "kind": self.kind, "status": self.status, "position": self.position,
                    "task": self.task, "tasks": list(self.tasks), "trials": self.trials, "provider": self.provider, "model": self.model, "max_attempts": self.max_attempts,
                    "error": self.error, "summary": self.summary,
                    "events": len(self.events), "last_event_id": self.next_id - 1}


class RunManager:
    def __init__(self, root: Path, transport: Callable | None = None, render: bool = True,
                 solve_fn: Callable | None = None) -> None:
        self.root = Path(root)
        self.transport = transport  # test seam: Python argument only, no CLI flag or env var
        self.render = render
        self._solve = solve_fn
        self._lock = threading.Lock()
        self.runs: dict[str, Run] = {}
        self.active: Run | None = None
        self._queue: deque[tuple[Run, Any]] = deque()
        self._worker: threading.Thread | None = None
        self._base = self.root / ".robocoder" / "playground_runs"
        self._base_fd: int | None = None  # holds a shared flock on _base while this manager lives
        self._closed = False
        self._sweep_leftovers()
        _MANAGERS.add(self)
        if render:
            # The first renderer registers an exit hook that closes the display. Make it now, and move our hook behind it:
            # the last one registered runs first, so the worker has stopped drawing by then.
            from robocoder.webapi import _open_display
            _open_display()
            atexit.unregister(_close_managers)
            atexit.register(_close_managers)

    def close(self, timeout: float = CLOSE_WAIT_S) -> None:
        """Refuse new runs, cancel all current ones and wait until the worker is out of MuJoCo.

        Needed before the interpreter finalizes: CPython then ends a daemon thread with pthread_exit() when it asks for
        the GIL, and unwinding MuJoCo's C++ frames that way segfaults (#121, #122). A pending model call is not waited
        for: it can take minutes, has no such frames, and solve() checks the cancel before it evaluates the reply."""
        with self._lock:
            self._closed = True
            pending, worker = list(self.runs.values()), self._worker
        for run in pending:
            if not run.done:
                self.cancel(run, run.cancel_token)
        deadline = time.monotonic() + timeout
        while worker is not None and worker.is_alive() and time.monotonic() < deadline:
            active = self.active  # read each time: a queued run may have been promoted just before the cancels
            if active is not None and active.in_agent_call:
                return
            worker.join(0.02)

    # --- cleanup
    def _hold_base(self, fd: int) -> None:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
        except OSError:  # no flock on this filesystem: every sweep there fails its own lock and deletes nothing
            pass
        self._base_fd = fd
        weakref.finalize(self, os.close, fd)

    def _sweep_leftovers(self) -> None:
        """Delete run dirs of earlier processes. Skipped when the base is a symlink or another live server uses it."""
        if self._base.parent.is_symlink():
            return
        try:
            fd = os.open(self._base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:  # nothing there yet, or not a real directory
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with os.scandir(fd) as entries:
                stale = [e.name for e in entries if RUN_ID_RE.fullmatch(e.name) and e.is_dir(follow_symlinks=False)]
            for name in stale:
                shutil.rmtree(name, ignore_errors=True, dir_fd=fd)
        except OSError:  # locked by a live server, or unreadable: leave everything alone
            pass
        self._hold_base(fd)

    # --- lookup
    def get(self, run_id: str) -> Run | None:
        self._expire()
        with self._lock:
            return self.runs.get(run_id)

    def active_id(self) -> str | None:
        with self._lock:
            return self.active.id if self.active and self.active.status == "running" else None

    def _expire(self) -> None:
        now = time.monotonic()
        with self._lock:
            expired = [r for r in self.runs.values() if r.finished_at is not None and now - r.finished_at > FINISHED_TTL_S]
            for run in expired:
                del self.runs[run.id]
        for run in expired:  # outside the lock: a big delete must not stall the queue
            shutil.rmtree(run.dir, ignore_errors=True)  # controller code, bundles and work/ must not pile up on disk

    def _update_positions_locked(self) -> None:
        for idx, (queued_run, _) in enumerate(self._queue, start=1):
            with queued_run.cond:
                if queued_run.position != idx:
                    queued_run.position = idx
                    queued_run.push({"type": "queued", "position": idx})

    # --- start
    def validate(self, payload: dict) -> RunRequest:
        from robocoder.agents.http_llm import ENDPOINTS
        from robocoder.customtasks import is_custom_name
        from robocoder.tasks import TASKS
        if payload.get("kind", "run") != "run":  # the only kind so far; each new one brings its own field whitelist
            raise RunError(400, "unknown kind")
        agent = payload.get("agent")
        if "agent" in payload and (not isinstance(agent, str) or agent not in AGENT_BODY_KEYS):
            raise RunError(400, "unknown agent")
        if set(payload) - (AGENT_BODY_KEYS[agent] if agent else HTTP_BODY_KEYS):
            raise RunError(400, "unknown field")
        if "tasks" in payload:
            if "task_id" in payload:
                raise RunError(400, "pass task_id or tasks, not both")
            tasks = payload["tasks"]
            if not isinstance(tasks, list) or not tasks:
                raise RunError(400, "bad tasks")
        else:
            tasks = [payload.get("task_id")]
        if any(not isinstance(t, str) or not (t in TASKS or is_custom_name(t)) for t in tasks):
            raise RunError(400, "unknown task")
        if len(set(tasks)) != len(tasks):
            raise RunError(400, "bad tasks")
        provider = agent or payload.get("provider")  # an agent name is never a valid provider in a body
        model = payload.get("model", resolve_model(agent, "default") if agent else None)
        if not agent and (not isinstance(provider, str) or provider not in ENDPOINTS):
            raise RunError(400, "unknown provider")
        if not isinstance(model, str) or not MODEL_RE.fullmatch(model):
            raise RunError(400, "bad model")
        attempts = payload.get("max_attempts", 1 if agent == "scripted" else 3)  # it never changes its controller
        if isinstance(attempts, bool) or not isinstance(attempts, int) or not 1 <= attempts <= MAX_ATTEMPTS:
            raise RunError(400, "bad max_attempts")
        trials = payload.get("trials", 1)
        if isinstance(trials, bool) or not isinstance(trials, int) or not 1 <= trials <= MAX_TRIALS:
            raise RunError(400, "bad trials")
        return RunRequest(tuple(tasks), trials, provider, model, attempts)

    def _check_room_locked(self) -> None:
        if self._closed:
            raise RunError(503, "server is shutting down")
        if self.active is not None and len(self._queue) >= MAX_QUEUE:
            raise RunError(429, "queue is full")

    def _load_custom(self, tasks: tuple[str, ...]) -> dict[str, TaskSpec]:
        from robocoder.tasks import TASKS
        from robocoder.webapi import load_custom_task
        names = [name for name in tasks if name not in TASKS]
        if names:
            with self._lock:
                self._check_room_locked()  # loading simulates episodes: not for a run that cannot start
        custom = {}
        for name in names:
            task = load_custom_task(self.root, name)
            if task is None:
                raise RunError(400, "unknown task")
            custom[name] = task
        return custom

    def start(self, payload: dict, api_key: str | None) -> Run:
        request = self.validate(payload)
        if request.provider in AGENT_BODY_KEYS:
            if api_key:
                raise RunError(400, f"the {request.provider} agent takes no api key")
            from robocoder.agents import make_agent
            try:
                agent = make_agent(request.provider, request.model)  # default jail and egress, as in `robocoder run`
            except KeyError:  # its agents/*.toml is gone or not valid; the real text can have a path
                raise RunError(400, "unknown agent") from None
        else:
            from robocoder.agents.http_llm import HttpLlmAgent
            try:
                agent = HttpLlmAgent(request.provider, request.model, api_key or "", transport=self.transport)
            except ValueError:
                raise RunError(400, "missing or malformed api key") from None
        custom = self._load_custom(request.tasks)
        self._expire()
        with self._lock:
            self._check_room_locked()
            status, pos = ("running", None) if self.active is None else ("queued", len(self._queue) + 1)
            run_id = secrets.token_hex(24)
            run = Run(run_id, secrets.token_hex(24), self._base / run_id,
                      request.tasks[0], request.provider, request.model, request.max_attempts, kind="run", status=status,
                      position=pos, tasks=request.tasks, trials=request.trials, custom=custom)
            try:
                for d in (run.dir.parent.parent, run.dir.parent):  # .robocoder/ and playground_runs/: run ids are capabilities
                    d.mkdir(exist_ok=True, mode=0o700)
                    os.chmod(d, 0o700)
                if self._base_fd is None:
                    self._hold_base(os.open(self._base, os.O_RDONLY | os.O_DIRECTORY))
                run.dir.mkdir(mode=0o700)
            except BaseException:
                shutil.rmtree(run.dir, ignore_errors=True)
                raise
            if status == "running":
                # the agent travels in a one-item box the worker empties: Thread args would pin its key for the whole drain
                worker = threading.Thread(target=self._worker_loop, args=(run, [agent]), name=f"run-{run_id[:8]}", daemon=True)
                run.thread = worker
                self.runs[run_id] = run
                self.active = run
                self._worker = worker
                try:
                    worker.start()
                except BaseException:
                    self.runs.pop(run_id, None)
                    self.active = None
                    self._worker = None
                    shutil.rmtree(run.dir, ignore_errors=True)
                    raise
            else:
                run.push({"type": "queued", "position": pos})
                self.runs[run_id] = run
                self._queue.append((run, agent))
        return run

    def cancel(self, run: Run, token: str) -> bool:
        if not secrets.compare_digest(token.encode("utf-8", "replace"), run.cancel_token.encode()):
            return False
        with self._lock:
            for idx, (queued_run, _) in enumerate(self._queue):
                if queued_run is run:
                    del self._queue[idx]
                    run.cancel.set()
                    with run.cond:
                        run.status = "cancelled"
                        run.position = None
                        run.summary = {"solved": False, "attempts_used": 0, "stopped_reason": "cancelled"}
                        run.finished_at = time.monotonic()
                        run.push({"type": "cancelled", "attempts_used": 0})
                        run.push({"type": "run_finished", "solved": False, "attempts_used": 0, "stopped_reason": "cancelled"})
                        run.cond.notify_all()
                    self._update_positions_locked()
                    return True
        run.cancel.set()
        return True

    # --- worker
    def _execute(self, run: Run, agent: Any) -> tuple[str, str | None, dict[str, Any] | None, list[dict]]:
        key = tuple(getattr(agent, "secrets", ()))  # the scripted agent has none
        final: list[dict] = []
        jobs = [(task, trial) for task in run.tasks for trial in range(run.trials)]
        many = len(jobs) > 1
        rows: list[dict[str, Any]] = []
        where: dict[str, Any] = {}  # with several jobs: the task and trial that each event belongs to
        renamed = {"run_started": "trial_started", "run_finished": "trial_finished"} if many else {}

        out_dir, solve_id = run.dir / "work", ""

        def on_event(ev: dict) -> None:
            nonlocal solve_id
            if ev.get("type") == "run_started":
                solve_id = str(ev.get("run_id", ""))
            if ev.get("type") == "attempt_finished" and self.render and not ev.get("error"):  # an error: nothing was graded
                ev = {**ev, **run.clip_fields(out_dir, solve_id, ev["attempt"])}
            if ev.get("type") == "attempt_finished" and ev.get("model_output"):
                run.outputs.append(out_dir / ev["model_output"])
                ev = {**ev, "output": len(run.outputs)}
            if ev.get("type") in ("attempt_started", "agent_done"):  # solve() sends these right around the model call
                run.in_agent_call = ev["type"] == "attempt_started"
            kind = renamed.get(ev.get("type", ""), ev.get("type", ""))
            fields = EVENT_FIELDS.get(kind)
            if fields is None:
                return
            out = redact_obj({"type": kind, **where, **{k: ev[k] for k in fields if k in ev}}, key)
            # run_finished is held back until status and queue state have flipped: a client that reacts to it by
            # starting another run or fetching the snapshot must not see "running" or stale active_run_id
            (final.append if kind == "run_finished" else run.push)(out)

        status, error, summary = "error", None, None
        try:
            solve = self._solve
            if solve is None:
                from robocoder.loop import solve
            from robocoder.tasks import TASKS
            if many:
                run.push(redact_obj({"type": "run_started", "task": run.task, "tasks": list(run.tasks), "trials": run.trials,
                                     "agent": agent.name, "model": agent.model, "max_attempts": run.max_attempts}, key))
            for task, trial in jobs:
                if many:
                    where.update(task=task, trial=trial)
                    out_dir = run.dir / "work" / f"{task}_t{trial}"
                result = solve(run.custom.get(task) or TASKS[task], agent, run.max_attempts, out_dir,
                               results_dir=run.dir / "results", render=self.render, on_event=on_event, cancel=run.cancel,
                               **({"trial": trial} if many else {}))
                rows.append({"task": task, "trial": trial, "solved": result.solved, "attempts_used": result.attempts_used,
                             "stopped_reason": result.stopped_reason})
                if result.stopped_reason == "cancelled":
                    break  # any other incomplete trial does not stop the rest, as in `robocoder run`
            reasons = [r["stopped_reason"] for r in rows if r["stopped_reason"] and not r["solved"]]
            stopped = "cancelled" if "cancelled" in reasons else reasons[0] if reasons else rows[-1]["stopped_reason"]
            summary = {"solved": all(r["solved"] for r in rows), "attempts_used": sum(r["attempts_used"] for r in rows),
                       "stopped_reason": stopped}
            status = "cancelled" if stopped == "cancelled" else "finished"
            if not final:
                final.append(redact_obj({"type": "run_finished", **summary}, key))
            if many:
                summary["results"] = rows
        except BaseException as exc:  # never echo the exception text: it may carry request data
            error = redact(type(exc).__name__, key)
            final[:] = [{"type": "run_finished", "solved": False, "stopped_reason": "server_error"}]
            if many:  # the trials before the crash did finish
                summary = {"solved": False, "attempts_used": sum(r["attempts_used"] for r in rows),
                           "stopped_reason": "server_error", "results": rows}
        return status, error, summary, final

    def _worker_loop(self, run: Run, box: list[Any]) -> None:
        cur: Run | None = run
        while cur is not None:
            status, error, summary, final = self._execute(cur, box.pop())  # no reference to the API key outlives the call
            with self._lock:  # a client reacting to run_finished blocks here until the queue has advanced
                with cur.cond:
                    cur.status, cur.error, cur.summary = status, error, summary
                    cur.finished_at = time.monotonic()
                    for ev in final:  # same acquisition (cond is reentrant): no reader sees "done" without run_finished
                        cur.push(ev)
                    cur.cond.notify_all()
                if self._queue:
                    cur, agent = self._queue.popleft()
                    box.append(agent)
                    del agent
                    self.active = cur
                    cur.thread = self._worker
                    with cur.cond:
                        cur.status, cur.position = "running", None
                        cur.cond.notify_all()
                    self._update_positions_locked()
                else:
                    cur = self.active = self._worker = None


_MANAGERS: weakref.WeakSet[RunManager] = weakref.WeakSet()

# Exit hooks run last in, first out. weakref.finalize adds its own with the first finalizer, and that one deletes every
# TemporaryDirectory and compiled task. Have it added now, so that the worker, which uses them, is stopped before it.
weakref.finalize(RunManager, int)


@atexit.register
def _close_managers() -> None:
    for manager in list(_MANAGERS):
        manager.close()
