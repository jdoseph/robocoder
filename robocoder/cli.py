from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import sys
import tempfile
from pathlib import Path

from typing import TYPE_CHECKING

from robocoder.episode import evaluate, report_markdown
from robocoder.tasks import TASKS, get_task
from robocoder.webrules import calls_text, is_web_flagged

if TYPE_CHECKING:
    from robocoder.types import RunResult

DEFAULT_SEEDS = "0,1,2"


def parse_seeds(text: str | list[int]) -> list[int]:
    """Comma-separated non-negative seed list; raises ArgumentTypeError (a usage error) on bad input."""
    if isinstance(text, list):
        return text
    parts = [s.strip() for s in text.split(",")]
    if not text.strip() or any(not p for p in parts):
        raise argparse.ArgumentTypeError(f"expected comma-separated seeds like 0,1,2, got {text!r}")
    seeds = []
    for p in parts:
        try:
            value = int(p)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"invalid seed {p!r} (seeds are integers >= 0)") from exc
        if value < 0:
            raise argparse.ArgumentTypeError(f"invalid seed {value} (seeds are integers >= 0)")
        seeds.append(value)
    return seeds


def _shown(text: str) -> str:
    """A saved name or text of a result file as stdout can show it: characters that the terminal cannot show, and control
    characters, are escaped."""
    from robocoder.customtasks import escape_unprintable

    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    return escape_unprintable(text).encode(encoding, "backslashreplace").decode(encoding)


def _task_label(name: str, registry: Path | None = None) -> str:
    """`name` as text output shows it: `saved name (id)` for a custom task that has a saved name, else the id."""
    from robocoder.customtasks import CustomTaskError, _open_registry_dir, default_registry_dir, is_custom_name, read_display_name

    if not is_custom_name(name):
        return _shown(name)  # it may come from a result file, so it can be any text
    try:
        dir_fd = _open_registry_dir(registry or default_registry_dir(), create=False)
    except (CustomTaskError, OSError):
        return name
    if dir_fd is None:
        return name
    try:
        display = read_display_name(dir_fd, name)
    except OSError:  # e.g. an I/O error
        return name
    finally:
        os.close(dir_fd)
    if display is None:
        return name
    return f"{_shown(display)} ({name})"


def _task_name(text: str) -> str:
    from robocoder.customtasks import CustomTaskError, is_custom_name, load_registered

    if text in TASKS:
        return text
    if is_custom_name(text):
        try:
            load_registered(text)
        except CustomTaskError as exc:
            raise argparse.ArgumentTypeError(f"unknown task '{_task_label(text)}': {exc}") from None
        return text
    raise argparse.ArgumentTypeError(f"unknown task {text!r}; available: {', '.join(TASKS)} (or a registered custom_<hash12>; see `robocoder run --spec`)")


def _builtin_task_name(text: str) -> str:
    """Like _task_name but built-in tasks only (reference controllers and audits exist only for those)."""
    from robocoder.customtasks import is_custom_name

    if is_custom_name(text):
        raise argparse.ArgumentTypeError(f"'{_task_label(text)}' is a custom task; this command only supports built-in tasks: {', '.join(TASKS)}")
    return _task_name(text)


def _task_list(text: str) -> str:
    if text.strip() == "all":
        return "all"
    names = [t.strip() for t in text.split(",") if t.strip()]
    if not names:
        raise argparse.ArgumentTypeError("at least one task is required")
    for name in names:
        _task_name(name)
    return ",".join(names)


def _existing_file(text: str) -> str:
    if not Path(text).is_file():
        raise argparse.ArgumentTypeError(f"controller file not found: {text}")
    return text


def _parse_agents(text: str) -> str:
    from robocoder.agents import available_agent_names

    available = available_agent_names()
    names = [a.strip() for a in text.split(",") if a.strip()]
    if not names:
        raise argparse.ArgumentTypeError("at least one agent is required")
    invalid = [a for a in names if a not in available]
    if invalid:
        raise argparse.ArgumentTypeError(
            f"invalid agent(s): {', '.join(invalid)} (choose from {', '.join(available)})"
        )
    return ",".join(names)


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer value: {text!r}") from exc
    if value < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return value


def cmd_list(args: argparse.Namespace) -> int:
    from robocoder.tasks import ladder, tier_rank

    for task in ladder():
        print(f"{tier_rank(task.difficulty) + 1}  {task.name:<18} {task.difficulty:<12} {task.goal}")
    return 0


def _load_spec_task(path: str):
    """Validate + gate + register the spec file; (task, None) or (None, error message). Never trusts spec content."""
    from robocoder.customtasks import CustomTaskError, load_spec_file, register_spec

    if not path.strip():
        return None, "spec invalid: empty spec path"
    try:
        task, _ = register_spec(load_spec_file(Path(path)))
    except (CustomTaskError, OSError) as exc:
        return None, f"spec invalid: {exc}"
    return task, None


def cmd_eval(args: argparse.Namespace) -> int:
    from robocoder.customtasks import resolve_task

    if args.spec is not None:
        task, err = _load_spec_task(args.spec)
        if task is None:
            print(err, file=sys.stderr)
            return 2
    else:
        task = resolve_task(args.task)
    controller = Path(args.controller)
    out_dir = Path(args.out) if args.out else Path("runs") / f"eval_{task.name}"
    report = evaluate(task, controller, parse_seeds(args.seeds), out_dir, render=not args.no_render)
    print(report_markdown(dataclasses.replace(report, task=_task_label(report.task))))
    return 0 if report.passed else 1


def cmd_spec_check(args: argparse.Namespace) -> int:
    from robocoder.spec import render_english, spec_hash

    from robocoder.customtasks import CustomTaskError, load_spec_file

    try:
        if not args.spec.strip():
            raise CustomTaskError("empty spec path")
        spec = load_spec_file(Path(args.spec))
    except (CustomTaskError, OSError) as exc:
        print(f"spec invalid: {exc}", file=sys.stderr)
        return 2
    print(render_english(spec))
    print(f"spec hash: {spec_hash(spec)}")
    return 0


def _draft_completer(args: argparse.Namespace):
    """(system, user) -> reply for `spec draft`, or None for the keyword drafter. Raises DraftError."""
    from robocoder.agents import complete, make_agent
    from robocoder.agents.http_llm import HttpLlmAgent
    from robocoder.specdraft import DEFAULT_MODELS, DRAFT_MAX_TOKENS, DRAFT_TIMEOUT_S, KEY_ENV, DraftError, pick_provider

    name = args.drafter
    if args.offline or name == "keywords":
        return None
    if name is None or name in DEFAULT_MODELS:
        picked = pick_provider(None if name is None else {v: os.environ.get(v, "") for p, v in KEY_ENV if p == name})
        if picked is None:
            if name is None:
                return None
            raise DraftError(f"--drafter {name} needs {dict(KEY_ENV)[name]} in the environment")
        provider, key = picked
        try:
            agent = HttpLlmAgent(provider, args.model or DEFAULT_MODELS[provider], key, max_tokens=DRAFT_MAX_TOKENS)
        except ValueError:
            raise DraftError("the API key in the environment is not usable (bad characters)") from None
    else:
        try:
            agent = make_agent(name, args.model or "default")
        except KeyError as exc:
            raise DraftError(exc.args[0]) from None
    return lambda system, user: complete.complete_text(agent, system, user, timeout=DRAFT_TIMEOUT_S)


