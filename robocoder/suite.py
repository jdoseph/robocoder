"""`robocoder suite SUITE.toml`: resumable agent/task job lists with a crash-safe state file."""
from __future__ import annotations

import json
import os
import tomllib
from datetime import datetime, timezone
from pathlib import Path

from robocoder.tasks import TASKS, get_task

DEFAULTS = {"max_attempts": 4, "timeout": None, "trials": 1, "model": "default", "jail": "auto", "heldout_round": None}


def job_key(agent: str, model: str, task: str, trial: int) -> str:
    return f"{agent}/{model}/{task}/{trial}"


def load_suite(path: Path) -> list[dict]:
    """Expand a suite TOML into (agent, model, task, trial) job dicts (defaults + per-job overrides)."""
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    defaults = {k: data.get(k, v) for k, v in DEFAULTS.items()}
    entries = data.get("job") or []
    if not entries:
        raise ValueError(f"{path}: suite has no [[job]] entries")
    jobs: list[dict] = []
    for i, entry in enumerate(entries):
        if "agent" not in entry or "tasks" not in entry:
            raise ValueError(f"{path}: [[job]] #{i + 1} needs 'agent' and 'tasks'")
        cfg = {**defaults, **{k: entry[k] for k in DEFAULTS if k in entry}}
        tasks = entry["tasks"]
        names = list(TASKS) if tasks == "all" else [tasks] if isinstance(tasks, str) else list(tasks)
        for name in names:
            get_task(name)  # validate early
            for trial in range(int(cfg["trials"])):
                jobs.append({"agent": entry["agent"], "task": name, "trial": trial, **cfg})
    return jobs


def state_path(suite_path: Path, results_dir: Path) -> Path:
    return results_dir / "suites" / f"{Path(suite_path).stem}.state.json"


def load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("jobs"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"jobs": {}}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(state, indent=2, sort_keys=True))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _find(job: dict, results_dir: Path, commit, heldout_cfg):
    from robocoder.agents import make_agent
    from robocoder.loop import find_completed_result

    agent = make_agent(job["agent"], job["model"], job["timeout"], jail=job["jail"])
    key = job_key(agent.name, agent.model, job["task"], job["trial"])
    existing = find_completed_result(
        results_dir, agent=agent.name, model=agent.model, task=job["task"], commit=commit,
        trial=job["trial"], max_attempts=job["max_attempts"], heldout=heldout_cfg,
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


def run_suite(suite_path: Path, *, status: bool = False, dry_run: bool = False, results_dir: Path = Path("results")) -> int:
    from robocoder import cli, loop

    jobs = load_suite(suite_path)
    commit, heldout_for = _context(jobs)
    sp = state_path(suite_path, results_dir)
    state = load_state(sp)
    rows: list[tuple[dict, str, str, object]] = []  # job, key, plan, existing
    seen: set[str] = set()
    for job in jobs:
        dup_key = job_key(job["agent"], job["model"], job["task"], job["trial"])
        if dup_key in seen:
            continue
        try:
            key, existing = _find(job, results_dir, commit, heldout_for(job["heldout_round"]))
        except Exception as exc:  # unknown agent etc.: the job fails, the suite carries on
            key, existing = job_key(job["agent"], job["model"], job["task"], job["trial"]), None
            state["jobs"].setdefault(key, {})["error"] = f"{type(exc).__name__}: {exc}"
        if key in seen:
            continue
        seen.add(key)
        seen.add(dup_key)
        rows.append((job, key, "skip" if existing is not None else "run", existing))

    if status or dry_run:
        for job, key, plan, existing in rows:
            rec = state["jobs"].get(key, {})
            if existing is not None:
                shown, run_id = "complete", existing.run_id
            else:
                shown = {"running": "interrupted"}.get(rec.get("status"), rec.get("status", "pending"))
                if shown == "complete":
                    shown = "pending"  # state says complete but the result is gone/stale
                run_id = rec.get("run_id")
            if dry_run:
                print(f"{'would skip' if plan == 'skip' else 'would run ':<10} {key}")
            else:
                print(f"{key:<48} {shown:<12} run_id={run_id or '-'} attempts={rec.get('attempts', 0)}")
        return 0

    from datetime import datetime as _dt

    stamp = _dt.now().strftime("%Y%m%d_%H%M%S")
    all_solved = True
    results: list = []
    for job, key, plan, existing in rows:
        rec = state["jobs"].setdefault(key, {})
        if existing is not None:
            print(f"{job['task']:<18} {'SOLVED' if existing.solved else 'unsolved':<9} SKIPPED (complete run_id={existing.run_id} trial={job['trial']})")
            rec.update(status="complete", run_id=existing.run_id)
            rec.setdefault("attempts", 0)
            all_solved &= existing.solved
            continue
        rec.update(status="running", run_id=None, attempts=int(rec.get("attempts", 0)) + 1, updated_at=_now())
        save_state(sp, state)
        try:
            run_job = {
                **job, "results_dir": str(results_dir),
                "out_dir": str(Path("runs") / f"{stamp}_{job['agent']}_{job['task']}_t{job['trial']}"),
            }
            _, result = cli._run_trial_job(run_job)
        except Exception as exc:
            rec.update(status="error", error=f"{type(exc).__name__}: {exc}", updated_at=_now())
            print(f"{job['task']:<18} ERROR      {type(exc).__name__}: {exc}", flush=True)
            all_solved = False
        else:
            rec.update(status="complete" if loop.is_complete_result(result) else "incomplete", run_id=result.run_id, updated_at=_now())
            rec.pop("error", None)
            cli._print_result(job, result, job["trials"])
            results.append(result)
            all_solved &= result.solved
        save_state(sp, state)
    if results:
        print(cli._summary_line(results))
    save_state(sp, state)
    return 0 if all_solved else 1
