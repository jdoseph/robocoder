"""`robocoder suite SUITE.toml`: resumable agent/task job lists with a crash-safe state file."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import tomllib
import uuid
from datetime import datetime, timezone
from pathlib import Path

from robocoder.agents.models import resolve_model
from robocoder.customtasks import CustomTaskError, registry_for_results, resolve_task
from robocoder.tasks import TASKS
from robocoder.webrules import refusal

ARM_OFF = "/nomem"
NO_WEB = "/noweb"
DEFAULTS = {"max_attempts": 4, "timeout": None, "trials": 1, "model": "default", "jail": "auto", "heldout_round": None, "attempt_memory": None, "no_web": False}


def job_key(agent: str, model: str, task: str, trial: int, max_attempts: int = DEFAULTS["max_attempts"], heldout_round: str | None = None, attempt_memory: bool = True,
            no_web: bool = False) -> str:
    """State/lock key. The memory-on arm keeps the original key (old state files stay readable);
    the --no-attempt-memory arm gets a `/nomem` suffix so the two ablation arms never share a record,
    and a job under the no-web rule a `/noweb` suffix."""
    return f"{agent}/{model}/{task}/{trial}/a{max_attempts}/{heldout_round or 'public'}" + ("" if attempt_memory else ARM_OFF) + (NO_WEB if no_web else "")


def arm_of(job: dict, cli_default: bool = True) -> bool:
    """Effective attempt-memory arm: the job's own TOML value if set, else the CLI/default."""
    v = job.get("attempt_memory")
    return cli_default if v is None else v


def _jk(job: dict, heldout_cfg, cli_arm: bool = True) -> str:
    """Key from the *resolved* held-out round (CLI/suite value, else ROBOCODER_HELDOUT_ROUND, else the
    default round when a salt is configured; None -> "public" without a salt)."""
    return job_key(job["agent"], job["model"], job["task"], job["trial"], job["max_attempts"], heldout_cfg.round_id, arm_of(job, cli_arm), job.get("no_web", False))


def _legacy_key(key: str, job: dict) -> str | None:
    """Key older state files used for a job with an explicit round (raw value, even without a salt)."""
    if key.endswith((ARM_OFF, NO_WEB)):
        return None  # these have no legacy records (old files never separated them)
    raw = job["heldout_round"]
    legacy = key.rsplit("/", 1)[0] + "/" + raw if raw else None
    return legacy if legacy and legacy != key else None


def _rec_of(jobs: dict, key: str, job: dict) -> dict:
    legacy = _legacy_key(key, job)
    return jobs.get(key) or (jobs.get(legacy) if legacy else None) or {}


def _int(path, name, v):
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise ValueError(f"{path}: '{name}' must be an integer >= 1, got {v!r}")
    return v


