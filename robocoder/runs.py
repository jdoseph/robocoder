"""Run manager behind `robocoder serve` POST /api/runs (slice 4 step 3).

One run at a time (a non-blocking semaphore: a second start is refused, MuJoCo/EGL and hide_salt_env are process-wide).
The API key lives only on the HttpLlmAgent instance of the worker thread: it is never written to disk by this module,
never logged, and every event/snapshot/error that leaves the manager goes through redact_obj. Events are buffered
(bounded) so an SSE client can resume with Last-Event-ID. Runs write to .robocoder/playground_runs/<run_id>/ only,
never to results/index.json."""
from __future__ import annotations

import math
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from robocoder.redact import redact, redact_obj

MAX_EVENTS = 2000
MAX_ATTEMPTS = 8
FINISHED_TTL_S = 3600.0
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")
BODY_KEYS = {"task_id", "provider", "model", "max_attempts"}
# event type -> fields that may leave the server (solve()'s own run_id stays internal; ids here are server-minted)
EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    "run_started": ("task", "agent", "model", "max_attempts"),
    "attempt_started": ("attempt", "call"),
    "agent_done": ("attempt", "ok", "seconds", "input_tokens", "output_tokens", "cost_usd"),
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
    def __init__(self, run_id: str, cancel_token: str, run_dir: Path, task: str, provider: str, model: str, max_attempts: int) -> None:
        self.id, self.cancel_token, self.dir = run_id, cancel_token, run_dir
        self.task, self.provider, self.model, self.max_attempts = task, provider, model, max_attempts
        self.status = "running"  # running | finished | cancelled | error
        self.error: str | None = None
        self.summary: dict[str, Any] | None = None
        self.cancel = threading.Event()
        self.cond = threading.Condition()
        self.events: list[tuple[int, dict]] = []
        self.next_id = 1
        self.finished_at: float | None = None
        self.thread: threading.Thread | None = None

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
        return self.status != "running"

    def events_after(self, last_id: int, timeout: float) -> tuple[list[tuple[int, dict]], bool]:
        """(events with id > last_id, run_is_done); waits up to timeout when nothing is new."""
        with self.cond:
            if not any(i > last_id for i, _ in self.events) and not self.done:
                self.cond.wait(timeout)
            return [(i, e) for i, e in self.events if i > last_id], self.done

    def snapshot(self) -> dict:
        with self.cond:
            return {"run_id": self.id, "status": self.status, "task": self.task, "provider": self.provider,
                    "model": self.model, "max_attempts": self.max_attempts, "error": self.error, "summary": self.summary,
                    "events": len(self.events), "last_event_id": self.next_id - 1}


