from __future__ import annotations

import hashlib
import math
import time
from collections import deque
from pathlib import Path
from dataclasses import asdict, replace
from typing import Any, Callable, Mapping, Sequence

from robocoder.diagnostics import build_diagnostics, diagnostics_markdown
from robocoder.events import detect_events, events_markdown
from robocoder.plots import plot_episode
from robocoder.anticheat import aggregate_anti_cheat, format_anti_cheat_failure, merge_results, scan_file
from robocoder.backend import MujocoBackend, RobotBackend, SigintEstop, combine_estops
from robocoder.kinematics import ShadowKinematics
from robocoder.randomize import load_config, sample_params, sensor_noise_for
from robocoder.render import Snapshot, render_episode
from robocoder.safety import ESTOP, WATCHDOG, SafetyEnvelope, task_safety_config
from robocoder.sandbox import STEP_TIMEOUT_S, ControllerFailure, ControllerProcess, isolation_mode
from robocoder.taskversion import task_hash
from robocoder.replay_record import ReplayRecorder
from robocoder.types import EpisodeReport, Sample, SeedResult, TaskSpec, Verdict

WALL_LIMIT_S = 30.0
MAX_UNSOLVED_SCORE = 0.99
TIME_LIMIT_REASONS = ("step_timeout", WATCHDOG, "wall_timeout")  # measured in host time, not in simulated steps
TIME_LIMIT_RUNS = 3  # runs of one seed before a time limit that keeps moving counts as a failure
CONFIRM_WALL_SCALE = 4.0  # wall-clock allowance of a confirming run; the CPU limits do not change
WALL_PER_SIM_S = 1.5  # wall seconds allowed per simulated second, so long tasks keep the same per-step budget


def wall_limit_for(task: TaskSpec) -> float:
    """Per-episode wall limit: at least WALL_LIMIT_S, and 1.5x the task time limit (acrobot: 40 s -> 60 s)."""
    return max(WALL_LIMIT_S, WALL_PER_SIM_S * task.time_limit)


def _seed_score(
    task: TaskSpec,
    history: Sequence[Sample],
    passed: bool,
    failure: ControllerFailure | None,
    tripped: bool,
    anti_cheat_failed: bool = False,
    cancelled: bool = False,
) -> float | None:
    if task.progress is None:
        return None
    if failure is not None or tripped or anti_cheat_failed or cancelled:
        return 0.0
    if passed:
        return 1.0
    raw = float(task.progress(history))
    if not math.isfinite(raw):
        return 0.0
    return min(MAX_UNSOLVED_SCORE, max(0.0, raw))


def aggregate_seed_scores(scores: Sequence[float | None], passed: bool) -> float | None:
    finite = [float(s) for s in scores if s is not None and math.isfinite(s)]
    if not finite:
        return None
    if passed:
        return 1.0
    return min(MAX_UNSOLVED_SCORE, max(0.0, sum(finite) / len(finite)))