def cmd_spec_draft(args: argparse.Namespace) -> int:
    from robocoder.menagerie import MenagerieStore
    from robocoder.menagerie_catalog import ManifestError
    from robocoder.spec import MENAGERIE_PREFIX
    from robocoder.specdraft import DraftError, draft, save_spec

    try:
        completer = _draft_completer(args)
        if (args.rig or "").startswith(MENAGERIE_PREFIX):
            MenagerieStore().ensure(args.rig.removeprefix(MENAGERIE_PREFIX))  # downloads the robot if it is not cached
        d = draft(args.goal, completer=completer, rig=args.rig)
    except (DraftError, ManifestError, RuntimeError) as exc:
        print(f"draft failed: {exc}", file=sys.stderr)
        return 2
    print(f"drafted by: {d.source}" + "".join(f"; {n}" for n in d.notes))
    print("The task, as the compiled spec will check it:")
    print(f"  {d.english}")
    print(f"spec hash: {d.hash}")
    out = Path(args.out) if args.out else Path(f"spec_{d.hash[:12]}.json")
    if not args.yes:
        if not sys.stdin.isatty():
            print("not saved: confirmation required (answer y interactively or pass --yes)", file=sys.stderr)
            return 1
        try:
            answer = input(f"Save to {out}? [y/N] ")
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("not saved")
            return 1
    try:
        save_spec(d.spec, out)
    except DraftError as exc:
        print(f"draft failed: {exc}", file=sys.stderr)
        return 2
    print(f"saved {out}; next: robocoder spec check {out}")
    return 0


def cmd_spec_list(args: argparse.Namespace) -> int:
    from datetime import datetime, timezone

    from robocoder.customtasks import CustomTaskError, default_registry_dir, list_registered

    def created(written: float, tz: timezone | None = None) -> datetime | None:
        try:
            return datetime.fromtimestamp(written, tz)
        except (ValueError, OverflowError, OSError):  # a file time that is no date
            return None

    try:
        tasks, bad = list_registered()
    except (CustomTaskError, OSError) as exc:
        print(f"not listed: {exc}", file=sys.stderr)
        return 2
    if args.json:
        rows = [(task_id, display, rig, created(written, timezone.utc)) for task_id, display, rig, written in tasks]
        print(json.dumps([{"id": task_id, "name": display, "robot": rig, "created": date and date.isoformat(timespec="seconds")}
                          for task_id, display, rig, date in rows], indent=2))
    elif tasks:
        width = max(len(rig) for _, _, rig, _ in tasks)
        print(f"{'id':<19} {'created':<16} {'robot':<{width}} name")
        for task_id, display, rig, written in tasks:
            date = created(written)
            shown_date = f"{date:%Y-%m-%d %H:%M}" if date else "?"
            print(f"{task_id} {shown_date:<16} {rig:<{width}} {_shown(display or '')}".rstrip())
    elif not bad:
        print(f"no saved custom tasks in {default_registry_dir()}")
    for task_id, reason in bad:
        print(f"not listed: {task_id}: {reason}", file=sys.stderr)
    return 1 if bad else 0


@contextlib.contextmanager
def _saved_task(task_id: str):
    """Open registry directory (fd) that has the custom task `task_id`. CustomTaskError for a bad id, no such task or a symlink."""
    from robocoder.customtasks import CustomTaskError, _open_registry_dir, default_registry_dir, is_custom_name, is_registered

    if not is_custom_name(task_id):
        raise CustomTaskError(f"{task_id!r} is not a custom task id (custom_ followed by 12 hex digits)")
    registry = default_registry_dir()
    dir_fd = _open_registry_dir(registry, create=False)
    try:
        if dir_fd is None or not is_registered(dir_fd, task_id):
            link = " (its file is a symlink)" if (registry / f"{task_id}.json").is_symlink() else ""
            raise CustomTaskError(f"no saved custom task {task_id} in {registry}{link}")
        yield dir_fd
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def cmd_spec_rename(args: argparse.Namespace) -> int:
    from robocoder.customtasks import CustomTaskError, clean_display_name, is_registered, read_registered_spec, write_display_name

    try:
        with _saved_task(args.task_id) as dir_fd:
            display = clean_display_name(args.name)
            read_registered_spec(args.task_id, dir_fd=dir_fd)  # refuses a changed spec, as the web app does
            write_display_name(dir_fd, args.task_id, display)
            if not is_registered(dir_fd, args.task_id):  # deleted meanwhile: the name would come back when it is saved again
                write_display_name(dir_fd, args.task_id, "")
                raise CustomTaskError(f"no saved custom task {args.task_id}")
    except (CustomTaskError, OSError) as exc:
        print(f"not renamed: {exc}", file=sys.stderr)
        return 2
    print(f"renamed: {_task_label(args.task_id)}" if display else f"name removed: {args.task_id}")
    return 0


def cmd_spec_delete(args: argparse.Namespace) -> int:
    from robocoder.customtasks import CustomTaskError, delete_registered

    try:
        with _saved_task(args.task_id) as dir_fd:
            label = _task_label(args.task_id)
            if not args.yes:
                if not sys.stdin.isatty():
                    print("not deleted: confirmation required (answer y interactively or pass --yes)", file=sys.stderr)
                    return 1
                print("Saved runs of it stay, but they cannot be replayed or regraded without the task.")
                try:
                    answer = input(f"Delete {label}? [y/N] ")
                except (EOFError, KeyboardInterrupt):
                    answer = ""
                if answer.strip().lower() not in ("y", "yes"):
                    print("not deleted")
                    return 1
            if not delete_registered(dir_fd, args.task_id):
                raise CustomTaskError(f"no saved custom task {args.task_id}")  # deleted elsewhere since the question
    except (CustomTaskError, OSError) as exc:
        print(f"not deleted: {exc}", file=sys.stderr)
        return 2
    print(f"deleted {label}")
    return 0


def cmd_reference(args: argparse.Namespace) -> int:
    tasks = [get_task(args.task)] if args.task else list(TASKS.values())
    all_passed = True
    print(f"{'task':<18} {'result':<6} {'seeds':<7} wall_s")
    with tempfile.TemporaryDirectory(prefix="robocoder_ref_") as tmp:
        for task in tasks:
            report = evaluate(task, task.reference_path, parse_seeds(DEFAULT_SEEDS), Path(tmp) / task.name, render=False)
            n_passed = sum(r.passed for r in report.seeds)
            print(f"{task.name:<18} {'PASS' if report.passed else 'FAIL':<6} {n_passed}/{len(report.seeds):<5} {report.wall_seconds:.1f}")
            for r in report.seeds:
                if not r.passed:
                    print(f"  seed {r.seed}: {r.failure_reason}: {r.message}")
            all_passed &= report.passed
    return 0 if all_passed else 1