def load_suite(path: Path, results_dir: Path = Path("results")) -> list[dict]:
    """Expand a suite TOML into (agent, model, task, trial) job dicts (defaults + per-job overrides)."""
    from robocoder.cli import _task_label

    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    unknown = set(data) - set(DEFAULTS) - {"job"}
    if unknown:
        raise ValueError(f"{path}: unknown top-level keys {sorted(unknown)}")
    entries = data.get("job")
    if not entries:
        raise ValueError(f"{path}: suite has no [[job]] entries")
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ValueError(f"{path}: 'job' must be an array of tables ([[job]])")
    defaults = {k: data.get(k, v) for k, v in DEFAULTS.items()}
    jobs: list[dict] = []
    for i, entry in enumerate(entries):
        where = f"{path}: [[job]] #{i + 1}"
        bad = set(entry) - set(DEFAULTS) - {"agent", "tasks"}
        if bad:
            raise ValueError(f"{where} has unknown keys {sorted(bad)}")
        if "agent" not in entry or "tasks" not in entry:
            raise ValueError(f"{where} needs 'agent' and 'tasks'")
        if not isinstance(entry["agent"], str):
            raise ValueError(f"{where}: 'agent' must be a string")
        cfg = {**defaults, **{k: entry[k] for k in DEFAULTS if k in entry}}
        _int(where, "trials", cfg["trials"])
        _int(where, "max_attempts", cfg["max_attempts"])
        if cfg["attempt_memory"] is not None and not isinstance(cfg["attempt_memory"], bool):
            raise ValueError(f"{where}: 'attempt_memory' must be true or false")
        if not isinstance(cfg["no_web"], bool):
            raise ValueError(f"{where}: 'no_web' must be true or false")
        if cfg["no_web"] and (why := refusal(entry["agent"])):
            raise ValueError(f"{where}: {why}")
        if cfg["heldout_round"] is not None and not isinstance(cfg["heldout_round"], str):
            raise ValueError(f"{where}: 'heldout_round' must be a string")
        tasks = entry["tasks"]
        if tasks == "all":
            names = list(TASKS)
        elif isinstance(tasks, str):
            names = [tasks]
        elif isinstance(tasks, list) and all(isinstance(t, str) for t in tasks):
            names = list(tasks)
        else:
            raise ValueError(f"{where}: 'tasks' must be \"all\", a task name, or a list of task names")
        for name in names:
            try:
                resolve_task(name, registry_for_results(results_dir))
            except KeyError as exc:
                raise ValueError(f"{where}: unknown task {name!r}") from exc
            except CustomTaskError as exc:
                raise ValueError(f"{where}: task '{_task_label(name, registry_for_results(results_dir))}': {exc}") from exc
            for trial in range(cfg["trials"]):
                jobs.append({"agent": entry["agent"], "task": name, "trial": trial, "registry": str(registry_for_results(results_dir)), **cfg,
                             "model": resolve_model(entry["agent"], cfg["model"])})
    if not jobs:
        raise ValueError(f"{path}: suite expands to zero jobs")
    return jobs


def state_path(suite_path: Path, results_dir: Path) -> Path:
    sp = Path(suite_path)
    h = hashlib.sha256(str(sp.resolve()).encode()).hexdigest()[:8]
    return results_dir / "suites" / f"{sp.stem}-{h}.state.json"


def _clean_rec(rec) -> dict | None:
    if not isinstance(rec, dict):
        return None
    out = {k: v for k, v in rec.items() if v is not None}
    for k in ("status", "run_id", "error", "updated_at"):
        if k in out and not isinstance(out[k], str):
            del out[k]
    a = out.get("attempts")
    if isinstance(a, bool) or not isinstance(a, int) or a < 0:
        out.pop("attempts", None)
    return out


def load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("jobs"), dict):
            jobs = {}
            for k, v in data["jobs"].items():
                rec = _clean_rec(v)
                if rec is not None:
                    jobs[k] = rec
            return {**data, "jobs": jobs}
    except (OSError, ValueError):
        pass
    return {"jobs": {}}


def save_state(path: Path, state: dict) -> None:
    from robocoder.loop import atomic_write_text

    atomic_write_text(path, json.dumps(state, indent=2, sort_keys=True))


def job_lock_path(results_dir: Path, key: str) -> Path:
    return results_dir / "suites" / "locks" / f"{hashlib.sha256(key.encode()).hexdigest()[:16]}.lock"


