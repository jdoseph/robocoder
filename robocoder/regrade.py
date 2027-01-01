"""Rescore saved run results under current task rules."""

from __future__ import annotations

import tempfile
import warnings
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO
import sys

from robocoder import loop
from robocoder.chain import rechain_regrade, verify_chain
from robocoder.episode import evaluate
from robocoder.heldout import (
    MODE_SALTED,
    HeldoutConfig,
    HeldoutEval,
    evaluate_heldout_scored,
    feedback_note,
    resolve_heldout_config,
)
from robocoder.leaderboard import GATE_NAME, INDEX_NAME
from robocoder.customtasks import find_task, registry_for_results
from robocoder.tasks import TASKS
from robocoder.taskversion import task_hash
from robocoder.types import RunResult


@dataclass(frozen=True)
class RegradeSummary:
    regraded: int
    changed: int
    skipped: int
    up_to_date: int = 0
    not_regraded: int = 0  # skipped but still graded under older/unknown rules
    unreadable: int = 0  # invalid result files; ignored by the leaderboard, never flagged stale


def _verdict_label(solved: bool) -> str:
    return "SOLVED" if solved else "unsolved"


def _version_label(version: int | None) -> str:
    return "?" if version is None else f"v{version}"


def _load_controller_bytes(results_dir: Path, json_path: Path, run: RunResult) -> bytes | None:
    saved = results_dir / "controllers" / f"{json_path.stem}.py"
    if saved.is_file():
        try:
            data = saved.read_bytes()
            if data.strip():
                return data
        except OSError:
            pass
    if run.attempts:
        code = run.attempts[-1].controller_code
        if code and code.strip():
            return code.encode("utf-8")
    return None


def _resolve_run_heldout(
    run: RunResult,
    *,
    explicit_cfg: HeldoutConfig | None,
    current_salted_cfg: HeldoutConfig,
    public_dev_cfg: HeldoutConfig,
) -> tuple[HeldoutConfig | None, str | None]:
    if explicit_cfg is not None:
        return explicit_cfg, None
    if run.heldout_mode == MODE_SALTED:
        if (
            current_salted_cfg.mode == MODE_SALTED
            and run.heldout_salt_fingerprint is not None
            and current_salted_cfg.salt_fingerprint == run.heldout_salt_fingerprint
        ):
            return resolve_heldout_config(round_id=run.heldout_round), None
        fp = run.heldout_salt_fingerprint or "unknown"
        return None, f"held-out salt {fp} not available"
    return public_dev_cfg, None