def _run_trial_job(job: dict) -> tuple[dict, "RunResult"]:
    """Run one (agent, task, trial) job. Top-level so a spawned worker process can import it.

    Each job builds its own agent and writes to its own run_id-named result files and its own
    runs/ directory, so concurrent jobs share no state (results are written atomically).
    """
    from robocoder.agents import make_agent
    from robocoder.customtasks import resolve_task
    from robocoder.loop import solve
    from robocoder.quota import QuotaGuard

    agent = make_agent(job["agent"], job["model"], job["timeout"], jail=job["jail"], egress=job.get("egress", "allowlist"),
                       **({"no_web": True} if job.get("no_web") else {}))
    result = solve(
        resolve_task(job["task"], Path(job["registry"]) if job.get("registry") else None),
        agent,
        job["max_attempts"],
        Path(job["out_dir"]),
        Path(job["results_dir"]),
        jail=job["jail"],
        heldout_round=job["heldout_round"],
        trial=job["trial"],
        attempt_memory=job.get("attempt_memory", True),
        quota=QuotaGuard() if job.get("quota_wait") else None,
    )
    return job, result


def _print_result(job: dict, result: "RunResult", trials: int) -> None:
    where = f" trial={job['trial']}" if trials > 1 else ""
    incomplete = bool(result.stopped_reason) and not result.solved
    status = "SOLVED" if result.solved else "INCOMPLETE" if incomplete else "unsolved"
    extra = ""
    if incomplete:
        extra += f" stopped={result.stopped_reason}"
    if result.agent_errors:
        extra += f" agent_errors={len(result.agent_errors)}"
    if result.quota_waits:
        extra += f" quota_wait={sum(w['waited_s'] for w in result.quota_waits):.0f}s"
    leak = result.leak_audit or {}
    if leak.get("status") == "flagged":
        extra += f" LEAK-FLAGGED({','.join(leak.get('categories', []))})"
    if is_web_flagged(result):
        extra += f" WEB-FLAGGED({calls_text(result.web_audit)})"
    print(
        f"{_task_label(job['task'], Path(job['registry']) if job.get('registry') else None):<18} {status:<10} attempts={result.attempts_used} "
        f"heldout={result.heldout_pass_rate} mode={result.heldout_mode} wall={result.total_wall_seconds:.0f}s{extra}{where}",
        flush=True,
    )
    if result.agent_errors and not result.solved:
        last = result.agent_errors[-1].message.strip().replace("\n", "\n    ")
        print(f"    last agent error (attempt {result.agent_errors[-1].attempt}): {last}", flush=True)


def _summary_line(results: list) -> str:
    solved = sum(1 for r in results if r.solved)
    incomplete = sum(1 for r in results if r.stopped_reason and not r.solved)
    errors = sum(len(r.agent_errors) for r in results)
    leaks = sum(1 for r in results if (r.leak_audit or {}).get("status") == "flagged")
    leak_part = f", {leaks} leak-flagged" if leaks else ""
    web = sum(map(is_web_flagged, results))
    leak_part += f", {web} web-flagged" if web else ""
    return f"Summary: {solved} solved, {len(results) - solved - incomplete} unsolved, {incomplete} incomplete ({errors} agent errors){leak_part}"


def outcome_exit_code(failed: bool, incomplete: bool) -> int:
    """0 solved, 1 graded and not solved (any such job wins), 2 only incomplete (agent error/usage limit)."""
    return 1 if failed else 2 if incomplete else 0


def _classify(result: "RunResult") -> tuple[bool, bool]:
    """(failed_on_merit, incomplete) for one result."""
    from robocoder.loop import is_complete_result

    if result.solved:
        return False, False
    return (True, False) if is_complete_result(result) else (False, True)


def run_agents(
    agent: str,
    *,
    task: str | None = None,
    spec: str | None = None,
    max_attempts: int = 4,
    model: str = "default",
    timeout: float | None = None,
    attempt_memory: bool = True,
    jail: str = "auto",
    egress: str = "allowlist",
    heldout_round: str | None = None,
    trials: int = 1,
    workers: int = 1,
    resume: bool = False,
) -> int:
    """Body of `robocoder run`, callable without argparse; returns the exit code (see `outcome_exit_code`).

    `agent` and `task` take the same comma-separated text as the CLI flags. Progress is printed to stdout and
    results go to `results/` and `runs/` under the current directory. The CLI's per-flag checks
    (known names, positive counts, jail/egress choices) stay in argparse: other callers validate input first.
    """
    if (task is None) == (spec is None):
        raise ValueError("pass exactly one of task and spec")
    from datetime import datetime

    from robocoder.agents import make_agent
    from robocoder.loop import find_completed_result, git_commit

    from robocoder.customtasks import default_registry_dir, resolve_task

    agent_names = [a.strip() for a in agent.split(",") if a.strip()]
    registry = default_registry_dir()
    if spec is not None:
        spec_task, err = _load_spec_task(spec)
        if spec_task is None:
            print(err, file=sys.stderr)
            return 2
        print(f"custom task {_task_label(spec_task.name)} registered in {registry}", flush=True)
        task_names = [spec_task.name]
    else:
        task_names = list(TASKS) if task == "all" else [t.strip() for t in task.split(",") if t.strip()]
    results_dir = Path("results")
    commit = git_commit() if resume else None
    heldout_cfg = None
    if resume:
        from robocoder.heldout import resolve_heldout_config

        heldout_cfg = resolve_heldout_config(round_id=heldout_round)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    failed = incomplete = False
    all_results: list = []
    jobs: list[dict] = []
    for agent_name in agent_names:
        adapter = make_agent(agent_name, model, timeout, jail=jail, egress=egress)
        for name in task_names:
            resolved = resolve_task(name, registry)
            for trial in range(trials):
                if resume:
                    existing = find_completed_result(
                        results_dir,
                        agent=adapter.name,
                        model=adapter.model,
                        task=resolved.name,
                        commit=commit,
                        trial=trial,
                        max_attempts=max_attempts,
                        heldout=heldout_cfg,
                        no_web=False,  # not the row of a round
                        attempt_memory=attempt_memory,
                    )
                    if existing is not None:
                        print(
                            f"{_task_label(resolved.name):<18} {'SOLVED' if existing.solved else 'unsolved':<9} "
                            f"SKIPPED (complete run_id={existing.run_id} trial={trial})"
                        )
                        f, i = _classify(existing)
                        failed |= f
                        incomplete |= i
                        continue
                suffix = f"_t{trial}" if trials > 1 else ""
                jobs.append({
                    "agent": agent_name, "model": model, "timeout": timeout, "jail": jail, "egress": egress, "attempt_memory": attempt_memory,
                    "task": resolved.name, "trial": trial, "max_attempts": max_attempts,
                    "heldout_round": heldout_round, "results_dir": str(results_dir), "registry": str(registry),
                    "out_dir": str(Path("runs") / f"{stamp}_{adapter.name}_{resolved.name}{suffix}"),
                })
    if workers <= 1 or len(jobs) <= 1:
        for job in jobs:
            _, result = _run_trial_job(job)
            _print_result(job, result, trials)
            all_results.append(result)
            f, i = _classify(result)
            failed |= f
            incomplete |= i
    else:
        import multiprocessing
        from concurrent.futures import ProcessPoolExecutor, as_completed

        # spawn (not fork): each trial starts from a clean interpreter, with no inherited threads or state.
        with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn")) as pool:
            futures = [pool.submit(_run_trial_job, job) for job in jobs]
            try:
                for fut in as_completed(futures):
                    job, result = fut.result()
                    _print_result(job, result, trials)
                    all_results.append(result)
                    f, i = _classify(result)
                    failed |= f
                    incomplete |= i
            except BaseException:
                pool.shutdown(wait=True, cancel_futures=True)
                raise
    if len(all_results) > 1:
        print(_summary_line(all_results), flush=True)
    return outcome_exit_code(failed, incomplete)