@contextlib.contextmanager
def _flock(path: Path):
    """Exclusive advisory lock on `path`, blocking. The kernel drops it when the holder exits or
    crashes, so a lock file left behind by a dead process never blocks anyone (no pid checks needed)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    while True:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:  # a pruner may have unlinked the file while we waited: lock the live one instead
                if os.stat(path).st_ino == os.fstat(fd).st_ino:
                    break
            except FileNotFoundError:
                pass
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)
    try:
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())  # informational only
        yield
    finally:
        os.close(fd)  # closing releases the lock


def prune_locks(results_dir: Path) -> int:
    """Delete lock files nobody holds (only those we can flock without blocking). Locks are advisory
    and recreated on demand, so a stale file is just litter; `_flock` re-checks the inode after it
    acquires, so a waiter on a file we unlink retries on a fresh one."""
    removed = 0
    suites = results_dir / "suites"
    for path in [*suites.glob("*.lock"), *(suites / "locks").glob("*.lock")]:
        try:
            fd = os.open(path, os.O_RDWR)
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.stat(path).st_ino != os.fstat(fd).st_ino:
                continue  # path now names a newer live lock; ours was already unlinked
            path.unlink()
            removed += 1
        except OSError:
            pass
        finally:
            os.close(fd)
    return removed


def _update_rec(sp: Path, key: str, job: dict, fallback: dict, mutate) -> dict:
    """Read-modify-write one job record entirely under the state lock, so concurrent suite runs
    neither clobber each other's records nor update from a stale read."""
    with _flock(sp.with_suffix(".lock")):
        disk = load_state(sp)
        rec = dict(_rec_of(disk["jobs"], key, job) or fallback)
        mutate(rec)
        disk["jobs"][key] = rec
        save_state(sp, disk)
    return rec


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _find(job: dict, results_dir: Path, commit, heldout_cfg, attempt_memory: bool = True):
    from robocoder.agents import make_agent
    from robocoder.loop import find_completed_result

    agent = make_agent(job["agent"], job["model"], job["timeout"], jail=job["jail"], no_web=job.get("no_web", False))
    attempt_memory = arm_of(job, attempt_memory)
    key = job_key(agent.name, agent.model, job["task"], job["trial"], job["max_attempts"], heldout_cfg.round_id, attempt_memory, job.get("no_web", False))
    existing = find_completed_result(
        results_dir, agent=agent.name, model=agent.model, task=job["task"], commit=commit,
        trial=job["trial"], max_attempts=job["max_attempts"], heldout=heldout_cfg,
        attempt_memory=attempt_memory,  # resume only reuses results from the same ablation arm
        no_web=job.get("no_web", False), timeout=getattr(agent, "timeout", None),
    )
    return key, existing


def _context(jobs: list[dict]):
    from robocoder.heldout import resolve_heldout_config
    from robocoder.loop import git_commit

    # One held-out round per suite job group; resolve per distinct round.
    cache: dict = {}

    def cfg(round_id):
        if round_id not in cache:
            cache[round_id] = resolve_heldout_config(round_id=round_id)
        return cache[round_id]

    return git_commit(), cfg


