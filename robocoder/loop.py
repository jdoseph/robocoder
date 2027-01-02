from __future__ import annotations

import difflib
import dataclasses
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import logging
import threading
import time
import uuid
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from robocoder import __version__
from robocoder.agents.base import Agent, agent_failure_summary, credential_values
from robocoder.agents.generic import regex_problem
from robocoder.agents.stream import progress_text
from robocoder.episode import MAX_UNSOLVED_SCORE, evaluate, report_markdown
from robocoder.explain import attempt_summary, count_changed_lines, explain_agent_error, explain_attempt
from robocoder.heldout import (
    MODE_PUBLIC_DEV,
    HeldoutConfig,
    HeldoutEval,
    evaluate_heldout_scored,
    feedback_note,
    heldout_randomization,
    heldout_report_relpath,
    heldout_seeds,
    heldout_reports_dir,
    hide_salt_env,
    resolve_heldout_config,
)
from robocoder.model_output import build_model_output
from robocoder.redact import redact, redact_obj, scrub_oversized_log, scrub_tree
from robocoder.chain import build_chain, result_digest, write_bundle
from robocoder.provenance import collect_provenance
from robocoder.webrules import summarize as summarize_web
from robocoder.quota import QuotaGuard
from robocoder.memory import LESSONS_FILE, AttemptMemo, attempt_notes, best_memo, build_lessons, fork_note, rank_value
from robocoder.leakaudit import audit_workdir, summarize_attempts
from robocoder.safety import aggregate_safety
from robocoder.sandbox import isolation_mode, resolve_jail_mode
from robocoder.taskversion import task_hash
from robocoder.types import AgentErrorRecord, AttemptRecord, EpisodeReport, RunResult, SeedResult, TaskSpec

log = logging.getLogger(__name__)
SEEDS = [0, 1, 2]
DEFAULT_MAX_CONSECUTIVE_AGENT_ERRORS = 3
LIMIT_WINDOW_BYTES = 16384  # agent-config limit regexes only see the tail of the log, one capped line at a time
MAX_LIMIT_LINE = 1000
CAUSE_DETAIL_CHARS = 1500  # raw error text kept in AgentErrorRecord.cause

_JSON_NON_STATUS_NUM = re.compile(
    r'"[^"]*(?:token|ms|sec|byte|size|count|id|pid|port|line)[^"]*"\s*:\s*\d+',
    re.IGNORECASE,
)
_LIMIT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("rate limit", re.compile(r"\brate[\s_-]*limit(?:ed|ing|s)?\b", re.IGNORECASE)),
    ("usage limit", re.compile(r"\busage[\s_-]*limit(?:ed|s)?\b", re.IGNORECASE)),
    ("weekly limit", re.compile(r"\bweekly[\s_-]*limits?\b", re.IGNORECASE)),
    ("quota", re.compile(r"\bquota\b", re.IGNORECASE)),
    ("too many requests", re.compile(r"\btoo\s+many\s+requests\b", re.IGNORECASE)),
    ("resource exhausted", re.compile(r"\bresource[\s_-]*exhausted\b", re.IGNORECASE)),
    ("429", re.compile(r"(?<![.\d])\b429\b(?![.\d])")),
)

CONTRACT = """# Controller contract

Write `controller.py` in this directory. Plain Python; you may import numpy, math and the standard library only.

    def control(obs: dict, t: float) -> list[float]:
        \"\"\"Called once per control step. Return {action_dim} floats, clipped by the harness to {low} .. {high} (a task may narrow the range for individual outputs; see TASK.md).\"\"\"

Optional: `def reset(seed: int) -> None`, called at the start of each episode. Module-level state persists within one episode.

You cannot run the simulator. Edit `controller.py` only. The harness runs it on several seeds and writes the result to `FEEDBACK.md`.
"""

STUB = '''def control(obs: dict, t: float) -> list[float]:
    return [0.0] * {action_dim}
'''

PROMPT = (
    "Read TASK.md and FEEDBACK.md in this directory. Edit controller.py so the controller solves the task. "
    "Edit controller.py only. You cannot run the simulator; the harness will run your controller and return feedback."
)


RUN_ID_HEX_CHARS = 16  # results written before this used 8; readers accept any run_id string


def new_run_id() -> str:
    return uuid.uuid4().hex[:RUN_ID_HEX_CHARS]