def cmd_run(args: argparse.Namespace) -> int:
    return run_agents(
        args.agent,
        task=args.task,
        spec=args.spec,
        max_attempts=args.max_attempts,
        model=args.model,
        timeout=args.timeout,
        attempt_memory=not args.no_attempt_memory,
        jail=args.jail,
        egress=args.egress,
        heldout_round=args.heldout_round,
        trials=args.trials,
        workers=args.workers,
        resume=args.resume,
    )


def agent_rows() -> list[dict]:
    import shutil

    from robocoder.agents.base import BUILTIN_AGENT_NAMES
    from robocoder.agents.generic import load_all

    builtin = {
        "claude": ("Claude Code CLI (claude -p)", "claude"),
        "agy": ("Google Antigravity CLI (agy -p)", "agy"),
        "grok": ("xAI Grok Build CLI (grok -p)", "grok"),
        "scripted": ("Floor baseline: keeps the zero-action stub", None),
    }
    rows: list[dict] = []
    for name in BUILTIN_AGENT_NAMES:
        desc, binary = builtin[name]
        path = shutil.which(binary) if binary else None
        rows.append({"name": name, "kind": "builtin", "description": desc, "binary": binary, "path": path,
                     "available": True if binary is None else path is not None, "docs_url": None, "source": None, "error": None})
    configs, problems = load_all()
    for name, cfg in sorted(configs.items()):
        path = shutil.which(cfg.binary)
        rows.append({"name": name, "kind": "toml", "description": cfg.description, "binary": cfg.binary, "path": path,
                     "available": path is not None, "docs_url": cfg.docs_url, "source": str(cfg.source), "error": None})
    for path, error in problems:
        rows.append({"name": path.name, "kind": "invalid", "description": "", "binary": None, "path": None,
                     "available": False, "docs_url": None, "source": str(path), "error": error})
    return rows


def cmd_suite(args: argparse.Namespace) -> int:
    from robocoder.suite import run_suite

    try:
        return run_suite(Path(args.suite), status=args.status, dry_run=args.dry_run, attempt_memory=not args.no_attempt_memory)
    except (OSError, ValueError) as exc:
        print(f"robocoder suite: {exc}", file=sys.stderr)
        return 2


def cmd_agents(args: argparse.Namespace) -> int:
    import json

    rows = agent_rows()
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    print(f"{'agent':<12} {'kind':<8} {'binary':<14} {'on PATH':<28} description")
    for r in rows:
        if r["kind"] == "invalid":
            print(f"{r['name']:<12} {'INVALID':<8} {r['error']}")
            continue
        found = "n/a" if r["binary"] is None else (r["path"] or "MISSING")
        print(f"{r['name']:<12} {r['kind']:<8} {r['binary'] or '-':<14} {found:<28} {r['description']}")
    return 0


def cmd_heldout_salt(args: argparse.Namespace) -> int:
    from robocoder.heldout import create_salt_file, resolve_heldout_config

    if args.force and not args.new:
        print("error: --force requires --new", file=sys.stderr)
        return 2
    salt_path = Path(args.path)
    if args.new:
        path, fp, created = create_salt_file(salt_path, force=args.force)
        if created:
            print(f"created {path} (0600) fingerprint={fp}")
        else:
            print(f"salt file already exists at {path} fingerprint={fp} (use --force to rotate)")
        return 0
    cfg = resolve_heldout_config(salt_path=salt_path)
    if cfg.mode == "salted":
        print(f"heldout_mode=salted source={cfg.source} round={cfg.round_id} fingerprint={cfg.salt_fingerprint}")
    else:
        print("heldout_mode=public-dev (no salt configured; run 'robocoder heldout-salt --new' to create one)")
    return 0


def cmd_heldout_init_salt(args: argparse.Namespace) -> int:
    from robocoder.heldout import DEFAULT_SALT_PATH, create_salt_file

    path = Path(args.path)
    if path.exists() and not args.force:
        print(f"error: {path} already exists; refusing to overwrite (pass --force to rotate it)", file=sys.stderr)
        return 1
    path, fp, _ = create_salt_file(path, force=args.force)
    print(f"created {path} (0600) fingerprint={fp}")
    if path.resolve() == DEFAULT_SALT_PATH.resolve():
        print("held-out mode is now salted by default; the salt is never printed or committed")
    else:
        print("not at the default location: set ROBOCODER_HELDOUT_SALT to its contents to use it; the salt is never printed or committed")
    return 0


def cmd_leaderboard(args: argparse.Namespace) -> int:
    from robocoder.leaderboard import generate

    audit_ok, detail = None, ""
    if not args.skip_audit:
        from robocoder.audit import run_audit

        rows = run_audit()
        bad = sum(not r.ok for r in rows)
        audit_ok, detail = bool(rows) and bad == 0, f"{len(rows) - bad}/{len(rows)} audit controllers ok"
    runs = generate(
        Path("results"),
        Path("LEADERBOARD.md"),
        Path("docs") / "index.html",
        audit_ok,
        detail,
        Path("README.md"),
        verify=not args.skip_verify,
        submissions_dir=Path(args.submissions_dir) if args.submissions_dir else None,
        verdicts_path=Path(args.verdicts) if args.verdicts else None,
    )
    print(f"wrote LEADERBOARD.md, docs/index.html and results/index.json from {len(runs)} runs")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from robocoder.serve import serve

    return serve(args.host, args.port, args.allow_non_loopback, args.use_env_keys)


def cmd_regrade(args: argparse.Namespace) -> int:
    from robocoder.heldout import MODE_SALTED, resolve_heldout_config
    from robocoder.regrade import regrade_results

    if args.heldout_round is not None:
        if resolve_heldout_config(round_id=args.heldout_round).mode != MODE_SALTED:
            print(
                "error: --heldout-round requires a configured held-out salt "
                "(set ROBOCODER_HELDOUT_SALT or run 'robocoder heldout-salt --new')",
                file=sys.stderr,
            )
            return 2
    results_dir = Path(args.results_dir)
    if not results_dir.is_dir():
        print(f"error: results directory not found: {results_dir}", file=sys.stderr)
        return 2
    regrade_results(
        results_dir,
        task_filter=args.task,
        agent_filter=args.agent,
        regrade_all=args.regrade_all,
        dry_run=args.dry_run,
        heldout_round=args.heldout_round,
    )
    return 0