def run_suite(suite_path: Path, *, status: bool = False, dry_run: bool = False, results_dir: Path = Path("results"), attempt_memory: bool = True) -> int:
    from robocoder import cli, loop

    jobs = load_suite(suite_path, results_dir)
    commit, heldout_for = _context(jobs)
    sp = state_path(suite_path, results_dir)
    state = load_state(sp)
    rows: list[tuple[dict, str, str, object]] = []  # job, key, plan, existing
    seen: set[str] = set()
    for job in jobs:
        dup_key = _jk(job, heldout_for(job["heldout_round"]), attempt_memory)
        if dup_key in seen:
            continue
        try:
            key, existing = _find(job, results_dir, commit, heldout_for(job["heldout_round"]), attempt_memory)
        except Exception as exc:  # unknown agent etc.: the job fails, the suite carries on
            key, existing = dup_key, None
            state["jobs"][key] = {**_rec_of(state["jobs"], key, job), "status": "error", "error": f"{type(exc).__name__}: {exc}"}
        if key in seen:
            continue
        seen.add(key)
        seen.add(dup_key)
        rows.append((job, key, "skip" if existing is not None else "run", existing))

    if status or dry_run:
        for job, key, plan, existing in rows:
            rec = _rec_of(state["jobs"], key, job)
            tail = f"/{job['trial']}/a{job['max_attempts']}/"  # with it, a model id that contains the task id stays as it is
            shown_key = key.replace(f"/{job['task']}{tail}", f"/{cli._task_label(job['task'], Path(job['registry']))}{tail}", 1)
            if existing is not None:
                shown, run_id = "complete", existing.run_id
            else:
                shown = {"running": "interrupted"}.get(rec.get("status"), rec.get("status", "pending"))
                if shown == "error" and rec.get("error"):
                    shown = f"error: {rec['error']}"[:60]
                if shown == "complete":
                    shown = "pending"  # state says complete but the result is gone/stale
                run_id = rec.get("run_id")
            if dry_run:
                print(f"{'would skip' if plan == 'skip' else 'would run ':<10} {shown_key}" + (" (error)" if existing is None and rec.get("status") == "error" else ""))
            else:
                print(f"{shown_key:<48} {shown:<12} run_id={run_id or '-'} attempts={rec.get('attempts', 0)}")
        return 0

    from datetime import datetime as _dt

    stamp = _dt.now().strftime("%Y%m%d_%H%M%S")
    failed = incomplete = False
    results: list = []
    for job, key, plan, existing in rows:
        with contextlib.ExitStack() as stack:
            if existing is None:
                # One live runner per job: wait for another process running it, then reuse its result.
                stack.enter_context(_flock(job_lock_path(results_dir, key)))
                try:
                    _, existing = _find(job, results_dir, commit, heldout_for(job["heldout_round"]), attempt_memory)
                except Exception as exc:  # unknown agent etc.: the job fails, the suite carries on
                    msg = f"{type(exc).__name__}: {exc}"
                    print(f"{cli._task_label(job['task'], Path(job['registry'])):<18} ERROR      {msg}", flush=True)
                    incomplete = True
                    _update_rec(sp, key, job, state["jobs"].get(key, {}), lambda r: (r.update(status="error", error=msg, updated_at=_now())))
                    continue
            if existing is not None:
                print(f"{cli._task_label(job['task'], Path(job['registry'])):<18} {'SOLVED' if existing.solved else 'unsolved':<9} SKIPPED (complete run_id={existing.run_id} trial={job['trial']})")

                def _skip(r, run_id=existing.run_id):
                    r.update(status="complete", run_id=run_id)
                    r.pop("error", None)
                    r.setdefault("attempts", 0)

                _update_rec(sp, key, job, state["jobs"].get(key, {}), _skip)
                f, i = cli._classify(existing)
                failed |= f
                incomplete |= i
                continue

            def _start(r):
                r.pop("error", None)
                r.update(status="running", run_id=None, attempts=int(r.get("attempts", 0)) + 1, updated_at=_now())

            rec = _update_rec(sp, key, job, state["jobs"].get(key, {}), _start)
            try:
                run_job = {
                    **job, "results_dir": str(results_dir), "attempt_memory": arm_of(job, attempt_memory), "quota_wait": True,
                    "out_dir": str(Path("runs") / f"{stamp}_{os.getpid()}_{uuid.uuid4().hex[:6]}_{job['agent']}_{job['model']}_{job['task']}_t{job['trial']}"),
                }
                _, result = cli._run_trial_job(run_job)
            except Exception as exc:
                rec.update(status="error", error=f"{type(exc).__name__}: {exc}", updated_at=_now())
                print(f"{cli._task_label(job['task'], Path(job['registry'])):<18} ERROR      {type(exc).__name__}: {exc}", flush=True)
                incomplete = True
            else:
                rec.update(status="complete" if loop.is_complete_result(result) else "incomplete", run_id=result.run_id, updated_at=_now())
                rec.pop("error", None)
                cli._print_result(job, result, job["trials"])
                results.append(result)
                f, i = cli._classify(result)
                failed |= f
                incomplete |= i
            _update_rec(sp, key, job, rec, lambda r: (r.clear(), r.update(rec)))
    prune_locks(results_dir)
    if results:
        print(cli._summary_line(results))
    return cli.outcome_exit_code(failed, incomplete)