def regrade_results(
    results_dir: Path,
    *,
    task_filter: str | None = None,
    agent_filter: str | None = None,
    regrade_all: bool = False,
    dry_run: bool = False,
    heldout_round: str | None = None,
    out: TextIO | None = None,
) -> RegradeSummary:
    """Rescore saved controllers in results_dir under current task rules."""
    from robocoder.cli import _task_label

    stream = sys.stdout if out is None else out
    explicit_cfg: HeldoutConfig | None = None
    if heldout_round is not None:
        explicit_cfg = resolve_heldout_config(round_id=heldout_round)
        if explicit_cfg.mode != MODE_SALTED:
            raise ValueError(
                "--heldout-round requires a configured held-out salt "
                "(set ROBOCODER_HELDOUT_SALT or run 'robocoder heldout-salt --new')"
            )
    current_salted_cfg = resolve_heldout_config()
    public_dev_cfg = resolve_heldout_config(salt="")
    commit = loop.git_commit()
    registry = registry_for_results(results_dir)
    current_hashes: dict[str, str] = {name: task_hash(task) for name, task in TASKS.items()}

    def _current_hash(name: str) -> str | None:
        """Hash of a built-in, or of a custom task rebuilt from the registry (None when unregistered/tampered)."""
        if name not in current_hashes:
            custom = find_task(name, registry)
            if custom is not None:
                current_hashes[name] = task_hash(custom)
        return current_hashes.get(name)

    regraded = 0
    changed = 0
    skipped = 0
    up_to_date = 0
    unreadable = 0
    unresolved: dict[str, int] = {}

    def _unresolved(run: RunResult, reason: str) -> None:
        # Only runs the leaderboard would flag as stale count as "stay flagged".
        if run.task_hash and _current_hash(run.task) == run.task_hash:
            nonlocal up_to_date
            up_to_date += 1
            return
        unresolved[reason] = unresolved.get(reason, 0) + 1

    for p in sorted(results_dir.glob("*.json")):
        if p.name in (INDEX_NAME, GATE_NAME):
            continue
        try:
            run = RunResult.from_json(p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as exc:
            warnings.warn(f"skipping invalid result file {p}: {exc}", stacklevel=2)
            skipped += 1
            unreadable += 1
            continue

        if task_filter is not None and run.task != task_filter:
            continue
        if agent_filter is not None and run.agent != agent_filter:
            continue

        label = _task_label(run.task, registry)
        if run.stopped_reason:
            print(f"{p.name}  {label}  SKIP (incomplete: stopped_reason={run.stopped_reason})", file=stream)
            skipped += 1
            continue
        if run.attempts_used <= 0 or not run.attempts:
            print(f"{p.name}  {label}  SKIP (incomplete: zero attempts)", file=stream)
            skipped += 1
            continue

        task = TASKS.get(run.task) or find_task(run.task, registry)
        if task is None:
            from robocoder.customtasks import is_custom_name

            reason = f"custom task spec not registered in {registry} (or tampered)" if is_custom_name(run.task) else "unknown task"
            print(f"{p.name}  {label}  SKIP ({reason})", file=stream)
            skipped += 1
            _unresolved(run, "unknown task" if reason == "unknown task" else "unregistered custom task")
            continue

        current_hash = _current_hash(run.task)
        if not regrade_all and run.task_hash == current_hash:
            print(f"{p.name}  {label}  SKIP (up to date: v{task.version})", file=stream)
            skipped += 1
            up_to_date += 1
            continue

        run_heldout_cfg, skip_reason = _resolve_run_heldout(
            run,
            explicit_cfg=explicit_cfg,
            current_salted_cfg=current_salted_cfg,
            public_dev_cfg=public_dev_cfg,
        )
        if run_heldout_cfg is None:
            print(f"{p.name}  {label}  SKIP ({skip_reason})", file=stream)
            skipped += 1
            _unresolved(run, str(skip_reason))
            continue

        controller_bytes = _load_controller_bytes(results_dir, p, run)
        if controller_bytes is None:
            print(f"{p.name}  {label}  SKIP (no saved controller)", file=stream)
            skipped += 1
            _unresolved(run, "no saved controller")
            continue

        with tempfile.TemporaryDirectory(prefix="robocoder_regrade_") as tmp_name:
            tmp = Path(tmp_name)
            ctrl_path = tmp / "controller.py"
            ctrl_path.write_bytes(controller_bytes)
            report = evaluate(task, ctrl_path, loop.SEEDS, tmp / "eval", render=False)
            reasons, message = loop.summarize(report)
            heldout_passed: bool | None = None
            heldout_rate: float | None = None
            heldout_eval: HeldoutEval | None = None
            if report.passed:
                heldout_eval = evaluate_heldout_scored(task, ctrl_path, config=run_heldout_cfg)
                failed, total = heldout_eval.failed, heldout_eval.total
                heldout_passed = failed == 0
                heldout_rate = round((total - failed) / total, 4)
                if failed:
                    reasons = ["heldout_failed"]
                    message = feedback_note(failed, total)

        new_solved = bool(report.passed and heldout_passed is True)
        new_score = loop.attempt_score(report, heldout_eval, new_solved)
        verdict_changed = new_solved != run.solved
        regraded += 1
        if verdict_changed:
            changed += 1

        regrade_entry = {
            "regraded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "git_commit": commit,
            "previous": {
                "solved": run.solved,
                "score": run.score,
                "task_version": run.task_version,
                "task_hash": run.task_hash,
                "heldout_passed": run.heldout_passed,
                "heldout_pass_rate": run.heldout_pass_rate,
                "heldout_mode": run.heldout_mode,
                "heldout_round": run.heldout_round,
                "heldout_salt_fingerprint": run.heldout_salt_fingerprint,
            },
            "new": {
                "solved": new_solved,
                "score": new_score,
                "task_version": task.version,
                "task_hash": current_hash,
                "heldout_passed": heldout_passed,
                "heldout_pass_rate": heldout_rate,
                "heldout_mode": run_heldout_cfg.mode,
                "heldout_round": run_heldout_cfg.round_id,
                "heldout_salt_fingerprint": run_heldout_cfg.salt_fingerprint,
            },
            "failure_reasons": reasons,
            "message": message,
        }
        updated = replace(
            run,
            solved=new_solved,
            score=new_score,
            heldout_passed=heldout_passed,
            heldout_pass_rate=heldout_rate,
            heldout_mode=run_heldout_cfg.mode,
            heldout_round=run_heldout_cfg.round_id,
            heldout_salt_fingerprint=run_heldout_cfg.salt_fingerprint,
            task_version=task.version,
            task_hash=current_hash,
            regrades=[*run.regrades, regrade_entry],
        )
        if updated.attempts:
            # keep the last attempt's score in step with the run score
            updated = replace(updated, attempts=[*updated.attempts[:-1], replace(updated.attempts[-1], score=new_score)])

        chain_note = ""
        if run.chain:
            if verify_chain(run, results_dir):
                # never launder a row whose certificate is already broken: it stays MISMATCH
                chain_note = " [chain already invalid: not re-chained]"
            else:
                sealed, new_chain = rechain_regrade(run, updated, regrade_entry)
                updated = replace(updated, chain=new_chain, regrades=[*run.regrades, sealed])

        if not dry_run:
            loop.atomic_write_text(p, updated.to_json())

        dry_tag = " [dry-run]" if dry_run else ""
        print(
            f"{p.name}  {label}  {_verdict_label(run.solved)} -> {_verdict_label(new_solved)}  "
            f"{_version_label(run.task_version)} -> {_version_label(task.version)}{dry_tag}{chain_note}",
            file=stream,
        )

    suffix = " (dry-run)" if dry_run else ""
    not_regraded = sum(unresolved.values())
    detail = ""
    if up_to_date:
        detail += f", {up_to_date} up to date"
    if not_regraded:
        why = "; ".join(f"{n} {r}" for r, n in sorted(unresolved.items()))
        detail += f", {not_regraded} could not be regraded and stay flagged as stale ({why})"
    if unreadable:
        detail += f", {unreadable} unreadable (ignored by the leaderboard)"
    print(f"Summary: {regraded} regraded, {changed} changed, {skipped} skipped{detail}{suffix}", file=stream)
    print("Run `robocoder leaderboard` to regenerate LEADERBOARD.md, docs/index.html and results/index.json.", file=stream)
    return RegradeSummary(
        regraded=regraded, changed=changed, skipped=skipped, up_to_date=up_to_date,
        not_regraded=not_regraded, unreadable=unreadable,
    )