def git_commit() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=Path(__file__).parent, capture_output=True, text=True, check=True
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def _rel_paths(paths: list[Path], root: Path, secrets: Iterable[str] = ()) -> list[str]:
    """Paths relative to root (never contents), redacted, newlines escaped, sorted and de-duplicated; bare name as fallback."""
    out = set()
    for p in paths:
        try:
            rel = Path(p).relative_to(root).as_posix()
        except ValueError:
            rel = Path(p).name
        out.add(redact(rel, tuple(secrets)).replace("\r", "\\r").replace("\n", "\\n"))
    return sorted(out)


def drop_note(rel: list[str], limit: int = 20) -> str:
    """FEEDBACK.md paragraph telling the agent which files the harness removed while redacting (count + paths only)."""
    if not rel:
        return ""
    shown = ", ".join(rel[:limit]) + (f", ... (+{len(rel) - limit} more)" if len(rel) > limit else "")
    return f"Note: {len(rel)} file(s) in your workdir could not be redacted and were removed: {shown}\n\n"


def prepare_workdir(task: TaskSpec, workdir: Path, previous_code: str, previous: EpisodeReport | None, previous_eval: Path | None, note: str = "", explanation: str = "") -> None:
    workdir.mkdir(parents=True, exist_ok=True)
    low, high = task.action_range
    contract = CONTRACT.format(action_dim=task.action_dim, low=low, high=high)
    (workdir / "TASK.md").write_text(task.readme_path.read_text() + "\n" + contract)
    (workdir / "controller.py").write_text(previous_code)
    feedback = workdir / "feedback"
    if feedback.exists():
        shutil.rmtree(feedback)
    if previous is None or previous_eval is None:
        (workdir / "FEEDBACK.md").write_text(f"{note}No previous attempt. Write the first controller.\n")
        return
    _pat = shutil.ignore_patterns("*.gif", "report.json", "replay*.json*")

    def _skip(d, names):
        return set(_pat(d, names)) | {n for n in names if (Path(d) / n).is_symlink()}

    shutil.copytree(previous_eval, feedback, symlinks=True, ignore=_skip)
    text = report_markdown(previous).replace(str(previous_eval), "feedback")
    summary = f"In plain English: {explanation}\n\n" if explanation else ""
    (workdir / "FEEDBACK.md").write_text(f"Result of your previous controller.\n\n{summary}{note}{text}")


def pick_clip_seed(report: EpisodeReport) -> SeedResult | None:
    """The seed whose GIF becomes the clip: the first failing seed, else seed 0; falls back to the next seed with a GIF."""
    ordered = sorted(report.seeds, key=lambda s: (s.passed, s.seed))
    return next((s for s in ordered if s.gif), None)


def make_clip(report: EpisodeReport, dest: Path, chosen: SeedResult | None = None) -> bool:
    """Encodes the pick_clip_seed() GIF (or `chosen`) as MP4. Returns False if there is nothing to encode or encoding fails."""
    chosen = chosen or pick_clip_seed(report)
    if chosen is None:
        return False
    try:
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError):  # RuntimeError: installed, but it finds no binary (#141)
        ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-y", "-loglevel", "error", "-i", chosen.gif,
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dest),
    ]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=60).returncode == 0 and dest.exists()
    except (OSError, subprocess.TimeoutExpired):
        return False


def _copy_workdir(src: Path, dst: Path) -> None:
    """Copy a scrubbed workdir. Symlinks whose resolved target stays inside src are kept as relative links (never
    dereferenced); links escaping the tree (they could point at unscrubbed files) are dropped."""
    root = src.resolve()

    def inside(link: Path) -> bool:
        try:
            link.resolve().relative_to(root)
            return True
        except (ValueError, OSError, RuntimeError):
            return False

    def ignore(d: str, names: list[str]) -> list[str]:
        return [n for n in names if (Path(d) / n).is_symlink() and not inside(Path(d) / n)]

    shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True, ignore=ignore)
    for link in src.rglob("*"):
        if not link.is_symlink() or not inside(link):
            continue
        new = dst / link.relative_to(src)
        target = dst.resolve() / link.resolve().relative_to(root)
        try:
            new.unlink()
            os.symlink(os.path.relpath(target, new.parent.resolve()), new)
        except OSError:
            pass