class RunManager:
    def __init__(self, root: Path, transport: Callable | None = None, render: bool = False,
                 solve_fn: Callable | None = None) -> None:
        self.root = Path(root)
        self.transport = transport  # test seam: Python argument only, no CLI flag or env var
        self.render = render
        self._solve = solve_fn
        self._sem = threading.Semaphore(1)
        self._lock = threading.Lock()
        self.runs: dict[str, Run] = {}
        self.active: Run | None = None

    # --- lookup
    def get(self, run_id: str) -> Run | None:
        with self._lock:
            self._expire()
            return self.runs.get(run_id)

    def active_id(self) -> str | None:
        with self._lock:
            return self.active.id if self.active and not self.active.done else None

    def _expire(self) -> None:
        now = time.monotonic()
        for rid in [r.id for r in self.runs.values() if r.finished_at is not None and now - r.finished_at > FINISHED_TTL_S]:
            run = self.runs.pop(rid)
            shutil.rmtree(run.dir, ignore_errors=True)  # controller code, bundles and work/ must not pile up on disk

    # --- start
    def validate(self, payload: dict) -> tuple[str, str, str, int]:
        from robocoder.agents.http_llm import ENDPOINTS
        from robocoder.tasks import TASKS
        if set(payload) - BODY_KEYS:
            raise RunError(400, "unknown field")
        task_id, provider, model = payload.get("task_id"), payload.get("provider"), payload.get("model")
        attempts = payload.get("max_attempts", 3)
        if not isinstance(task_id, str) or task_id not in TASKS:
            raise RunError(400, "unknown task")
        if not isinstance(provider, str) or provider not in ENDPOINTS:
            raise RunError(400, "unknown provider")
        if not isinstance(model, str) or not MODEL_RE.fullmatch(model):
            raise RunError(400, "bad model")
        if isinstance(attempts, bool) or not isinstance(attempts, int) or not 1 <= attempts <= MAX_ATTEMPTS:
            raise RunError(400, "bad max_attempts")
        return task_id, provider, model, attempts

    def start(self, payload: dict, api_key: str | None) -> Run:
        task_id, provider, model, attempts = self.validate(payload)
        from robocoder.agents.http_llm import HttpLlmAgent
        try:
            agent = HttpLlmAgent(provider, model, api_key or "", transport=self.transport)
        except ValueError:
            raise RunError(400, "missing or malformed api key") from None
        if not self._sem.acquire(blocking=False):
            raise RunError(429, "another run is active")
        try:
            run_id = secrets.token_hex(24)
            run = Run(run_id, secrets.token_hex(24), self.root / ".robocoder" / "playground_runs" / run_id,
                      task_id, provider, model, attempts)
            for d in (run.dir.parent.parent, run.dir.parent):  # .robocoder/ and playground_runs/: run ids are capabilities
                d.mkdir(exist_ok=True, mode=0o700)
                os.chmod(d, 0o700)
            run.dir.mkdir(mode=0o700)
            run.thread = threading.Thread(target=self._work, args=(run, agent), name=f"run-{run_id[:8]}", daemon=True)
            with self._lock:
                self._expire()
                self.runs[run_id] = run
                self.active = run
            try:
                run.thread.start()
            except BaseException:
                with self._lock:
                    self.runs.pop(run_id, None)
                    self.active = None
                raise
        except BaseException:
            self._sem.release()
            raise
        return run

    def cancel(self, run: Run, token: str) -> bool:
        if not secrets.compare_digest(token.encode("utf-8", "replace"), run.cancel_token.encode()):
            return False
        run.cancel.set()
        return True

    # --- worker
    def _work(self, run: Run, agent: Any) -> None:
        key = agent.secrets
        solve = self._solve
        if solve is None:
            from robocoder.loop import solve
        from robocoder.tasks import TASKS

        final: list[dict] = []

        def on_event(ev: dict) -> None:
            fields = EVENT_FIELDS.get(ev.get("type", ""))
            if fields is None:
                return
            out = redact_obj({"type": ev["type"], **{k: ev[k] for k in fields if k in ev}}, key)
            # run_finished is held back until status/semaphore have flipped: a client that reacts to it by
            # starting another run or fetching the snapshot must not see "running" or get a 429
            (final.append if ev["type"] == "run_finished" else run.push)(out)

        status, error, summary = "error", None, None
        try:
            result = solve(TASKS[run.task], agent, run.max_attempts, run.dir / "work", results_dir=run.dir / "results",
                           render=self.render, on_event=on_event, cancel=run.cancel)
            summary = {"solved": result.solved, "attempts_used": result.attempts_used, "stopped_reason": result.stopped_reason}
            status = "cancelled" if result.stopped_reason == "cancelled" else "finished"
        except BaseException as exc:  # never echo the exception text: it may carry request data
            error = redact(type(exc).__name__, key)
            final[:] = [{"type": "run_finished", "solved": False, "stopped_reason": "server_error"}]
        finally:
            with run.cond:  # status flips and the semaphore frees together, so "done" implies "can start another"
                run.status, run.error, run.summary = status, error, summary
                run.finished_at = time.monotonic()
                for ev in final:  # same acquisition (cond is reentrant): no reader sees "done" without run_finished
                    run.push(ev)
                self._sem.release()
                run.cond.notify_all()