def run_episode(
    task: TaskSpec,
    controller_path: Path,
    seed: int,
    render: bool,
    out_dir: Path,
    estop: Callable[[], bool] | None = None,
    backend: RobotBackend | None = None,
    fk: Callable[[Sequence[float]], Mapping[str, Sequence[float]]] | None = None,
    rand_salt: str | None = None,
    randomization: Mapping[str, Any] | None = None,
    wall_scale: float = 1.0,
    recorded_stop: int | None = None,
    deadline_scale: float = 1.0,
    tight_reply: tuple[int, float] | None = None,
    guide: Sequence[Sequence[float]] | None = None,
) -> SeedResult:
    """rand_salt=None runs the nominal sim (visible seeds). A held-out salt (public-dev uses "") samples this
    seed's domain-randomized physics, sensor noise and action latency; `randomization` injects a params dict directly.
    recorded_stop replays a stored wall_timeout: the episode is cut off at that step, whatever the speed of this host.
    deadline_scale stretches the per-step reply deadline (watchdog_s) and is for verify only, never for grading. That deadline
    is counted in CPU seconds, so wall_scale alone does not stretch it; the CPU limit of the whole episode stays.
    tight_reply=(step, factor) is for verify only too: at that step the deadline is `factor` times the normal one.
    guide (verify only) holds the recorded actions. They drive the simulation, while the recording keeps what the controller
    itself answers, so that rounding differences between CPUs do not build up through the feedback loop (#143)."""
    backend = backend if backend is not None else MujocoBackend(task)
    if randomization is None and rand_salt is not None:
        config = load_config(task)
        randomization = sample_params(task, seed, rand_salt, config) if config else None
    randomization = dict(randomization) if randomization is not None else None
    noise = sensor_noise_for(task, randomization, seed, rand_salt or "") if randomization else None
    latency = int(randomization["latency_steps"]) if randomization else 0
    pending: deque = deque()
    max_steps = round(task.time_limit * task.control_hz)
    history: list[Sample] = []
    snaps: list[Snapshot] = []
    verdict = Verdict("running", None, "", {})
    failure: ControllerFailure | None = None
    cancelled = False
    envelope: SafetyEnvelope | None = None
    recorder = ReplayRecorder()
    static_ac = scan_file(controller_path)
    runtime_events: list[dict] = []
    controller: ControllerProcess | None = None
    commands: list[list[float]] = []

    # torque_off sits in the outermost finally so every exit (pass, trip, crash, timeout, jail kill, Ctrl-C,
    # a failure during startup or observe) cuts power; it is idempotent, so the extra calls are harmless.
    try:
        config = task_safety_config(task)
        if config is not None and config.uses_fk and fk is None:
            fk = ShadowKinematics(task.xml_path, config.fk_sites, config.fk_joints)
        timeouts = {"step_timeout": config.watchdog_s, "step_wall_backstop": max(4 * config.watchdog_s, 1.0)} if config and config.watchdog_s else {}
        normal_deadline = timeouts.get("step_timeout", STEP_TIMEOUT_S)
        if deadline_scale != 1.0:
            timeouts.setdefault("step_wall_backstop", 10 * STEP_TIMEOUT_S)  # else derived from the stretched deadline and stretched twice
            timeouts["step_timeout"] = deadline_scale * normal_deadline
        with SigintEstop(enabled=config is not None) as sigint:
            stop = None
            if config is not None:
                stop = combine_estops(estop, sigint)
                envelope = SafetyEnvelope(config, task.action_dim, stop, fk)
            try:
                with ControllerProcess(
                    controller_path, task.action_dim, wall_limit_for(task), allow_nonfinite=envelope is not None,
                    abort=stop if envelope is not None else None, wall_scale=wall_scale, **timeouts
                ) as controller:
                    if hasattr(backend, "randomize"):
                        backend.randomize(randomization)
                    backend.reset(seed)
                    controller.reset(seed)
                    for k in range(max_steps + 1):
                        t = k / task.control_hz
                        obs = backend.observe()
                        history.append(Sample(t, obs))
                        recorder.observe(obs)
                        snap = backend.snapshot(t) if hasattr(backend, "snapshot") else None
                        if snap is not None:
                            snaps.append(snap)
                        verdict = task.check(history)
                        if verdict.status != "running":
                            if envelope is not None:
                                envelope.check_state(obs, t)  # a final-step trip wins over pass and timeout alike
                            break
                        if envelope is None and estop is not None and estop():
                            cancelled = True  # tasks without a safety envelope still honour an external stop
                            break
                        if k == recorded_stop:
                            raise ControllerFailure("wall_timeout", "stopped at the recorded wall-clock cutoff")
                        if tight_reply is not None and k == tight_reply[0]:
                            controller.step_timeout = tight_reply[1] * normal_deadline
                        raw = controller.step(noise(obs) if noise else obs, t)  # the verifier and envelope keep the true obs
                        commands.append([float(a) for a in raw])  # what the controller asked for, before any filtering
                        if envelope is not None:
                            raw = envelope.filter(raw, obs, t)
                            if envelope.tripped:
                                break
                        recorder.action(raw)  # the post-filter action actually handed to the backend
                        if guide is not None:
                            if k >= len(guide):
                                raise ControllerFailure("wall_timeout", "the recorded actions end here")
                            raw = [float(a) for a in guide[k]]
                        if latency:  # actuator/command latency: the action issued at step k lands at step k + latency
                            pending.append(raw)
                            raw = pending.popleft() if len(pending) > latency else None
                        if raw is not None:  # until the first delayed action arrives the actuators keep their reset command
                            backend.apply(raw)
                        backend.step()
            except ControllerFailure as exc:
                if controller is None:  # it did not start
                    runtime_events.extend(exc.audit_events)
                if envelope is not None and exc.reason == "aborted":
                    envelope.trip(ESTOP, "emergency stop while waiting for the controller")
                elif envelope is not None and exc.reason == "step_timeout":
                    if stop():  # an e-stop (Ctrl-C or external) during a blocked step is not a hung controller
                        envelope.trip(ESTOP, "emergency stop during a controller step")
                    else:
                        envelope.trip(WATCHDOG, exc.message)
                else:
                    failure = exc
            if controller is not None:  # only now: the process has ended, so nothing can follow
                runtime_events.extend(controller.audit_events)
            if envelope is not None and envelope.tripped or failure is not None:
                backend.torque_off()  # immediately, before rendering or reporting
    finally:
        backend.torque_off()

    render_model = getattr(backend, "render_model", None)
    sim_time = history[-1].t if history else 0.0
    ac = merge_results(static_ac, runtime_events).to_dict()
    anti_cheat_failed = ac["status"] == "cheat"
    tripped = envelope is not None and envelope.tripped
    passed = failure is None and not tripped and not cancelled and not anti_cheat_failed and verdict.status == "passed"
    if failure:
        reason, message = failure.reason, f"{failure.message} (at t={sim_time:.2f} s)"
    elif tripped:
        reason, message = envelope.trip_reason, f"{envelope.trip_message} (at t={sim_time:.2f} s)"
    elif cancelled:
        reason, message = "cancelled", f"stopped by an external stop (at t={sim_time:.2f} s)"
    elif anti_cheat_failed:
        reason, message = "anti_cheat", format_anti_cheat_failure(ac)
    else:
        reason, message = None if passed else verdict.reason, verdict.message
    events = detect_events(history, commands, task.action_range, reason, not passed)
    rendered = render_episode(render_model, snaps, out_dir, events) if render and snaps and render_model is not None else None
    plots: list[str] = []
    if render and history:
        try:
            plots = plot_episode(history, commands, task.action_range, events, out_dir)
        except Exception:  # a plotting problem must never change the verdict
            plots = []
    termination = "controller_failure" if failure else "safety_trip" if tripped else "cancelled" if cancelled else "anti_cheat" if anti_cheat_failed else "verdict"
    replay_fields = recorder.write(out_dir, seed, verdict, termination)
    score = _seed_score(task, history, passed, failure, tripped, anti_cheat_failed, cancelled)
    return SeedResult(
        seed=seed,
        passed=passed,
        failure_reason=reason,
        message=message,
        metrics=verdict.metrics,
        sim_time=sim_time,
        steps=max(len(history) - 1, 0),
        traceback_tail=failure.traceback_tail if failure else "",
        frames=rendered.frames if rendered else [],
        contact_sheet=rendered.contact_sheet if rendered else None,
        gif=rendered.gif if rendered else None,
        render_error=rendered.error if rendered else None,
        safety=asdict(envelope.summary()) if envelope else None,
        anti_cheat=ac,
        score=score,
        diagnostics=build_diagnostics(history, commands, task.action_range, reason, not passed),
        events=events or None,
        plots=plots,
        **replay_fields,
        randomization=randomization,
    )