def _redact_report(report: EpisodeReport, secrets: Sequence[str]) -> EpisodeReport:
    try:
        d = json.loads(report.to_json())
        new = redact_obj(d, secrets)
        if new == d:
            return report
        return EpisodeReport.from_json(json.dumps(new))
    except Exception:
        log.exception("could not redact in-memory report")
        try:
            return dataclasses.replace(report, seeds=[
                dataclasses.replace(x, message=redact(x.message, secrets)) for x in report.seeds])
        except Exception:
            return dataclasses.replace(report, seeds=[])


def summarize(report: EpisodeReport) -> tuple[list[str], str]:
    reasons = sorted({s.failure_reason for s in report.seeds if s.failure_reason})
    failing = next((s for s in report.seeds if not s.passed), None)
    return reasons, (f"seed {failing.seed}: {failing.message}" if failing else "all seeds passed")


def attempt_score(report: EpisodeReport, heldout: HeldoutEval | None, passed: bool) -> float | None:
    """Mean score over all seeds evaluated in an attempt (visible + held-out); 1.0 iff passed, capped at 0.99 otherwise."""
    vis = [float(s.score) for s in report.seeds if s.score is not None and math.isfinite(s.score)]
    if not vis:
        return None
    if passed:
        return 1.0
    total_score = sum(vis)
    total_seeds = len(vis)
    if (
        heldout is not None
        and heldout.total > 0
        and heldout.mean_score is not None
        and math.isfinite(heldout.mean_score)
    ):
        total_score += heldout.mean_score * heldout.total
        total_seeds += heldout.total
    return min(MAX_UNSOLVED_SCORE, max(0.0, total_score / total_seeds))


def detect_agent_limit(log_text: str, extra_patterns: Sequence[str] = ()) -> str | None:
    """Label of the first rate/usage-limit signature in log_text, or None. extra_patterns are agent-config regexes (case-insensitive)."""
    if not log_text:
        return None
    cleaned = _JSON_NON_STATUS_NUM.sub("", log_text)
    for label, pattern in _LIMIT_PATTERNS:
        if pattern.search(cleaned):
            return label
    window = log_text[-LIMIT_WINDOW_BYTES:]
    for raw in extra_patterns:
        if regex_problem(raw) is not None:  # never run a pattern that could backtrack catastrophically
            continue
        # per line with a length cap: bounds the work of an (already validated) config regex
        for line in window.splitlines():
            if re.search(raw, line[:MAX_LIMIT_LINE], re.IGNORECASE):
                return f"agent pattern {raw!r}"
    return None


def _leak_seeds(task: TaskSpec, cfg: HeldoutConfig) -> list[int]:
    """The run's real held-out seeds for this task (salted ones are private; findings redact them)."""
    try:
        return list(heldout_seeds(task.name, config=cfg))
    except Exception:
        return []


def _safe_file(path: Path, workdir: Path) -> bool:
    """True iff path is a regular, non-symlink file that resolves inside workdir."""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        path.resolve().relative_to(workdir.resolve())
        return True
    except (OSError, ValueError):
        return False


