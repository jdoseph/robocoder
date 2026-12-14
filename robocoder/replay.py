"""Deterministic replay: re-simulate a recorded episode from its post-safety-filter action log, without the controller.

Status per seed: verified | diverged | no_replay_data | task_changed.
Domain-randomized (held-out) seeds replay too: the recorded SeedResult.randomization (physics scales + latency) is
re-applied; the log holds the controller's issued actions and replay re-runs the latency queue. Backward compatible
with nominal logs (randomization None) and older randomized logs (same issued-action recording).
Modes: bit-exact (same MuJoCo version + machine + OS as recorded: the sha256 chain must match exactly) or
tolerance (otherwise: observations compared with |a-b| <= tol*(1+|b|), tol default 1e-9, plus the verdict).
"""

from __future__ import annotations

import json
import math
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path

from robocoder.backend import MujocoBackend
from robocoder.randomize import LATENCY_KEY, NOISE_KEYS, PARAM_KEYS, load_config
from robocoder.replay_record import (
    CHAIN_SEED,
    action_log_hash,
    chain_link,
    environment,
    flatten_obs,
    load_json,
)
from robocoder.kinematics import ShadowKinematics
from robocoder.safety import SafetyEnvelope, task_safety_config
from robocoder.taskversion import task_hash
from robocoder.customtasks import CustomTaskError, resolve_task
from robocoder.types import EpisodeReport, Sample

CHECK_NAME = "replay_check.json"
DEFAULT_TOLERANCE = 1e-9
MAX_LATENCY_STEPS = 1000
STATUSES = ("verified", "diverged", "no_replay_data", "task_changed")


@dataclass
class SeedReplayResult:
    seed: int
    status: str
    mode: str | None = None  # bit-exact | tolerance
    steps: int = 0
    first_divergent_step: int | None = None
    differences: list[str] = field(default_factory=list)
    tampered: bool = False
    report: str = ""
    env_diff: dict[str, dict[str, str]] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def discover_reports(path: Path) -> list[Path]:
    """A report.json, a dir holding one, or a run dir tree containing report.json files."""
    path = Path(path)
    if path.is_file():
        return [path]
    if (path / "report.json").is_file():
        return [path / "report.json"]
    return sorted(p for p in path.rglob("report.json") if p.is_file())


_ENV_KEY_ORDER = ("mujoco", "numpy", "imageio", "pillow", "python", "machine", "system")


def _same_platform(rec: dict | None, now: dict) -> bool:
    rec = rec or {}
    return all(rec.get(k) is not None and rec.get(k) == now.get(k) for k in ("mujoco", "numpy", "machine", "system"))


def diff_environments(rec: dict | None, now: dict[str, str]) -> dict[str, dict[str, str]]:
    """Return recorded environment keys whose values differ from the current environment.

    Keys absent from either dict (e.g. imageio/pillow in older reports) are treated as unknown.
    """
    if not isinstance(rec, dict):
        return {}
    ordered = [k for k in _ENV_KEY_ORDER if k in rec and k in now]
    ordered.extend(sorted(k for k in rec if k in now and k not in _ENV_KEY_ORDER))
    diff: dict[str, dict[str, str]] = {}
    for k in ordered:
        rv, nv = rec.get(k), now.get(k)
        if rv is None or nv is None:
            continue
        if str(rv) != str(nv):
            diff[k] = {"recorded": str(rv), "current": str(nv)}
    return diff


def _close(a, b, tol: float) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if not (math.isfinite(a) and math.isfinite(b)):
        return a == b or (math.isnan(a) and math.isnan(b))
    return abs(a - b) <= tol * (1 + abs(b))


def _no_data(seed, why: str, report: Path, env_diff: dict[str, dict[str, str]] | None = None) -> SeedReplayResult:
    return SeedReplayResult(
        seed if isinstance(seed, int) else -1,
        "no_replay_data",
        differences=[why],
        report=str(report),
        env_diff=dict(env_diff) if env_diff else {},
    )


def _within(base: Path, rel: str) -> Path | None:
    """rel resolved under base, or None when it escapes (absolute path, .., symlink)."""
    root = base.resolve()
    try:
        p = (root / rel).resolve()
        p.relative_to(root)
    except (ValueError, OSError):
        return None
    return p


def replay_seed(report: EpisodeReport, report_dir: Path, seed_result, tolerance: float = DEFAULT_TOLERANCE) -> SeedReplayResult:
    try:
        return _replay_seed(report, Path(report_dir), seed_result, tolerance)
    except Exception as exc:  # a malformed or hostile recording must never crash a scan
        try:
            ediff = diff_environments(getattr(seed_result, "env", None), environment())
        except Exception:
            ediff = {}
        return SeedReplayResult(
            seed_result.seed if isinstance(seed_result.seed, int) else -1, "diverged",
            differences=[f"replay could not be evaluated: {type(exc).__name__}: {exc}"], report=str(Path(report_dir) / "report.json"),
            env_diff=ediff,
        )


