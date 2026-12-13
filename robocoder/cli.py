from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from robocoder.episode import evaluate, report_markdown
from robocoder.tasks import TASKS, get_task

DEFAULT_SEEDS = "0,1,2"


def parse_seeds(text: str) -> list[int]:
    return [int(s) for s in text.split(",")]


def cmd_list(args: argparse.Namespace) -> int:
    for task in TASKS.values():
        print(f"{task.name:<18} {task.difficulty:<12} {task.goal}")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    task = get_task(args.task)
    controller = Path(args.controller)
    out_dir = Path(args.out) if args.out else Path("runs") / f"eval_{task.name}"
    report = evaluate(task, controller, parse_seeds(args.seeds), out_dir, render=not args.no_render)
    print(report_markdown(report))
    return 0 if report.passed else 1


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


def cmd_run(args: argparse.Namespace) -> int:
    from datetime import datetime

    from robocoder.agents import make_agent
    from robocoder.loop import solve

    names = list(TASKS) if args.task == "all" else args.task.split(",")
    agent = make_agent(args.agent, args.model, args.timeout, jail=args.jail)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    all_solved = True
    for name in names:
        task = get_task(name)
        out_dir = Path("runs") / f"{stamp}_{agent.name}_{task.name}"
        result = solve(task, agent, args.max_attempts, out_dir, Path("results"), jail=args.jail, heldout_round=args.heldout_round)
        print(f"{task.name:<18} {'SOLVED' if result.solved else 'unsolved':<9} attempts={result.attempts_used} heldout={result.heldout_pass_rate} mode={result.heldout_mode} wall={result.total_wall_seconds:.0f}s")
        all_solved &= result.solved
    return 0 if all_solved else 1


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


def cmd_leaderboard(args: argparse.Namespace) -> int:
    from robocoder.leaderboard import generate

    runs = generate(Path("results"), Path("LEADERBOARD.md"), Path("docs") / "index.html")
    print(f"wrote LEADERBOARD.md, docs/index.html and results/index.json from {len(runs)} runs")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="robocoder")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="list tasks").set_defaults(func=cmd_list)

    p_eval = sub.add_parser("eval", help="evaluate a controller on a task")
    p_eval.add_argument("task")
    p_eval.add_argument("controller")
    p_eval.add_argument("--seeds", default=DEFAULT_SEEDS)
    p_eval.add_argument("--out")
    p_eval.add_argument("--no-render", action="store_true")
    p_eval.set_defaults(func=cmd_eval)

    p_ref = sub.add_parser("reference", help="run every reference controller")
    p_ref.add_argument("--task")
    p_ref.set_defaults(func=cmd_reference)

    p_run = sub.add_parser("run", help="let a coding agent solve tasks")
    p_run.add_argument("--agent", required=True, choices=["claude", "agy", "scripted"])
    p_run.add_argument("--task", required=True)
    p_run.add_argument("--max-attempts", type=int, default=4)
    p_run.add_argument("--model", default="default")
    p_run.add_argument("--timeout", type=float, default=600.0)
    p_run.add_argument("--jail", default="auto", choices=["auto", "bwrap", "none"])
    p_run.add_argument("--heldout-round", default=None, help="held-out seed round identifier (overrides ROBOCODER_HELDOUT_ROUND)")
    p_run.set_defaults(func=cmd_run)

    p_salt = sub.add_parser("heldout-salt", help="create or inspect the gitignored held-out seed salt")
    p_salt.add_argument("--new", action="store_true", help="create the gitignored salt file (0600) if missing")
    p_salt.add_argument("--force", action="store_true", help="rotate/overwrite an existing salt file (requires --new)")
    p_salt.add_argument("--path", default=".robocoder/heldout_salt", help="salt file path (default: .robocoder/heldout_salt)")
    p_salt.set_defaults(func=cmd_heldout_salt)

    sub.add_parser("leaderboard", help="regenerate LEADERBOARD.md and docs/index.html").set_defaults(func=cmd_leaderboard)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