def _read_agent_log(log_path: Path | None, workdir: Path | None = None, secrets: Sequence[str] = ()) -> str:
    if log_path is None:
        return ""
    if workdir is not None and not _safe_file(log_path, workdir):
        return ""
    try:
        if workdir is not None:
            return redact(log_path.read_text(encoding="utf-8", errors="replace"), secrets)
        return log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def solve(
    task: TaskSpec,
    agent: Agent,
    max_attempts: int,
    out_dir: Path,
    results_dir: Path | None = None,
    render: bool = True,
    jail: str | None = None,
    max_consecutive_agent_errors: int = DEFAULT_MAX_CONSECUTIVE_AGENT_ERRORS,
    heldout_round: str | None = None,
    trial: int = 0,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    cancel: threading.Event | Callable[[], bool] | None = None,
    attempt_memory: bool = True,
    quota: QuotaGuard | None = None,
) -> RunResult:
    """Runs the attempt loop. With results_dir, also saves the run JSON, final controller and clips there.

    on_event receives structured dicts (`type`: run_started, attempt_started, agent_done, eval_done, attempt_finished,
    cancelled, run_finished); exceptions it raises are logged and ignored. cancel is a threading.Event or a callable,
    checked before each attempt, after each agent call and after each evaluation, and handed to every visible-seed episode as its estop (tasks with a safety envelope stop mid-episode); a cancelled run is recorded with
    stopped_reason='cancelled' (an attempt whose agent call finished but was not evaluated is discarded).
    attempt_memory (default on; recorded in provenance): the next attempt starts from the best attempt so far (by score) and gets
    a harness-written LESSONS.md; off restores the old start-from-latest behaviour for ablations.
    quota (given by `robocoder suite`): wait for a usage limit to reset and make the same call again; None ends the run at a limit.
    Anything the agent wrote is scrubbed of the agent's `secrets` and generic API-key shapes (robocoder/redact.py)."""
    if max_consecutive_agent_errors < 1:
        raise ValueError("max_consecutive_agent_errors must be at least 1")
    if trial < 0:
        raise ValueError("trial must be >= 0")
    resolved_jail = resolve_jail_mode(getattr(agent, "jail", "auto") if jail is None else jail)
    heldout_cfg = resolve_heldout_config(round_id=heldout_round)
    run_id = new_run_id()
    stub = STUB.format(action_dim=task.action_dim)
    code, report, prev_eval, eval_note, retry_note, drop_next = stub, None, None, "", "", ""
    prev_explanation, prev_summary = "", None
    attempts: list[AttemptRecord] = []
    agent_errors: list[AgentErrorRecord] = []
    web_uses: list[dict[str, Any] | None] = []
    stopped_reason: str | None = None
    consecutive_errors = 0
    call_index = 0
    reported_model: str | None = None
    leak_seeds = _leak_seeds(task, heldout_cfg)
    leak_secrets = [heldout_cfg._salt] if heldout_cfg._salt else []
    error_audits: list[dict] = []
    chain_entries: list[dict] = []
    chain_bytes = 0
    chain_ok = True
    secrets = tuple(getattr(agent, "secrets", ()) or ())
    log_secrets = (*secrets, *credential_values(agent))  # error texts are stored and shown
    memos: list[AttemptMemo] = []
    eval_notes: dict[int, str] = {}
    last_code = code
    fork_note_text = ""

    def emit(type_: str, **fields: Any) -> None:
        if on_event is None:
            return
        try:
            on_event({"type": type_, **fields})
        except Exception:
            log.exception("on_event callback failed for %s; continuing", type_)

    def cancelled() -> bool:
        if cancel is None:
            return False
        try:
            return bool(cancel() if callable(cancel) else cancel.is_set())
        except Exception:
            log.exception("cancel check failed; continuing")
            return False

    def keep_output(name: str, n: int, call: Any, log_text: str, code: str | None = None, failure: str | None = None,
                    cause: dict | None = None) -> dict[str, str]:
        """Saves what the model answered for people to read; the event field that names the file, or {} when it could not be saved."""
        rel = f"model_output/{name}.json"
        try:
            data = build_model_output(agent, call, log_text, n, code, failure, [*log_secrets, *leak_secrets], cause)
            atomic_write_text(out_dir / rel, json.dumps(data, indent=2))
        except Exception:  # never the reason that a run ends
            log.exception("could not save the model output of attempt %d", n)
            return {}
        return {"model_output": rel}

    quota_waits = quota.before_job(agent, cancelled) if quota is not None else []
    paused = 0.0  # seconds of waiting since `start`
    started = datetime.now(timezone.utc)
    start = time.monotonic()
    emit("run_started", run_id=run_id, task=task.name, agent=agent.name, model=agent.model, max_attempts=max_attempts)
    with tempfile.TemporaryDirectory(prefix="robocoder_attempts_") as scratch_name:
        scratch = Path(scratch_name)
        while len(attempts) < max_attempts:
            if cancelled():
                stopped_reason = "cancelled"
                break
            n = len(attempts) + 1
            call_index += 1
            workdir = scratch / f"call_{call_index}"
            prepare_workdir(task, workdir, code, report, prev_eval, fork_note_text + retry_note + eval_note + drop_next, prev_explanation)
            if attempt_memory and memos:
                (workdir / LESSONS_FILE).write_text(build_lessons(memos, best_memo(memos)))
            emit("attempt_started", attempt=n, call=call_index)
            with hide_salt_env():
                call = agent.write_controller(workdir, PROMPT)
            web_uses.append(redact_obj(call.web, log_secrets))
            sent_drop, drop_next = drop_next, ""  # the note was written into this workdir's FEEDBACK.md; the next one only reports this attempt's drops
            oversized_log = scrub_oversized_log(call.log_path, log_secrets) if call.log_path is not None and _safe_file(call.log_path, workdir) else None
            dropped: list[Path] = []
            scrub_tree(workdir, secrets, dropped)
            emit("agent_done", attempt=n, ok=call.ok, seconds=round(call.seconds, 2),
                 input_tokens=call.input_tokens, output_tokens=call.output_tokens, cost_usd=call.cost_usd)
            if cancelled():
                stopped_reason = "cancelled"
                break
            log_text = oversized_log if oversized_log is not None else _read_agent_log(call.log_path, workdir, log_secrets)
            leak = audit_workdir(workdir, task, log_path=call.log_path, log_text=oversized_log, heldout_seeds=leak_seeds, secrets=leak_secrets)
            scan = getattr(agent, "limit_text", None)
            limit_text = scan(log_text) if scan else log_text
            limit_match = detect_agent_limit(limit_text, getattr(agent, "limit_patterns", ()))
            if call.reported_model:
                reported_model = redact(call.reported_model, secrets)

            controller = workdir / "controller.py"
            error: tuple[str, str] | None = None
            new_code = ""
            if not call.ok:
                if limit_match is not None:
                    error = ("agent_limit", f"agent stopped due to usage/rate limit ({limit_match})")
                else:
                    detail = agent_failure_summary(log_text)
                    error = ("agent_failed", "agent call failed" + (f": {detail}" if detail else ""))
            else:
                try:
                    if not _safe_file(controller, workdir):
                        raise OSError("controller.py is missing or is a symlink/outside the workdir")
                    new_code = redact(controller.read_text(encoding="utf-8"), secrets)
                except (OSError, UnicodeDecodeError) as exc:
                    if limit_match is not None:
                        error = ("agent_limit", f"agent stopped due to usage/rate limit ({limit_match})")
                    else:
                        error = ("controller_unreadable", f"controller.py could not be read: {exc}")
                else:
                    if new_code == code and limit_match is not None:
                        error = ("agent_limit", f"agent stopped due to usage/rate limit ({limit_match})")

            if error is not None:
                reason, message = error
                raw = message if call.ok else agent_failure_summary(log_text, CAUSE_DETAIL_CHARS)
                progress = redact_obj(call.progress, log_secrets)
                if progress is not None:  # in the details only: the next prompt stays as it was
                    raw = f"{raw}\n{progress_text(progress)}"
                cause = redact_obj(explain_agent_error(agent, reason, call.failure, raw), log_secrets)
                agent_errors.append(AgentErrorRecord(
                    attempt=n,
                    reason=reason,
                    message=message,
                    agent_seconds=round(call.seconds, 2),
                    input_tokens=call.input_tokens,
                    output_tokens=call.output_tokens,
                    cost_usd=call.cost_usd,
                    leak_audit=leak,
                    scrub_dropped=_rel_paths(dropped, workdir, secrets) or None,
                    cause=cause,
                    progress=progress,
                ))
                error_audits.append(leak)
                _copy_workdir(workdir, out_dir / f"agent_error_{len(agent_errors)}")
                kept = keep_output(f"agent_error_{len(agent_errors)}", n, call, log_text, failure=message, cause=cause)
                if reason == "agent_limit":
                    emit("attempt_finished", attempt=n, passed=False, error=reason, message=message, cause=cause, **kept)
                    wait_start = time.monotonic()
                    waited = quota.after_limit(limit_text, n, cancelled) if quota is not None else None
                    if waited is None:
                        stopped_reason = "agent_limit"
                        break
                    paused += time.monotonic() - wait_start
                    quota_waits.append(waited)
                    drop_next = sent_drop  # the next call gets the same files as this one
                    continue
                consecutive_errors += 1
                if consecutive_errors >= max_consecutive_agent_errors:
                    stopped_reason = "agent_error"
                    emit("attempt_finished", attempt=n, passed=False, error=reason, message=message, cause=cause, **kept)
                    break
                retry_note = message + "\n\n"
                drop_next = drop_note(_rel_paths(dropped, workdir, secrets))
                emit("attempt_finished", attempt=n, passed=False, error=reason, message=message, cause=cause, **kept)
                continue

            consecutive_errors = 0
            retry_note = ""
            eval_dir = workdir / "eval"
            eval_start = time.monotonic()
            report = evaluate(task, controller, SEEDS, eval_dir, render=render, estop=cancelled if cancel is not None else None)
            eval_seconds = time.monotonic() - eval_start
            scrub_tree(workdir, secrets, dropped)
            report = _redact_report(report, secrets)
            if cancelled():
                stopped_reason = "cancelled"
                break
            emit("eval_done", attempt=n, passed=report.passed, seconds=round(eval_seconds, 2), seeds=[
                {"seed": s.seed, "passed": s.passed, "score": s.score, "message": redact(s.message, secrets),
                 "failure_reason": s.failure_reason} for s in report.seeds])

            if cancelled():  # a listener may cancel on eval_done
                stopped_reason = "cancelled"
                break
            clip = None
            clip_seed = clip_seed_passed = None
            if results_dir is not None and render:
                rel = f"clips/{run_id}_a{n}.mp4"
                chosen = pick_clip_seed(report)
                if chosen is not None and make_clip(report, results_dir / rel, chosen):
                    clip, clip_seed, clip_seed_passed = rel, chosen.seed, chosen.passed

            reasons, message = summarize(report)
            try:
                from robocoder.replay import replay as _replay, summarize as _replay_summary
                replay_info = _replay_summary(_replay(eval_dir))
            except Exception:
                replay_info = None
            heldout_passed = heldout_rate = heldout_rand = heldout_report_ptr = None
            ho_dropped_rel: list[str] = []
            heldout_eval: HeldoutEval | None = None
            eval_note = ""
            if report.passed:
                ho_rel = heldout_report_relpath(heldout_cfg, run_id, n) if results_dir is not None else None
                heldout_eval = evaluate_heldout_scored(
                    task, controller, config=heldout_cfg,
                    out_dir=heldout_reports_dir() / ho_rel if ho_rel is not None else None,
                    estop=cancelled if cancel is not None else None,
                )
                heldout_report_ptr = (ho_rel / "report.json").as_posix() if ho_rel is not None else None
                if ho_rel is not None:
                    ho_root = heldout_reports_dir() / ho_rel
                    ho_dropped: list[Path] = []
                    scrub_tree(ho_root, secrets, ho_dropped)
                    # relative to the report dir (never the salted path); recorded, never shown to the agent
                    ho_dropped_rel = ["heldout:" + r for r in _rel_paths(ho_dropped, ho_root, secrets)]
                if cancelled():  # the held-out run was cut short: its numbers are partial, discard the attempt
                    stopped_reason = "cancelled"
                    break
                failed, total = heldout_eval.failed, heldout_eval.total
                heldout_rand = heldout_randomization(heldout_eval.report) if heldout_eval.report else None
                heldout_passed, heldout_rate = failed == 0, round((total - failed) / total, 4)
                if failed:
                    reasons = ["heldout_failed"]
                    message = feedback_note(failed, total)
                    eval_note = message + "\n\n"
            dropped_rel = _rel_paths(dropped, workdir, secrets)
            drop_next = drop_note(dropped_rel)
            attempt_passed = report.passed and heldout_passed is True
            seed_rows = [{"seed": x.seed, "passed": x.passed, "failure_reason": x.failure_reason, "sim_time": float(x.sim_time)} for x in report.seeds]
            feedback_rel = None
            if results_dir is not None:
                feedback_rel = f"feedback/{run_id}_a{n}.md"
                try:
                    atomic_write_text(results_dir / feedback_rel, redact(f"{eval_note}{drop_next}{report_markdown(report)}".replace(str(eval_dir), "feedback"), [*secrets, *leak_secrets]))
                except OSError:
                    log.exception("could not save feedback for attempt %d", n)
                    feedback_rel = None
            diff = "".join(difflib.unified_diff(
                last_code.splitlines(keepends=True), new_code.splitlines(keepends=True), "previous/controller.py", "controller.py"
            ))
            attempt_score_value = attempt_score(report, heldout_eval, attempt_passed)
            # hidden-seed results must not leak beyond the existing failed/total count: no blended score then
            expl_score = None if heldout_eval is not None else attempt_score_value
            try:
                explanation = explain_attempt(
                    report.seeds, prev_summary, score=expl_score,
                    heldout_failed=failed if heldout_eval is not None else None,
                    heldout_total=total if heldout_eval is not None else None,
                    changed_lines=count_changed_lines(diff) if n > 1 else None)
            except Exception:  # an explanation bug must never abort a run
                explanation = ""
            base_diff = diff if last_code == code else "".join(difflib.unified_diff(
                code.splitlines(keepends=True), new_code.splitlines(keepends=True), "previous/controller.py", "controller.py"))
            attempts.append(AttemptRecord(
                attempt=n,
                passed=attempt_passed,
                failure_reasons=reasons,
                agent_seconds=round(call.seconds, 2),
                eval_seconds=round(eval_seconds, 2),
                message=message,
                controller_code=new_code,
                diff_from_previous=diff,
                input_tokens=call.input_tokens,
                output_tokens=call.output_tokens,
                cost_usd=call.cost_usd,
                clip=clip,
                clip_seed=clip_seed,
                clip_seed_passed=clip_seed_passed,
                heldout_passed=heldout_passed,
                heldout_pass_rate=heldout_rate,
                heldout_total=total if heldout_eval is not None else None,
                heldout_randomization=heldout_rand,
                heldout_report=heldout_report_ptr,
                safety=aggregate_safety([r.safety for r in report.seeds]),
                replay=replay_info,
                anti_cheat=report.anti_cheat,
                score=attempt_score_value,
                leak_audit=leak,
                explanation=explanation,
                seeds=seed_rows,
                feedback=feedback_rel,
                scrub_dropped=[*dropped_rel, *ho_dropped_rel] or None,
            ))
            if results_dir is not None:
                try:
                    entry, size = write_bundle(results_dir, dict(
                        run_id=run_id, attempt=n, task=task.name, task_version=task.version, task_hash=task_hash(task),
                        controller_code=new_code, report=report, report_dir=eval_dir,
                        heldout=heldout_eval.report if heldout_eval else None), chain_bytes)
                    chain_entries.append(entry)
                    chain_bytes += size
                except Exception:
                    log.exception("could not write the replay bundle for attempt %d; the result gets no hash chain", n)
                    chain_ok = False  # a partial chain would look complete
            _copy_workdir(workdir, out_dir / f"attempt_{n}")
            kept = keep_output(f"attempt_{n}", n, call, log_text, code=new_code)
            last_code = new_code
            code, prev_eval = new_code, eval_dir
            prev_explanation, prev_summary = explanation, attempt_summary(report.seeds, expl_score)
            if attempt_memory:
                rec = attempts[-1]
                changed = sum(1 for ln in base_diff.splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---")))
                memos.append(AttemptMemo(
                    attempt=n, passed=rec.passed, score=report.score, rank=rank_value(report, report.score, heldout_rate),
                    reasons=tuple(reasons), message=redact(message, secrets), code=new_code, report=report, eval_dir=eval_dir,
                    heldout_pass_rate=heldout_rate, lines_changed=changed, notes=attempt_notes(report)))
                eval_notes[n] = eval_note
                best = best_memo(memos)
                code, report, prev_eval, eval_note = best.code, best.report, best.eval_dir, eval_notes[best.attempt]
                fork_note_text = fork_note(best, memos[-1])
            emit("attempt_finished", attempt=n, passed=attempts[-1].passed, score=attempts[-1].score, message=redact(message, secrets), **kept)
            if attempts[-1].passed:
                break

    result = RunResult(
        agent=agent.name,
        model=agent.model,
        reported_model=reported_model,
        task=task.name,
        solved=attempts[-1].passed if attempts else False,
        attempts_used=len(attempts),
        attempts=attempts,
        total_wall_seconds=round(time.monotonic() - start - paused, 2),
        started_at=started.isoformat(timespec="seconds"),
        harness_version=__version__,
        git_commit=git_commit(),
        run_id=run_id,
        heldout_passed=attempts[-1].heldout_passed if attempts else None,
        heldout_pass_rate=attempts[-1].heldout_pass_rate if attempts else None,
        jail=resolved_jail,
        isolation=isolation_mode(),
        agent_errors=agent_errors,
        stopped_reason=stopped_reason,
        heldout_mode=heldout_cfg.mode,
        heldout_round=heldout_cfg.round_id,
        heldout_salt_fingerprint=heldout_cfg.salt_fingerprint,
        trial=trial,
        max_attempts=max_attempts,
        provenance=collect_provenance(agent, max_attempts, reported_model, attempt_memory=attempt_memory),
        chain=None,
        quota_waits=quota_waits or None,
        web_audit=summarize_web(web_uses) if getattr(agent, "no_web", False) and agent.name != "scripted" and web_uses else None,
        task_version=task.version,
        task_hash=task_hash(task),
        score=attempts[-1].score if attempts else None,
        leak_audit=summarize_attempts(
            [a.leak_audit for a in attempts if a.leak_audit], [a.attempt for a in attempts if a.leak_audit],
            error_audits,  # numbered by agent_error_<k> index, same as `robocoder leak-audit` rescans
        ) if attempts or error_audits else None,
    )
    if results_dir is not None and chain_ok and chain_entries:
        result = dataclasses.replace(result, chain=build_chain(run_id, task_hash(task), chain_entries, result_digest(result)))
    if stopped_reason == "cancelled":
        emit("cancelled", run_id=run_id, attempts_used=len(attempts))
    if results_dir is not None:
        save_result(result, last_code, results_dir, secrets)
    emit("run_finished", run_id=run_id, solved=result.solved, attempts_used=result.attempts_used, stopped_reason=stopped_reason)
    return result


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Write text atomically via a same-directory temp file + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_path = Path(f.name)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def is_complete_result(result: RunResult) -> bool:
    """True when a RunResult finished normally (not stopped early due to agent_limit/agent_error)."""
    if result.stopped_reason:
        return False
    if not result.solved and result.attempts_used <= 0:
        return False
    return True


def _same_heldout(run: RunResult, cfg: HeldoutConfig) -> bool:
    mode = run.heldout_mode or MODE_PUBLIC_DEV
    if mode != cfg.mode:
        return False
    if cfg.mode == MODE_PUBLIC_DEV:
        return True
    return run.heldout_round == cfg.round_id and run.heldout_salt_fingerprint == cfg.salt_fingerprint


def find_completed_result(
    results_dir: Path,
    *,
    agent: str,
    model: str,
    task: str,
    commit: str | None,
    trial: int = 0,
    max_attempts: int | None = None,
    heldout: HeldoutConfig | None = None,
    attempt_memory: bool | None = None,
    no_web: bool | None = None,
    timeout: float | None = None,
) -> RunResult | None:
    """Return the latest complete RunResult in results_dir matching (agent, model, task, commit, trial).

    With max_attempts, the result must also have been run with that attempt budget (results that
    did not record a budget never match). With heldout, its held-out mode, round and salt
    fingerprint must match the given configuration (legacy results without a mode count as
    public-dev, which used the same public seeds). Issues #4 and #5. With no_web, it must have been run with
    (True) or without (False) the no-web rule of a round; with True also with that time limit per call (`timeout`).
    """
    if not results_dir.exists():
        return None
    matches: list[RunResult] = []
    for p in sorted(results_dir.glob("*.json")):
        if p.name in ("index.json", "gate.json"):
            continue
        try:
            run = RunResult.from_json(p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as exc:
            warnings.warn(f"skipping invalid result file {p}: {exc}", stacklevel=2)
            continue
        if not is_complete_result(run):
            continue
        if (
            run.agent == agent
            and run.model == model
            and run.task == task
            and run.git_commit == commit
            and run.trial == trial
            and (max_attempts is None or run.max_attempts == max_attempts)
            and (heldout is None or _same_heldout(run, heldout))
            and (attempt_memory is None or bool(run.provenance and run.provenance.attempt_memory) == attempt_memory)  # older results ran without memory
            and (no_web is None or bool(run.provenance and run.provenance.web) == no_web)
            and (not no_web or run.provenance.timeout_s == timeout)
        ):
            matches.append(run)
    if not matches:
        return None
    matches.sort(key=lambda r: (r.started_at, r.run_id))
    return matches[-1]


def save_result(result: RunResult, final_code: str, results_dir: Path, secrets: Sequence[str] = ()) -> Path:
    final_code = redact(final_code, secrets)
    stem = f"{result.started_at[:10]}_{result.agent}_{result.task}_{result.run_id}"
    atomic_write_text(results_dir / "controllers" / f"{stem}.py", final_code)
    path = results_dir / f"{stem}.json"
    data = redact_obj(json.loads(result.to_json()), secrets)  # redact values, never the JSON syntax
    if secrets and result.chain and not result.regrades:
        # the digest covers fields (agent error messages, leak audits) that redaction may rewrite on disk: seal the saved form
        from robocoder.chain import result_digest

        saved = RunResult.from_json(json.dumps(data))
        data["chain"] = {**data["chain"], "result_sha256": result_digest(saved)}
    atomic_write_text(path, json.dumps(data, indent=2))
    return path