def _randomization(seed_result, task) -> tuple[dict | None, int, list[str]]:
    """The recorded domain-randomization params (None for nominal/visible/older logs), its latency in control steps, and
    a list of validation errors against the task's randomize.toml (empty when the recording is acceptable)."""
    raw = getattr(seed_result, "randomization", None)
    if raw is None:
        return None, 0, []
    if not isinstance(raw, dict):
        return None, 0, ["recorded randomization is not an object"]
    config = load_config(task)
    if config is None:
        return None, 0, [f"recorded randomization but task {task.name!r} has randomization disabled (no active randomize.toml)"]
    errors: list[str] = []
    for key in sorted(map(str, set(raw) - set(PARAM_KEYS))):
        errors.append(f"recorded randomization has unknown key {key!r}")
    for key in PARAM_KEYS:
        if key not in raw:
            errors.append(f"recorded randomization is missing {key}")
            continue
        v = raw[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or (isinstance(v, float) and not math.isfinite(v)):
            errors.append(f"recorded randomization {key}={v!r} is not a finite number")
            continue
        lo, hi = config.ranges[key]
        if key == LATENCY_KEY and v != int(v):
            errors.append(f"recorded randomization {key}={v!r} is not a whole number of control steps")
        elif key in NOISE_KEYS and v < 0:
            errors.append(f"recorded randomization {key}={v!r} is negative")
        elif not lo <= v <= hi:
            errors.append(f"recorded randomization {key}={v!r} is outside the task's configured range [{lo}, {hi}]")
        elif key == LATENCY_KEY and v > MAX_LATENCY_STEPS:
            errors.append(f"recorded randomization {key}={v!r} exceeds {MAX_LATENCY_STEPS}")
    if errors:
        return None, 0, errors
    return dict(raw), int(raw[LATENCY_KEY]), []


def _replay_seed(report: EpisodeReport, report_dir: Path, seed_result, tolerance: float) -> SeedReplayResult:
    seed, rpath = seed_result.seed, report_dir / "report.json"
    now_env = environment()
    ediff = diff_environments(seed_result.env, now_env)
    if isinstance(seed, bool) or not isinstance(seed, int):
        return _no_data(seed, f"seed {seed!r} is not an integer", rpath, ediff)
    if not seed_result.replay_file:
        return _no_data(seed, "no replay data recorded (report predates deterministic replay)", rpath, ediff)
    file = _within(report_dir, str(seed_result.replay_file))
    if file is None:
        return _no_data(seed, f"replay_file {seed_result.replay_file!r} resolves outside the report directory", rpath, ediff)
    try:
        rec = load_json(file)
        if not isinstance(rec, dict):
            raise ValueError("replay file is not a JSON object")
        actions, rec_obs, rec_chain, rv = rec["actions"], rec["obs"], rec["chain"], rec["verdict"]
        if not (isinstance(actions, list) and isinstance(rec_obs, list) and isinstance(rec_chain, list) and isinstance(rv, dict)):
            raise ValueError("replay file has malformed fields")
        rv["status"], rv["reason"]  # noqa: B018
        flat_ok = all(isinstance(o, list) and all(isinstance(x, (int, float)) for x in o) for o in rec_obs) and all(
            isinstance(a, list) and all(isinstance(x, (int, float)) for x in a) for a in actions
        )
        if not flat_ok:
            raise ValueError("non-numeric obs/actions")
    except Exception as exc:  # corrupt gzip/zlib, bad JSON, wrong shapes, oversize
        return _no_data(seed, f"replay file unreadable: {file.name}: {type(exc).__name__}: {exc}", rpath, ediff)
    if not rec_obs:
        return _no_data(seed, "episode ended before step 0 (no observations recorded)", rpath, ediff)
    try:
        task = resolve_task(report.task)
    except KeyError:
        return SeedReplayResult(
            seed, "task_changed", differences=[f"task {report.task!r} no longer exists"], report=str(rpath), env_diff=ediff
        )
    except CustomTaskError as exc:
        return SeedReplayResult(
            seed, "task_changed", differences=[f"custom task {report.task!r} cannot be rebuilt: {exc}"], report=str(rpath), env_diff=ediff
        )
    now_hash = task_hash(task)
    if task.version != report.task_version or now_hash != report.task_hash:
        return SeedReplayResult(
            seed, "task_changed",
            differences=[f"recorded task version {report.task_version} hash {str(report.task_hash)[:12]}; "
                         f"current version {task.version} hash {now_hash[:12]}"],
            report=str(rpath),
            env_diff=ediff,
        )

    diffs: list[str] = []
    tampered = False
    n = len(rec_obs)
    if seed_result.action_log_sha256 and action_log_hash(actions) != seed_result.action_log_sha256:
        tampered = True
        diffs.append("action log tampered: its sha256 does not match the one recorded in report.json")
    # Self-consistency of the file (platform independent): chain recomputed from the recorded obs/actions.
    prev = CHAIN_SEED
    file_chain = []
    for k in range(n):
        prev = chain_link(prev, rec_obs[k], actions[k] if k < len(actions) else None)
        file_chain.append(prev.hex())
    if len(actions) != n - 1:
        diffs.append(f"replay file shape: {len(actions)} actions for {n} observations (expected {n - 1})")
    if len(rec_chain) != n:
        diffs.append(f"replay file chain has {len(rec_chain)} links for {n} observations")
        rec_chain = (list(rec_chain) + [None] * n)[:n]
    if seed_result.trajectory_sha256 and file_chain[-1] != seed_result.trajectory_sha256:
        tampered = True
        diffs.append("replay file does not match report.json trajectory_sha256")
    if n - 1 != seed_result.steps:
        diffs.append(f"replay has {n - 1} steps but report.json recorded {seed_result.steps}")
    # Validate the recorded randomization now, after the tamper checks, so a malformed one cannot mask `tampered`.
    params, latency, rand_errors = _randomization(seed_result, task)
    if rand_errors:
        diffs.extend(rand_errors)
        return SeedReplayResult(seed, "diverged", None, n - 1, None, diffs, tampered, str(rpath), ediff)
    max_steps = round(task.time_limit * task.control_hz)
    if n - 1 > max_steps:
        diffs.append(f"replay has {n - 1} steps, beyond the task limit of {max_steps}")
        return SeedReplayResult(seed, "diverged", None, n - 1, None, diffs, tampered, str(rpath), ediff)

    mode = "bit-exact" if _same_platform(seed_result.env, now_env) else "tolerance"
    config = task_safety_config(task)
    envelope = None
    if config is not None:
        fk = ShadowKinematics(task.xml_path, config.fk_sites, config.fk_joints) if config.uses_fk else None
        envelope = SafetyEnvelope(config, task.action_dim, None, fk)
    backend = MujocoBackend(task)
    # Held-out seeds ran under recorded domain randomization: re-apply the physics and reproduce the latency queue.
    # The log holds the actions the controller issued (before the latency queue), exactly as the episode loop saw them.
    # Sensor noise only perturbs what the controller saw, never the sim, so it needs no replay. Visible/older logs: None.
    backend.randomize(params)
    pending: deque = deque()
    backend.reset(seed)
    history: list[Sample] = []
    prev, first, v, state_trip = CHAIN_SEED, None, None, None
    for k in range(n):
        obs = backend.observe()
        history.append(Sample(k / task.control_hz, obs))
        flat = flatten_obs(obs)
        action = actions[k] if k < len(actions) else None
        prev = chain_link(prev, flat, action)
        if mode == "bit-exact":
            bad = flat != [float(x) for x in rec_obs[k]] or prev.hex()[:16] != rec_chain[k]
            if not bad and k == n - 1 and seed_result.trajectory_sha256 and prev.hex() != seed_result.trajectory_sha256:
                bad = True
        else:
            bad = len(flat) != len(rec_obs[k]) or any(not _close(a, b, tolerance) for a, b in zip(flat, rec_obs[k]))
        if bad:
            first = k
            worst = max((abs(a - b) for a, b in zip(flat, rec_obs[k])), default=0.0)
            if worst == 0.0 and mode == "bit-exact":
                diffs.append(f"trajectory diverged at step {k}: observation identical but the action applied at this step "
                             f"differs from the recorded chain ({mode} mode)")
            else:
                diffs.append(f"observation diverged at step {k} (max abs diff {worst:.3g}, {mode} mode)")
            break
        v = task.check(history)  # every prefix, as run_episode does
        if envelope is not None and state_trip is None and not envelope.tripped:
            envelope.check_state(obs, k / task.control_hz)
            if envelope.tripped:
                state_trip = (k, envelope.trip_reason)
        if v.status != "running" and k < n - 1:
            first = k
            diffs.append(f"task verdict {v.status} reached at step {k} but the recording continues to step {n - 1}")
            break
        if action is not None:
            if latency:  # same queue as episode.run_episode: the action issued at step k lands at step k + latency
                pending.append(action)
                action = pending.popleft() if len(pending) > latency else None
            if action is not None:
                backend.apply(action)
            backend.step()
    steps = n - 1

    if first is None:
        if any(c != f[:16] for c, f in zip(rec_chain, file_chain)):
            diffs.append("replay file is internally inconsistent: its observations/actions do not match its own chain")
        if v.status != rv["status"] or v.reason != rv["reason"]:
            diffs.append(f"verdict {v.status}/{v.reason} != recorded {rv['status']}/{rv['reason']}")
        for key, want in seed_result.metrics.items():
            got = v.metrics.get(key)
            same = got == want if mode == "bit-exact" else _close(got, want, tolerance)
            if not same and not (isinstance(got, float) and not math.isfinite(got) and want is None):
                diffs.append(f"metric {key}: replay {got} != recorded {want}")
        termination = rec.get("termination", "verdict")
        if state_trip is not None and termination == "verdict":
            diffs.append(f"safety envelope trips on the replayed trajectory ({state_trip[1]} at step {state_trip[0]}) "
                         f"but the recording claims a normal verdict")
        passed = termination == "verdict" and v.status == "passed" and state_trip is None
        if passed != seed_result.passed:
            diffs.append(f"passed {passed} != recorded {seed_result.passed}")
        elif termination == "verdict" and not passed and state_trip is None and v.reason != seed_result.failure_reason:
            diffs.append(f"failure_reason {v.reason} != recorded {seed_result.failure_reason}")
        elif seed_result.passed and termination != "verdict":
            diffs.append(f"report says passed but the recording terminated by {termination}")
    status = "diverged" if diffs else "verified"
    return SeedReplayResult(seed, status, mode, steps, first, diffs, tampered, str(rpath), ediff)


RUN_RESULT_HINT = (
    "this is a run result file (results/<run>.json), not an eval report; "
    "pass a run directory (runs/<run_dir>) or a report.json instead"
)


def is_run_result_file(path: Path) -> bool:
    try:
        data = json.loads(Path(path).read_text())
    except Exception:
        return False
    return isinstance(data, dict) and "seeds" not in data and "run_id" in data and "attempts" in data


def replay_report(report_path: Path, seed: int | None = None, tolerance: float = DEFAULT_TOLERANCE, write: bool = True) -> list[SeedReplayResult]:
    report_path = Path(report_path)
    try:
        report = EpisodeReport.from_json(report_path.read_text())
    except Exception as exc:  # one corrupt/foreign report.json must not abort a directory scan
        if is_run_result_file(report_path):
            return [_no_data(-1, RUN_RESULT_HINT, report_path)]
        return [_no_data(-1, f"report.json unreadable: {type(exc).__name__}: {exc}", report_path)]
    out = []
    for s in report.seeds:
        if seed is not None and s.seed != seed:
            continue
        res = replay_seed(report, report_path.parent, s, tolerance)
        res.report = str(report_path)
        out.append(res)
        if write:
            d = report_path.parent / f"seed_{s.seed}"
            if isinstance(s.seed, int) and not isinstance(s.seed, bool) and d.is_dir():
                (d / CHECK_NAME).write_text(json.dumps(res.to_dict(), indent=2))
    return out


def replay(path: Path | str, seed: int | None = None, tolerance: float = DEFAULT_TOLERANCE, write: bool = True) -> list[SeedReplayResult]:
    results: list[SeedReplayResult] = []
    for rp in discover_reports(Path(path)):
        results.extend(replay_report(rp, seed, tolerance, write))
    return results


def summarize(results: list[SeedReplayResult]) -> dict | None:
    """Compact per-attempt summary for the viewer / results index."""
    if not results:
        return None
    worst = next((s for s in ("diverged", "task_changed", "no_replay_data") if any(r.status == s for r in results)), "verified")
    # Per key: "recorded"/"current" keep the first value seen (legacy shape); when seeds recorded different values,
    # "recorded_values"/"current_values" additionally list every distinct value in first-seen order.
    seen: dict[str, dict[str, list[str]]] = {}
    for r in results:
        for k, v in r.env_diff.items():
            slot = seen.setdefault(k, {"recorded": [], "current": []})
            for side in ("recorded", "current"):
                if v[side] not in slot[side]:
                    slot[side].append(v[side])
    merged_env_diff: dict[str, dict] = {}
    for k, slot in seen.items():
        entry: dict = {"recorded": slot["recorded"][0], "current": slot["current"][0]}
        for side in ("recorded", "current"):
            if len(slot[side]) > 1:
                entry[f"{side}_values"] = slot[side]
        merged_env_diff[k] = entry
    return {
        "status": worst,
        "mode": next((r.mode for r in results if r.mode), None),
        "seeds": len(results),
        "steps": sum(r.steps for r in results),
        "first_divergent_step": next((r.first_divergent_step for r in results if r.first_divergent_step is not None), None),
        "env_diff": merged_env_diff,
    }