def cmd_env_check(args: argparse.Namespace) -> int:
    from robocoder.envlock import LockFileError, all_locked_ok, check_lock, format_table, unlocked_core

    try:
        entries = check_lock(args.lock)
    except (FileNotFoundError, LockFileError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps([e.to_dict() for e in entries], indent=2))
    else:
        print(format_table(entries))
    missing_core = unlocked_core(entries)
    if missing_core:
        print(
            f"error: core package(s) missing from the lock: {', '.join(missing_core)}; add exact pins to requirements.lock",
            file=sys.stderr if args.json else sys.stdout,
        )
    return 0 if all_locked_ok(entries) else 1


def cmd_audit(args: argparse.Namespace) -> int:
    from robocoder.audit import format_table, rows_json, run_audit

    tasks = list(dict.fromkeys(args.task)) if args.task else None
    rows = run_audit(tasks, args.seeds, Path(args.audit_dir) if args.audit_dir else None)
    if not rows:
        print("error: no audit controllers found", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(rows_json(rows), indent=2))
    else:
        print(format_table(rows))
    return 0 if all(r.ok for r in rows) else 1


def _print_leak_audit(label: str, audit: dict | None) -> bool:
    """Print one call's audit; True when flagged."""
    label = _shown(label)
    if not audit:
        print(f"{label}: no leak audit recorded")
        return False
    findings = audit.get("findings") or []  # a result file may have only their number
    flagged = audit.get("status") == "flagged"
    print(f"{label}: {'FLAGGED' if flagged else 'clean'} ({len(findings) if isinstance(findings, list) else findings} finding(s))")
    for f in findings if isinstance(findings, list) else []:
        if not isinstance(f, dict):
            print(_shown(f"  {f}"))
            continue
        print(_shown(f"  [{f.get('category')}/{f.get('access')}] {f.get('source')}:{f.get('line')}  {f.get('evidence')}"))
    return flagged


def _infer_task(dir_name: str) -> str | None:
    """Task whose name ends a run dir name like 20261214_000000_claude_arm_reach[_t0]; longest match wins."""
    import re

    base = re.sub(r"_t\d+$", "", dir_name)
    matches = [t for t in TASKS if base.endswith(f"_{t}") or base == t]
    if matches:
        return max(matches, key=len)
    m = re.search(r"(?:^|_)(custom_[0-9a-f]{12})$", base)
    return m.group(1) if m else None


def cmd_leak_audit(args: argparse.Namespace) -> int:
    from robocoder.customtasks import registry_for_results
    from robocoder.heldout import heldout_seeds, resolve_heldout_config
    from robocoder.leakaudit import audit_workdir, summarize_attempts
    from robocoder.types import RunResult

    path = Path(args.path)
    if path.is_file():
        try:
            run = RunResult.from_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(_shown(f"error: not a result JSON: {path}: {exc}"), file=sys.stderr)
            return 2
        flagged = False
        if args.json:
            print(json.dumps({"run_id": run.run_id, "leak_audit": run.leak_audit,
                              "attempts": {a.attempt: a.leak_audit for a in run.attempts},
                              "agent_errors": {e.attempt: e.leak_audit for e in run.agent_errors}}, indent=2))
            return 1 if (run.leak_audit or {}).get("status") == "flagged" else 0
        if run.leak_audit is None and not any(a.leak_audit for a in run.attempts):
            print(f"{path.name}: no leak audit recorded (run predates T6)")
            return 0
        print(_shown(f"{path.name}: {run.agent} on {_task_label(run.task, registry_for_results(path.parent))} run_id={run.run_id}"))
        for a in run.attempts:
            flagged |= _print_leak_audit(f"attempt {a.attempt}", a.leak_audit)
        for e in run.agent_errors:
            flagged |= _print_leak_audit(f"agent_error {e.attempt}", e.leak_audit)
        return 1 if flagged else 0
    if not path.is_dir():
        print(f"error: not a run directory or result JSON: {path}", file=sys.stderr)
        return 2
    import re

    call_dirs = sorted(
        (d for d in path.iterdir() if d.is_dir() and re.fullmatch(r"(attempt|agent_error)_\d+", d.name)),
        key=lambda d: (d.name.startswith("agent_error_"), int(d.name.rsplit("_", 1)[1])),
    )
    if not call_dirs:
        print(f"error: no attempt_*/agent_error_* directories under {path}", file=sys.stderr)
        return 2
    task_name = args.task or _infer_task(path.name)
    if task_name is None:
        print(f"error: cannot infer the task from {path.name!r}; pass --task", file=sys.stderr)
        return 2
    from robocoder.customtasks import CustomTaskError, resolve_task

    try:
        task = resolve_task(task_name)
    except KeyError as exc:
        print(f"error: {exc.args[0]}", file=sys.stderr)
        return 2
    except CustomTaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    cfg = resolve_heldout_config(round_id=args.heldout_round)
    seeds = heldout_seeds(task.name, config=cfg)
    secrets = [cfg._salt] if cfg._salt else []
    audits = {d.name: audit_workdir(d, task, log_path=d / "agent.log" if (d / "agent.log").is_file() else None,
                                    heldout_seeds=seeds, secrets=secrets, skip_eval=True) for d in call_dirs}
    attempt_names = [n for n in audits if n.startswith("attempt_")]
    summary = summarize_attempts(
        [audits[n] for n in attempt_names], [int(n.split("_")[1]) for n in attempt_names],
        [audits[n] for n in audits if n.startswith("agent_error_")],
        [int(n.split("_")[2]) for n in audits if n.startswith("agent_error_")],
    )
    if args.json:
        print(json.dumps({**summary, "task": task.name, "calls": audits}, indent=2))
    else:
        print(f"{path.name} ({_task_label(task.name)}): {'FLAGGED' if summary['status'] == 'flagged' else 'clean'}")
        for name, audit in audits.items():
            _print_leak_audit(name, audit)
    return 1 if summary["status"] == "flagged" else 0


