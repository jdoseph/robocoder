"""Run manager behind `robocoder serve` POST /api/runs (slice 4 step 3; W3a FIFO queue).

One worker at a time (MuJoCo/EGL and hide_salt_env are process-wide), backed by a bounded FIFO queue (cap MAX_QUEUE=5,
then 429). The API key lives only on the HttpLlmAgent instance until its run completes or is cancelled: it is never
written to disk by this module, never logged, and every event/snapshot/error that leaves the manager goes through
redact_obj. A body with `"agent": "scripted"` is the keyless demo: the zero-action baseline, with no provider, model or
network, on the same queue and solve() path. Events are buffered (bounded) so an SSE client can resume with
Last-Event-ID. Runs write to .robocoder/playground_runs/<run_id>/ only, never to results/index.json.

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
import threading
import time
import weakref
from pathlib import Path
from typing import Any, Callable

from robocoder.redact import redact, redact_obj

MAX_EVENTS = 2000
MAX_ATTEMPTS = 8
MAX_QUEUE = 5
FINISHED_TTL_S = 3600.0
CLOSE_WAIT_S = 30.0  # an evaluation sees a cancel within a step or one MuJoCo call; this only bounds a hang
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")
RUN_ID_RE = re.compile(r"[0-9a-f]{48}")  # secrets.token_hex(24)
BODY_KEYS = {"task_id", "provider", "model", "max_attempts"}
DEMO_BODY_KEYS = {"task_id", "agent", "max_attempts"}
# event type -> fields that may leave the server (solve()'s own run_id stays internal; ids here are server-minted)
EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    "queued": ("position",),
    "run_started": ("task", "agent", "model", "max_attempts"),
    "attempt_started": ("attempt", "call"),
    "agent_done": ("attempt", "ok", "seconds", "input_tokens", "output_tokens", "cost_usd"),
    "eval_progress": ("attempt", "seed", "passed", "score", "index", "total"),
    "eval_done": ("attempt", "passed", "seconds", "seeds"),
    "attempt_finished": ("attempt", "passed", "score", "error", "message"),
    "cancelled": ("attempts_used",),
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


class RunError(Exception):
    """Carries an HTTP status and a fixed (non-echoing) reason."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status, self.reason = status, reason


class Run:
    def __init__(self, run_id: str, cancel_token: str, run_dir: Path, task: str, provider: str, model: str, max_attempts: int,
                 *, kind: str = "run", status: str = "running", position: int | None = None) -> None:
        self.id, self.cancel_token, self.dir = run_id, cancel_token, run_dir
        self.task, self.provider, self.model, self.max_attempts = task, provider, model, max_attempts
        self.kind = kind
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

    def snapshot(self) -> dict:
        with self.cond:
            return {"run_id": self.id, "kind": self.kind, "status": self.status, "position": self.position,
                    "task": self.task, "provider": self.provider, "model": self.model, "max_attempts": self.max_attempts,
                    "error": self.error, "summary": self.summary,
                    "events": len(self.events), "last_event_id": self.next_id - 1}


class RunManager:
    def __init__(self, root: Path, transport: Callable | None = None, render: bool = False,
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
    def validate(self, payload: dict) -> tuple[str, str, str, int]:
        from robocoder.agents.http_llm import ENDPOINTS
        from robocoder.tasks import TASKS
        demo = "agent" in payload
        if set(payload) - (DEMO_BODY_KEYS if demo else BODY_KEYS):
            raise RunError(400, "unknown field")
        if demo and payload["agent"] != "scripted":
            raise RunError(400, "unknown agent")
        task_id, provider, model = payload.get("task_id"), payload.get("provider"), payload.get("model")
        attempts = payload.get("max_attempts", 1 if demo else 3)  # the scripted agent never changes its controller
        if not isinstance(task_id, str) or task_id not in TASKS:
            raise RunError(400, "unknown task")
        if demo:
            provider, model = "scripted", "default"  # what the snapshot shows; "scripted" is never a valid provider in a body
        elif not isinstance(provider, str) or provider not in ENDPOINTS:
            raise RunError(400, "unknown provider")
        elif not isinstance(model, str) or not MODEL_RE.fullmatch(model):
            raise RunError(400, "bad model")
        if isinstance(attempts, bool) or not isinstance(attempts, int) or not 1 <= attempts <= MAX_ATTEMPTS:
            raise RunError(400, "bad max_attempts")
        return task_id, provider, model, attempts

    def start(self, payload: dict, api_key: str | None) -> Run:
        task_id, provider, model, attempts = self.validate(payload)
        if provider == "scripted":
            if api_key:
                raise RunError(400, "the scripted agent takes no api key")
            from robocoder.agents import make_agent
            agent = make_agent(provider, model)
        else:
            from robocoder.agents.http_llm import HttpLlmAgent
            try:
                agent = HttpLlmAgent(provider, model, api_key or "", transport=self.transport)
            except ValueError:
                raise RunError(400, "missing or malformed api key") from None
        self._expire()
        with self._lock:
            if self._closed:
                raise RunError(503, "server is shutting down")
            if self.active is None:
                status, pos = "running", None
            elif len(self._queue) < MAX_QUEUE:
                status, pos = "queued", len(self._queue) + 1
            else:
                raise RunError(429, "queue is full")
            run_id = secrets.token_hex(24)
            run = Run(run_id, secrets.token_hex(24), self._base / run_id,
                      task_id, provider, model, attempts, kind="run", status=status, position=pos)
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

        def on_event(ev: dict) -> None:
            if ev.get("type") in ("attempt_started", "agent_done"):  # solve() sends these right around the model call
                run.in_agent_call = ev["type"] == "attempt_started"
            fields = EVENT_FIELDS.get(ev.get("type", ""))
            if fields is None:
                return
            out = redact_obj({"type": ev["type"], **{k: ev[k] for k in fields if k in ev}}, key)
            # run_finished is held back until status and queue state have flipped: a client that reacts to it by
            # starting another run or fetching the snapshot must not see "running" or stale active_run_id
            (final.append if ev["type"] == "run_finished" else run.push)(out)

        status, error, summary = "error", None, None
        try:
            solve = self._solve
            if solve is None:
                from robocoder.loop import solve
            from robocoder.tasks import TASKS
            result = solve(TASKS[run.task], agent, run.max_attempts, run.dir / "work", results_dir=run.dir / "results",
                           render=self.render, on_event=on_event, cancel=run.cancel)
            summary = {"solved": result.solved, "attempts_used": result.attempts_used, "stopped_reason": result.stopped_reason}
            status = "cancelled" if result.stopped_reason == "cancelled" else "finished"
            if not final:
                final.append(redact_obj({"type": "run_finished", **summary}, key))
        except BaseException as exc:  # never echo the exception text: it may carry request data
            error = redact(type(exc).__name__, key)
            final[:] = [{"type": "run_finished", "solved": False, "stopped_reason": "server_error"}]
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


@atexit.register
def _close_managers() -> None:
    for manager in list(_MANAGERS):
        manager.close()
