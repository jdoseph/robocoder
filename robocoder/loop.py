from __future__ import annotations

import difflib
import shutil
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from robocoder import __version__
from robocoder.agents.base import Agent
from robocoder.episode import evaluate, report_markdown
from robocoder.heldout import evaluate_heldout, feedback_note
from robocoder.sandbox import isolation_mode, resolve_jail_mode
from robocoder.types import AttemptRecord, EpisodeReport, RunResult, TaskSpec

SEEDS = [0, 1, 2]

CONTRACT = """# Controller contract

Write `controller.py` in this directory. Plain Python; you may import numpy, math and the standard library only.

    def control(obs: dict, t: float) -> list[float]:
        \"\"\"Called once per control step. Return {action_dim} floats, clipped by the harness to {low} .. {high}.\"\"\"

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


def git_commit() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=Path(__file__).parent, capture_output=True, text=True, check=True
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def prepare_workdir(task: TaskSpec, workdir: Path, previous_code: str, previous: EpisodeReport | None, previous_eval: Path | None, note: str = "") -> None:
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
    shutil.copytree(previous_eval, feedback, ignore=shutil.ignore_patterns("*.gif", "report.json"))
    text = report_markdown(previous).replace(str(previous_eval), "feedback")
    (workdir / "FEEDBACK.md").write_text(f"Result of your previous controller.\n\n{note}{text}")


def make_clip(report: EpisodeReport, dest: Path) -> bool:
    """Encodes the seed 0 GIF as MP4. Returns False if there is nothing to encode or encoding fails."""
    seed0 = next((s for s in report.seeds if s.seed == 0), None)
    if seed0 is None or not seed0.gif:
        return False
    try:
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-y", "-loglevel", "error", "-i", seed0.gif,
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dest),
    ]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=60).returncode == 0 and dest.exists()
    except (OSError, subprocess.TimeoutExpired):
        return False


def summarize(report: EpisodeReport) -> tuple[list[str], str]:
    reasons = sorted({s.failure_reason for s in report.seeds if s.failure_reason})
    failing = next((s for s in report.seeds if not s.passed), None)
    return reasons, (f"seed {failing.seed}: {failing.message}" if failing else "all seeds passed")


def solve(
    task: TaskSpec,
    agent: Agent,
    max_attempts: int,
    out_dir: Path,
    results_dir: Path | None = None,
    render: bool = True,
    jail: str | None = None,
) -> RunResult:
    """Runs the attempt loop. With results_dir, also saves the run JSON, final controller and clips there."""
    resolved_jail = resolve_jail_mode(getattr(agent, "jail", "auto") if jail is None else jail)
    run_id = uuid.uuid4().hex[:8]
    started = datetime.now(timezone.utc)
    start = time.monotonic()
    stub = STUB.format(action_dim=task.action_dim)
    code, report, prev_eval, note = stub, None, None, ""
    attempts: list[AttemptRecord] = []

    with tempfile.TemporaryDirectory(prefix="robocoder_attempts_") as scratch_name:
        scratch = Path(scratch_name)
        for n in range(1, max_attempts + 1):
            workdir = scratch / f"attempt_{n}"
            prepare_workdir(task, workdir, code, report, prev_eval, note)
            call = agent.write_controller(workdir, PROMPT)

            controller = workdir / "controller.py"
            failure: tuple[str, str] | None = None
            new_code = ""
            if not call.ok:
                failure = ("agent_failed", "agent call failed")
            else:
                try:
                    new_code = controller.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    failure = ("controller_unreadable", f"controller.py could not be read: {exc}")
            if failure is not None:
                reason, message = failure
                attempts.append(AttemptRecord(
                    attempt=n,
                    passed=False,
                    failure_reasons=[reason],
                    agent_seconds=round(call.seconds, 2),
                    eval_seconds=0.0,
                    message=message,
                    input_tokens=call.input_tokens,
                    output_tokens=call.output_tokens,
                    cost_usd=call.cost_usd,
                ))
                shutil.copytree(workdir, out_dir / workdir.name, dirs_exist_ok=True)
                note = message + "\n\n"
                continue
            eval_dir = workdir / "eval"
            eval_start = time.monotonic()
            report = evaluate(task, controller, SEEDS, eval_dir, render=render)
            eval_seconds = time.monotonic() - eval_start

            clip = None
            if results_dir is not None and render:
                rel = f"clips/{run_id}_a{n}.mp4"
                clip = rel if make_clip(report, results_dir / rel) else None

            reasons, message = summarize(report)
            heldout_passed = heldout_rate = None
            note = ""
            if report.passed:
                failed, total = evaluate_heldout(task, controller)
                heldout_passed, heldout_rate = failed == 0, round((total - failed) / total, 4)
                if failed:
                    reasons = ["heldout_failed"]
                    message = feedback_note(failed, total)
                    note = message + "\n\n"
            diff = "".join(difflib.unified_diff(
                code.splitlines(keepends=True), new_code.splitlines(keepends=True), "previous/controller.py", "controller.py"
            ))
            attempts.append(AttemptRecord(
                attempt=n,
                passed=report.passed and heldout_passed is True,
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
                heldout_passed=heldout_passed,
                heldout_pass_rate=heldout_rate,
            ))
            shutil.copytree(workdir, out_dir / workdir.name, dirs_exist_ok=True)
            code, prev_eval = new_code, eval_dir
            if attempts[-1].passed:
                break

    result = RunResult(
        agent=agent.name,
        model=agent.model,
        task=task.name,
        solved=attempts[-1].passed if attempts else False,
        attempts_used=len(attempts),
        attempts=attempts,
        total_wall_seconds=round(time.monotonic() - start, 2),
        started_at=started.isoformat(timespec="seconds"),
        harness_version=__version__,
        git_commit=git_commit(),
        run_id=run_id,
        heldout_passed=attempts[-1].heldout_passed if attempts else None,
        heldout_pass_rate=attempts[-1].heldout_pass_rate if attempts else None,
        jail=resolved_jail,
        isolation=isolation_mode(),
    )
    if results_dir is not None:
        save_result(result, code, results_dir)
    return result


def save_result(result: RunResult, final_code: str, results_dir: Path) -> Path:
    stem = f"{result.started_at[:10]}_{result.agent}_{result.task}_{result.run_id}"
    (results_dir / "controllers").mkdir(parents=True, exist_ok=True)
    (results_dir / "controllers" / f"{stem}.py").write_text(final_code)
    path = results_dir / f"{stem}.json"
    path.write_text(result.to_json())
    return path
