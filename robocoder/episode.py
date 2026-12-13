from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Sequence

import mujoco
import numpy as np

from robocoder.render import Snapshot, render_episode, snapshot
from robocoder.sandbox import ControllerFailure, ControllerProcess, isolation_mode
from robocoder.taskversion import task_hash
from robocoder.types import EpisodeReport, Sample, SeedResult, TaskSpec, Verdict

WALL_LIMIT_S = 30.0


def run_episode(task: TaskSpec, controller_path: Path, seed: int, render: bool, out_dir: Path) -> SeedResult:
    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    data = mujoco.MjData(model)
    task.reset(model, data, np.random.default_rng(seed))
    mujoco.mj_forward(model, data)

    substeps = round(1 / (task.control_hz * model.opt.timestep))
    max_steps = round(task.time_limit * task.control_hz)
    history: list[Sample] = []
    snaps: list[Snapshot] = []
    verdict = Verdict("running", None, "", {})
    failure: ControllerFailure | None = None

    try:
        with ControllerProcess(controller_path, task.action_dim, WALL_LIMIT_S) as controller:
            controller.reset(seed)
            for k in range(max_steps + 1):
                t = k / task.control_hz
                obs = task.observe(model, data)
                history.append(Sample(t, obs))
                snaps.append(snapshot(data, t))
                verdict = task.check(history)
                if verdict.status != "running":
                    break
                action = np.clip(controller.step(obs, t), *task.action_range)
                task.apply(model, data, action)
                for _ in range(substeps):
                    mujoco.mj_step(model, data)
    except ControllerFailure as exc:
        failure = exc

    rendered = render_episode(model, snaps, out_dir) if render and snaps else None
    sim_time = history[-1].t if history else 0.0
    passed = failure is None and verdict.status == "passed"
    return SeedResult(
        seed=seed,
        passed=passed,
        failure_reason=failure.reason if failure else None if passed else verdict.reason,
        message=f"{failure.message} (at t={sim_time:.2f} s)" if failure else verdict.message,
        metrics=verdict.metrics,
        sim_time=sim_time,
        steps=max(len(history) - 1, 0),
        traceback_tail=failure.traceback_tail if failure else "",
        frames=rendered.frames if rendered else [],
        contact_sheet=rendered.contact_sheet if rendered else None,
        gif=rendered.gif if rendered else None,
        render_error=rendered.error if rendered else None,
    )


def evaluate(
    task: TaskSpec, controller_path: Path, seeds: Sequence[int], out_dir: Path, render: bool = True
) -> EpisodeReport:
    if not seeds:
        raise ValueError("seeds must not be empty")
    start = time.monotonic()
    results = [run_episode(task, controller_path, seed, render, out_dir / f"seed_{seed}") for seed in seeds]
    report = EpisodeReport(
        task=task.name,
        controller_sha256=hashlib.sha256(controller_path.read_bytes()).hexdigest(),
        passed=bool(results) and all(r.passed for r in results),
        seeds=results,
        wall_seconds=round(time.monotonic() - start, 2),
        isolation=isolation_mode(),
        task_version=task.version,
        task_hash=task_hash(task),
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(report.to_json())
    return report


def report_markdown(report: EpisodeReport) -> str:
    n_passed = sum(r.passed for r in report.seeds)
    verdict = "PASSED" if report.passed else "FAILED"
    wall = "-" if report.wall_seconds is None else f"{report.wall_seconds:.1f} s"
    lines = [
        f"# {report.task}: {verdict} ({n_passed}/{len(report.seeds)} seeds)",
        "",
        f"controller sha256 `{report.controller_sha256[:12]}`, isolation `{report.isolation}`, "
        f"wall time {wall}",
        "",
        "| seed | result | failure reason | sim time (s) | metrics |",
        "|---|---|---|---|---|",
    ]
    for r in report.seeds:
        metrics = ", ".join(f"{k}={'-' if v is None else f'{v:.3g}'}" for k, v in r.metrics.items())
        sim_time = "-" if r.sim_time is None else f"{r.sim_time:.2f}"
        lines.append(
            f"| {r.seed} | {'pass' if r.passed else 'FAIL'} | {r.failure_reason or '-'} | {sim_time} | {metrics} |"
        )
    for r in report.seeds:
        lines += ["", f"## Seed {r.seed}", r.message]
        if r.traceback_tail:
            lines += ["", "Controller stderr (tail):", "```", r.traceback_tail, "```"]
        if r.contact_sheet:
            lines += ["", f"Contact sheet: {r.contact_sheet}"]
        if r.frames:
            lines += ["Frames: " + ", ".join(r.frames)]
        if r.render_error:
            lines += [f"Rendering unavailable: {r.render_error}"]
    return "\n".join(lines) + "\n"