def _run_seed(task: TaskSpec, controller_path: Path, seed: int, render: bool, out_dir: Path, *,
              estop: Callable[[], bool] | None, rand_salt: str | None, recorded_stop: int | None) -> SeedResult:
    """One graded seed. A stalled host can push any controller over a time limit (a stall is even charged as CPU time on a
    VM), so a time-limit failure only counts once a further run stops at the same step, or no run of TIME_LIMIT_RUNS ends
    without one. The simulation is deterministic: a repeated run differs in nothing but time. Further runs get
    CONFIRM_WALL_SCALE times the wall clock (a busy host stays busy) and the same CPU limits, so a controller that only
    waits is failed for certain above that, not above the first wall limit."""
    stops: list[tuple[str | None, int]] = []
    while True:
        scale = {"wall_scale": CONFIRM_WALL_SCALE} if stops else {}
        r = run_episode(task, controller_path, seed, render, out_dir, estop=estop, rand_salt=rand_salt, recorded_stop=recorded_stop, **scale)
        stop = (r.failure_reason, r.steps)
        if r.failure_reason not in TIME_LIMIT_REASONS or stop == ("wall_timeout", recorded_stop):
            break
        confirmed = stop in stops
        stops.append(stop)
        if confirmed or len(stops) == TIME_LIMIT_RUNS or (estop is not None and estop()):
            return r
    if stops:
        r = replace(r, message=f"{r.message} [{len(stops)} earlier run(s) of this seed hit a time limit that did not repeat with more wall time]")
    return r


