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

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