def cmd_verify(args: argparse.Namespace) -> int:
    from robocoder.chain import bundle_relpath
    from robocoder.customtasks import registry_for_results
    from robocoder.types import RunResult
    from robocoder.verify import resolve_result, verify_result

    target_path = Path(args.target)
    results_dir = Path(args.results_dir)
    is_submission = bool(args.submission or args.verdict_out is not None)
    if not is_submission and target_path.is_dir():
        # Prefer submission mode when target contains result.json or does not match a result under --results-dir.
        if (target_path / "result.json").is_file() or resolve_result(args.target, results_dir) is None:
            is_submission = True

    if is_submission:
        from robocoder.submissions import STATUS_VERIFIED, format_verdict, validate_submission

        verdict = validate_submission(
            target_path,
            replay=not args.no_replay,
            verdict_out=Path(args.verdict_out) if args.verdict_out else None,
        )
        if args.json:
            print(verdict.to_json())
        else:
            label = verdict.task and _task_label(verdict.task, registry_for_results(results_dir))
            # The reason names the task as repr(id). Only the printed copy gets the name; the verdict file has the id.
            reasons = [dataclasses.replace(r, message=r.message.replace(repr(verdict.task), f"'{label}'", 1)) if r.code == "unknown_task" else r
                       for r in verdict.reasons]
            print(format_verdict(dataclasses.replace(verdict, task=label, reasons=reasons)))
        return 0 if verdict.status == STATUS_VERIFIED else 2

    path = resolve_result(args.target, results_dir)
    if path is None:
        print(f"MISMATCH: no result found for {args.target!r} (path or run id under {results_dir})", file=sys.stderr)
        return 2
    try:
        run = RunResult.from_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(_shown(f"MISMATCH: {path}: not a readable result ({type(exc).__name__}: {exc})"), file=sys.stderr)
        return 2

    def has_bundles(d: Path) -> bool:
        try:
            return (d / bundle_relpath(run.run_id, 1)).parent.is_dir()
        except OSError:  # the run id is from the file: too long for a name, or not readable
            return False

    if target_path.is_file() and not has_bundles(results_dir) and has_bundles(path.parent):
        results_dir = path.parent
    rep = verify_result(run, results_dir, replay=not args.no_replay)
    if rep.incomplete and path.parent != results_dir:  # its bundles may be beside the file, not in --results-dir
        rep = verify_result(run, path.parent, replay=not args.no_replay)
    if args.json:
        print(json.dumps({
            "run_id": run.run_id,
            "agent": run.agent,
            "task": run.task,
            "status": rep.status,
            "ok": rep.ok,
            "seeds_replayed": rep.seeds_replayed,
            "problems": rep.problems,
            "notes": rep.notes,
        }, indent=2))
    else:
        print(_shown(f"{rep.status} {run.run_id} ({run.agent}, {_task_label(run.task, registry_for_results(results_dir))}); {rep.seeds_replayed} seeds re-run"))
        for p in rep.problems:
            print(_shown(f"  problem: {p}"))
        for n in rep.notes:
            print(_shown(f"  note: {n}"))
    return 0 if rep.ok else 3 if rep.incomplete else 2