def evaluate(
    task: TaskSpec,
    controller_path: Path,
    seeds: Sequence[int],
    out_dir: Path,
    render: bool = True,
    rand_salt: str | None = None,
    estop: Callable[[], bool] | None = None,
    recorded_stops: Mapping[int, int] | None = None,
) -> EpisodeReport:
    """rand_salt=None: nominal physics. Otherwise every seed runs under its domain-randomized physics (held-out).
    estop is passed to every episode (an envelope trips safety_estop; without one the episode ends as 'cancelled').
    recorded_stops (seed -> step) replays stored wall_timeout cutoffs, see run_episode."""
    if not seeds:
        raise ValueError("seeds must not be empty")
    start = time.monotonic()
    results = []
    aborted = False
    for seed in seeds:
        results.append(_run_seed(task, controller_path, seed, render, out_dir / f"seed_{seed}", estop=estop, rand_salt=rand_salt,
                                 recorded_stop=(recorded_stops or {}).get(seed)))
        if estop is not None and estop():
            aborted = True
            break  # cancelled: do not start the remaining seeds (the caller discards this report)
    passed = not aborted and len(results) == len(seeds) and all(r.passed for r in results)
    report = EpisodeReport(
        task=task.name,
        controller_sha256=hashlib.sha256(controller_path.read_bytes()).hexdigest(),
        passed=passed,
        seeds=results,
        wall_seconds=round(time.monotonic() - start, 2),
        isolation=isolation_mode(),
        task_version=task.version,
        task_hash=task_hash(task),
        anti_cheat=aggregate_anti_cheat([r.anti_cheat for r in results]),
        score=aggregate_seed_scores([r.score for r in results], passed),
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(report.to_json())
    return report


def safety_line(s: dict) -> str:
    total, clamped = s["total_steps"], s["clamped_steps"]
    counts = ", ".join(f"{k}={v}" for k, v in sorted(s["clamp_counts"].items()))
    text = f"Safety envelope: {clamped} of {total} steps clamped" + (f" ({counts})" if counts else "")
    if s["trip_reason"]:
        text += f"; TRIPPED: {s['trip_reason']}"
    return text + ". Clamping did not change the verdict; a trip ends the episode as a failure."


def report_markdown(report: EpisodeReport) -> str:
    n_passed = sum(r.passed for r in report.seeds)
    verdict = "PASSED" if report.passed else "FAILED"
    wall = "-" if report.wall_seconds is None else f"{report.wall_seconds:.1f} s"
    lines = [
        f"# {report.task}: {verdict} ({n_passed}/{len(report.seeds)} seeds)",
        "",
        f"controller sha256 `{report.controller_sha256[:12]}`, isolation `{report.isolation}`, "
        f"wall time {wall}",
    ]
    if report.score is not None and math.isfinite(report.score):
        lines += ["", f"partial credit {report.score:.2f} (pass/fail is what counts)"]
    lines += [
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
        if r.diagnostics:
            lines += ["", *diagnostics_markdown(r.diagnostics)]
        if r.safety:
            lines += ["", safety_line(r.safety)]
        if r.anti_cheat and r.anti_cheat.get("status") != "clean":
            codes = ", ".join(dict.fromkeys(f["code"] for f in r.anti_cheat.get("findings", [])))
            lines += ["", f"Anti-cheat: {r.anti_cheat['status']}" + (f" ({codes})" if codes else "")]
        if r.randomization:
            lines += ["", "Randomized physics: " + ", ".join(f"{k}={v}" for k, v in r.randomization.items())]
        lines += events_markdown(r.events)
        if r.plots:
            lines += ["Plots (signals and actions over time; red marks = events / at the action limit): " + ", ".join(r.plots)]
        if r.contact_sheet:
            lines += ["", f"Contact sheet: {r.contact_sheet}"]
        if r.frames:
            lines += ["Frames: " + ", ".join(r.frames)]
        if r.render_error:
            lines += [f"Rendering unavailable: {r.render_error}"]
    return "\n".join(lines) + "\n"