def cmd_export_lerobot(args: argparse.Namespace) -> int:
    from robocoder.export_lerobot import ExportError, export_controller, export_report

    if not str(args.source).strip():
        print("error: source path must not be empty", file=sys.stderr)
        return 2
    if not str(args.out).strip():
        print("error: output path (--out) must not be empty", file=sys.stderr)
        return 2
    source = Path(args.source)
    if not source.exists():
        print(f"error: source not found: {source}", file=sys.stderr)
        return 2
    try:
        if source.is_file() and source.suffix.lower() == ".py":
            seeds = parse_seeds(args.seeds) if args.seeds is not None else parse_seeds(DEFAULT_SEEDS)
            summary = export_controller(
                source,
                args.out,
                seeds=seeds,
                units=args.units,
                data_format=args.format,
                repo_id=args.repo_id,
                only_passed=args.only_passed,
                overwrite=args.overwrite,
            )
        else:
            seeds = parse_seeds(args.seeds) if args.seeds is not None else None
            summary = export_report(
                source,
                args.out,
                seeds=seeds,
                units=args.units,
                data_format=args.format,
                repo_id=args.repo_id,
                only_passed=args.only_passed,
                overwrite=args.overwrite,
            )
    except (ExportError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(summary.to_dict(), indent=2))
    else:
        print(
            f"exported {summary.total_episodes} episode(s) ({summary.total_frames} frames @ {summary.fps} Hz) "
            f"to {summary.out_dir} [format={summary.data_format}, units={summary.units}, robot={summary.robot_type}]"
        )
        for ep in summary.episodes:
            status = "PASS" if ep["passed"] else f"FAIL({ep['failure_reason']})"
            print(
                f"  episode {ep['episode_index']}: seed={ep['seed']} {status} "
                f"frames={ep['frames']} clamped={ep['clamped_steps']}"
            )
        for warning in summary.warnings:
            print(f"warning: {warning}", file=sys.stderr)
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    from robocoder.replay import discover_reports, replay

    from robocoder.replay import RUN_RESULT_HINT, is_run_result_file

    path = Path(args.path)
    if path.is_file() and is_run_result_file(path):
        print(f"error: {path}: {RUN_RESULT_HINT}", file=sys.stderr)
        return 2
    if not path.exists() or not discover_reports(path):
        print(f"error: no report.json found under {path}", file=sys.stderr)
        return 2
    results = replay(path, seed=args.seed, tolerance=args.tolerance)
    if args.json:
        print(json.dumps([r.to_dict() for r in results], indent=2))
    else:
        print(f"{'report':<40} {'seed':>4} {'status':<15} {'mode':<10} {'steps':>5}  detail")
        for r in results:
            parts = list(r.differences)
            if r.env_diff:
                changed = ", ".join(f"{k} {v['recorded']}->{v['current']}" for k, v in r.env_diff.items())
                parts.append(f"env_diff: {changed}")
            detail = "; ".join(parts) or "-"
            print(f"{r.report[-40:]:<40} {r.seed:>4} {r.status:<15} {r.mode or '-':<10} {r.steps:>5}  {detail}")
    return 0 if results and all(r.status == "verified" for r in results) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="robocoder")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="list tasks").set_defaults(func=cmd_list)

    p_eval = sub.add_parser("eval", help="evaluate a controller on a task")
    p_eval.add_argument("items", nargs="+", metavar="[TASK] CONTROLLER", help="a task name (built-in or registered custom_<hash12>) and a controller file; with --spec only the controller")
    p_eval.add_argument("--spec", default=None, help="evaluate on a custom task spec JSON instead of a named task (registers it)")
    p_eval.add_argument("--seeds", type=parse_seeds, default=DEFAULT_SEEDS)
    p_eval.add_argument("--out")
    p_eval.add_argument("--no-render", action="store_true")
    p_eval.set_defaults(func=cmd_eval)

    p_spec = sub.add_parser("spec", help="custom task specs (playground, slice 2)")
    spec_sub = p_spec.add_subparsers(dest="spec_command", required=True)
    p_spec_check = spec_sub.add_parser("check", help="validate a spec JSON, run the zero-action gate, print its English description and hash (exit 0 ok, 2 invalid)")
    p_spec_check.add_argument("spec", help="path to a spec JSON file")
    p_spec_check.set_defaults(func=cmd_spec_check)

    from robocoder.specdraft import KEY_ENV

    p_draft = spec_sub.add_parser("draft", help="turn a plain-English goal into a validated spec JSON; shows the check in English and asks before saving (exit 0 saved, 1 not saved, 2 failed)")
    p_draft.add_argument("goal", help="what the robot should do, in plain English")
    p_draft.add_argument("--out", default=None, help="file to create (default spec_<hash12>.json; never overwritten)")
    p_draft.add_argument("--yes", action="store_true", help="confirm saving without prompting")
    p_draft.add_argument("--rig", default=None, help="arm_reach, block_push or menagerie:<robot> (downloaded if not cached); default: arm_reach or block_push, chosen from the goal")
    who = p_draft.add_mutually_exclusive_group()
    who.add_argument("--drafter", default=None, help=f"claude, agy, keywords (no LLM), or a provider whose API key is in the environment: {', '.join(p for p, _ in KEY_ENV)}; default: the first API key found, else keywords")
    who.add_argument("--offline", action="store_true", help="never call an LLM; same as --drafter keywords (a Menagerie --rig is still downloaded if not cached)")
    p_draft.add_argument("--model", default=None, help="model id for the LLM path")
    p_draft.set_defaults(func=cmd_spec_draft)

    exits = "exit 0 listed, 1 some entries could not be read, 2 failed"
    p_list_saved = spec_sub.add_parser("list", help=f"list the saved custom tasks: id, created, robot and name ({exits})",
                                       description=f"List the saved custom tasks in results/custom_specs (or ROBOCODER_CUSTOM_SPECS_DIR): id, created (when its file was written), robot and name; {exits}.")
    p_list_saved.add_argument("--json", action="store_true",
                              help="print a JSON array of objects with the keys id, name, robot, created; name is null without a name, created is in UTC (ISO 8601), or null if the file time is not a date")
    p_list_saved.set_defaults(func=cmd_spec_list)

    p_rename = spec_sub.add_parser("rename", help="give a saved custom task a name, as in the web app; its id stays (exit 0 renamed, 2 failed)")
    p_rename.add_argument("task_id", help="id of the saved task, custom_<hash12>")
    p_rename.add_argument("name", help='the new name; "" removes the name')
    p_rename.set_defaults(func=cmd_spec_rename)

    p_delete = spec_sub.add_parser("delete", help="delete a saved custom task after asking; its runs stay (exit 0 deleted, 1 not confirmed, 2 failed)")
    p_delete.add_argument("task_id", help="id of the saved task, custom_<hash12>")
    p_delete.add_argument("--yes", action="store_true", help="delete without asking")
    p_delete.set_defaults(func=cmd_spec_delete)

    p_serve = sub.add_parser("serve", help="local web server for the viewer (127.0.0.1 only; Host/Origin/CSRF guarded)")
    p_serve.add_argument("--host", default="127.0.0.1", help="bind address; only loopback unless --allow-non-loopback")
    p_serve.add_argument("--port", type=int, default=8000, help="port (0 picks a free one)")
    p_serve.add_argument("--allow-non-loopback", action="store_true", help="DANGEROUS: bind a non-loopback address")
    p_serve.add_argument("--use-env-keys", action="store_true",
                         help=f"runs and model drafts without a key use the provider's key in the environment of this process ({', '.join(v for _, v in KEY_ENV)}); not with --allow-non-loopback")
    p_serve.set_defaults(func=cmd_serve)

    p_ref = sub.add_parser("reference", help="run every reference controller")
    p_ref.add_argument("--task", type=_builtin_task_name)
    p_ref.set_defaults(func=cmd_reference)

    p_run = sub.add_parser("run", help="let a coding agent solve tasks")
    p_run.add_argument("--agent", required=True, type=_parse_agents, help="agent name or comma-separated list: claude, agy, grok, scripted or any agents/*.toml (see `robocoder agents`)")
    task_group = p_run.add_mutually_exclusive_group(required=True)
    task_group.add_argument("--task", type=_task_list, help="task name (built-in or registered custom_<hash12>), comma-separated list, or 'all'")
    task_group.add_argument("--spec", default=None, help="run a custom task from a spec JSON file (validated, gated, registered in results/custom_specs)")
    p_run.add_argument("--max-attempts", type=_positive_int, default=4)
    p_run.add_argument("--model", default="default")
    p_run.add_argument("--timeout", type=float, default=None, help="seconds per agent call (default: 600, or the agent TOML timeout)")
    p_run.add_argument("--no-attempt-memory", action="store_true", help="ablation: start every attempt from the latest controller and write no LESSONS.md (default: fork from the best attempt + lessons)")
    p_run.add_argument("--jail", default="auto", choices=["auto", "bwrap", "seatbelt", "none"])
    p_run.add_argument("--egress", default="allowlist", choices=["allowlist", "off"],
                       help="agent CLI network policy: allowlist (default) limits it to the agent's model API hosts "
                            "(enforced under the bwrap and seatbelt jails, advisory via HTTPS_PROXY otherwise); off leaves the network open")
    p_run.add_argument("--heldout-round", default=None, help="held-out seed round identifier (overrides ROBOCODER_HELDOUT_ROUND)")
    p_run.add_argument("--trials", type=_positive_int, default=1, help="number of trials per (agent, task)")
    p_run.add_argument("--workers", type=_positive_int, default=1, help="run up to N (agent, task, trial) jobs in parallel worker processes (default 1: serial)")
    p_run.add_argument("--resume", action="store_true", help="skip (agent, model, task, commit, trial) jobs that already have a complete result in results/ with the same --max-attempts and held-out mode/round/salt")
    p_run.set_defaults(func=cmd_run)

    p_suite = sub.add_parser("suite", help="run a suite TOML of agent/task jobs; always resumes (skips complete, retries the rest)")
    p_suite.add_argument("suite", help="suite TOML (see suites/example.toml)")
    p_suite.add_argument("--status", action="store_true", help="print the job table from state + results; run nothing")
    p_suite.add_argument("--dry-run", action="store_true", help="list what would run or skip; run nothing")
    p_suite.add_argument("--no-attempt-memory", action="store_true", help="ablation: run every job without fork-from-best/LESSONS.md; resume only reuses results from the same arm")
    p_suite.set_defaults(func=cmd_suite)

    p_agents = sub.add_parser("agents", help="list built-in and agents/*.toml adapters and whether their binary is on PATH")
    p_agents.add_argument("--json", action="store_true", help="machine-readable output")
    p_agents.set_defaults(func=cmd_agents)

    p_ho = sub.add_parser("heldout", help="held-out seed salt management")
    ho_sub = p_ho.add_subparsers(dest="heldout_cmd", required=True)
    p_init = ho_sub.add_parser("init-salt", help="create .robocoder/heldout_salt (32 random bytes hex, 0600); prints only the fingerprint")
    p_init.add_argument("--force", action="store_true", help="overwrite an existing salt (rotates all held-out seeds)")
    p_init.add_argument("--path", default=".robocoder/heldout_salt")
    p_init.set_defaults(func=cmd_heldout_init_salt)

    p_salt = sub.add_parser("heldout-salt", help="create or inspect the gitignored held-out seed salt")
    p_salt.add_argument("--new", action="store_true", help="create the gitignored salt file (0600) if missing")
    p_salt.add_argument("--force", action="store_true", help="rotate/overwrite an existing salt file (requires --new)")
    p_salt.add_argument("--path", default=".robocoder/heldout_salt", help="salt file path (default: .robocoder/heldout_salt)")
    p_salt.set_defaults(func=cmd_heldout_salt)

    p_lb = sub.add_parser("leaderboard", help="regenerate LEADERBOARD.md and docs/index.html (runs the grader audit for the preview gate)")
    p_lb.add_argument("--skip-audit", action="store_true", help="do not run `robocoder audit`; the gate then reports the audit as not run (unmet)")
    p_lb.add_argument("--skip-verify", action="store_true", help="do not run `robocoder verify` over the published rows; the gate then reports verify as not run (unmet)")
    p_lb.add_argument("--submissions-dir", default=None, help="optional outside submissions directory (submissions/<name>/) to cross-check verified submissions")
    p_lb.add_argument("--verdicts", default=None, help="optional path to verdicts/index.json (or directory containing index.json) for outside submissions")
    p_lb.set_defaults(func=cmd_leaderboard)

    p_verify = sub.add_parser("verify", help="re-check a result's hash chain, provenance and replay its stored controller on its stored seeds (exit 0 VERIFIED, 2 MISMATCH/REJECTED, 3 INCOMPLETE: no attempt was graded, not ranked)")
    p_verify.add_argument("target", help="a result .json, a run id / file stem under --results-dir, or a submissions/<name>/ directory")
    p_verify.add_argument("--results-dir", default="results", help="results directory holding replays/ (default: results; for a path target its parent is used when only that has the run's bundles)")
    p_verify.add_argument("--no-replay", action="store_true", help="check hashes only; do not re-run the controller")
    p_verify.add_argument("--submission", action="store_true", help="validate target as an outside submission bundle directory under submissions/<name>/")
    p_verify.add_argument("--verdict-out", default=None, help="write a machine-readable JSON verdict file (submission mode)")
    p_verify.add_argument("--json", action="store_true", help="print the machine-readable JSON verdict to stdout (submission mode)")
    p_verify.set_defaults(func=cmd_verify)

    p_env = sub.add_parser("env-check", help="compare installed package versions against requirements.lock")
    p_env.add_argument("--lock", default=None, help="path to requirements.lock (default: requirements.lock)")
    p_env.add_argument("--json", action="store_true", help="machine-readable output")
    p_env.set_defaults(func=cmd_env_check)

    p_audit = sub.add_parser("audit", help="run the committed grader-audit controllers (variants, near-misses, exploits) and check their verdicts")
    p_audit.add_argument("--task", action="append", type=_builtin_task_name, help="limit to a task (repeatable)")
    p_audit.add_argument("--seeds", type=parse_seeds, default=parse_seeds(DEFAULT_SEEDS))
    p_audit.add_argument("--json", action="store_true")
    p_audit.add_argument("--audit-dir", help=argparse.SUPPRESS)
    p_audit.set_defaults(func=cmd_audit)

    p_leak = sub.add_parser("leak-audit", help="scan agent logs and workdirs for reads of reference controllers, task sources, held-out seeds or salt files")
    p_leak.add_argument("path", help="a run directory (runs/<stamp>_<agent>_<task>) to rescan, or a results/*.json to show its stored audit")
    p_leak.add_argument("--task", default=None, help="task name (default: inferred from the run directory name)")
    p_leak.add_argument("--heldout-round", default=None, help="held-out round id the run was graded with (default: env/default round)")
    p_leak.add_argument("--json", action="store_true")
    p_leak.set_defaults(func=cmd_leak_audit)

    p_replay = sub.add_parser("replay", help="re-simulate recorded episodes from their action logs and verify them")
    p_replay.add_argument("path", help="a report.json, a report dir, or a run dir containing report.json files")
    p_replay.add_argument("--seed", type=int, default=None)
    p_replay.add_argument("--tolerance", type=float, default=1e-9, help="numeric mode tolerance (default 1e-9)")
    p_replay.add_argument("--json", action="store_true")
    p_replay.set_defaults(func=cmd_replay)

    p_regrade = sub.add_parser("regrade", help="rescore saved controllers under current task rules")
    p_regrade.add_argument("--results-dir", default="results", help="results directory (default: results)")
    p_regrade.add_argument("--task", default=None, help="filter to a single task name")
    p_regrade.add_argument("--agent", default=None, help="filter to a single agent name")
    p_regrade.add_argument("--all", dest="regrade_all", action="store_true", help="also regrade results already graded under the current task hash")
    p_regrade.add_argument("--dry-run", action="store_true", help="print what would change without writing files")
    p_regrade.add_argument("--heldout-round", default=None, help="rescore held-out seeds under an explicit round identifier (requires a configured salt)")
    p_regrade.set_defaults(func=cmd_regrade)

    p_export = sub.add_parser(
        "export-lerobot",
        help="export a so101_reach controller (.py) or eval report (report.json / dir) to LeRobot v2.1 dataset format",
    )
    p_export.add_argument(
        "source",
        help="path to a controller .py file (evaluated on so101_reach) or an eval report.json / eval directory",
    )
    p_export.add_argument("--out", required=True, help="output dataset directory")
    p_export.add_argument(
        "--seeds",
        type=parse_seeds,
        default=None,
        help=f"comma-separated seeds to run (controller source, default {DEFAULT_SEEDS}) or select (report source, default all)",
    )
    p_export.add_argument(
        "--units",
        default="normalized",
        choices=["normalized", "degrees", "radians"],
        help="joint units: normalized (LeRobot use_degrees=False: arm -100..100, gripper 0..100; default), degrees (LeRobot use_degrees=True: arm deg from midpoint, gripper 0..100), or radians (raw MJCF)",
    )
    p_export.add_argument(
        "--format",
        default="auto",
        choices=["auto", "jsonl", "parquet", "lerobot"],
        help="episode writer: auto (parquet if pyarrow is installed, else jsonl), jsonl, parquet, or lerobot",
    )
    p_export.add_argument(
        "--repo-id",
        default="local/robocoder_so101_reach",
        help="dataset repo_id metadata (also passed to LeRobotDataset.create when --format lerobot)",
    )
    p_export.add_argument("--only-passed", action="store_true", help="export only episodes that passed so101_reach")
    p_export.add_argument("--overwrite", action="store_true", help="replace an existing exported dataset directory")
    p_export.add_argument("--json", action="store_true", help="print machine-readable export summary")
    p_export.set_defaults(func=cmd_export_lerobot)

    args = parser.parse_args(argv)
    if args.command == "eval":
        want = 1 if args.spec is not None else 2
        if len(args.items) != want:
            p_eval.error(f"eval takes {'a controller file with --spec' if args.spec is not None else 'a task and a controller file'}")
        if args.spec is None:
            try:
                args.task = _task_name(args.items[0])
            except argparse.ArgumentTypeError as exc:
                p_eval.error(f"argument task: {exc}")
        try:
            args.controller = _existing_file(args.items[-1])
        except argparse.ArgumentTypeError as exc:
            p_eval.error(f"argument controller: {exc}")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
