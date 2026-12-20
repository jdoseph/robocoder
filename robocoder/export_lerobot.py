"""Export SO-101 (`so101_reach`) episodes or controllers to the LeRobot v2.1 dataset format.

Software-only real-arm preparation: maps robocoder's simulated SO-101 trajectories (post-safety-filter
actions and measured joint states) onto LeRobot's `so101_follower` schema without adding heavy
dependencies.

- Optional `pyarrow`: writes standard LeRobot v2.1 `.parquet` episode files (`--format auto|parquet`).
- Optional `lerobot`: delegates to `LeRobotDataset.create` (`--format lerobot`).
- Zero extra dependencies (`--format jsonl`, or `--format auto` when `pyarrow` is absent): writes the
  same LeRobot v2.1 `meta/` files (`info.json`, `tasks.jsonl`, `episodes.jsonl`,
  `episodes_stats.jsonl`) plus per-episode `.jsonl` rows matching the Parquet column schema, and
  records provenance/safety metadata in `meta/robocoder_export.json`.

SIM ONLY: joint normalization assumes LeRobot's calibrated min/max equals the MJCF joint limits and
nothing here has been tested on physical hardware. See `docs/REAL_ARM.md`.
"""

from __future__ import annotations

import importlib
import json
import math
import shutil
import tempfile
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Sequence

import mujoco
import numpy as np

from robocoder.backend import MujocoBackend
from robocoder.episode import evaluate
from robocoder.replay import _randomization, _within, is_run_result_file, replay_seed
from robocoder.replay_record import load_json
from robocoder.safety import task_safety_config
from robocoder.tasks import get_task
from robocoder.tasks.so101_reach import task as so101
from robocoder.taskversion import task_hash
from robocoder.types import EpisodeReport, SeedResult, TaskSpec

SUPPORTED_TASKS: tuple[str, ...] = ("so101_reach",)
LEROBOT_CODEBASE_VERSION = "v2.1"
ROBOT_TYPE = "so101_follower"
CHUNKS_SIZE = 1000
DEFAULT_REPO_ID = "local/robocoder_so101_reach"

# Exact LeRobot SO-101 follower joint order and `.pos` feature names (derived from so101_reach).
JOINT_NAMES: tuple[str, ...] = tuple(so101.JOINTS)
MOTOR_FEATURE_NAMES: tuple[str, ...] = tuple(f"{name}.pos" for name in JOINT_NAMES)
UNITS: tuple[str, ...] = ("normalized", "degrees", "radians")
DATA_FORMATS: tuple[str, ...] = ("auto", "jsonl", "parquet", "lerobot")

REQUIRED_COLUMNS: tuple[str, ...] = (
    "observation.state",
    "action",
    "timestamp",
    "frame_index",
    "episode_index",
    "index",
    "task_index",
)


class ExportError(ValueError):
    """Raised when an export input, dependency, or output target is invalid."""


@dataclass(frozen=True)
class ExportSummary:
    out_dir: str
    task: str
    robot_type: str
    codebase_version: str
    data_format: str
    units: str
    fps: int
    total_episodes: int
    total_frames: int
    repo_id: str
    episodes: list[dict[str, Any]]
    warnings: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _ExtractedEpisode:
    seed: int
    passed: bool
    failure_reason: str | None
    clamped_steps: int | None
    trip_reason: str | None
    target_xyz: list[float]
    states_norm: list[list[float]]
    actions_norm: list[list[float]]


def _so101_task() -> TaskSpec:
    return get_task("so101_reach")


def _so101_model_ranges(task: TaskSpec | None = None) -> tuple[np.ndarray, np.ndarray]:
    t = task if task is not None else _so101_task()
    model = mujoco.MjModel.from_xml_path(str(t.xml_path))
    return so101.joint_ranges(model)


def so101_joint_spec() -> list[dict[str, Any]]:
    """Return the 6-joint SO-101 mapping against the vendored MJCF model."""
    lo, hi = _so101_model_ranges()
    out: list[dict[str, Any]] = []
    for idx, name in enumerate(JOINT_NAMES):
        is_arm = idx < so101.N_ARM
        out.append(
            {
                "index": idx,
                "name": name,
                "feature": MOTOR_FEATURE_NAMES[idx],
                "norm_mode": "RANGE_M100_100" if is_arm else "RANGE_0_100",
                "range_rad": [float(lo[idx]), float(hi[idx])],
                "range_deg": [float(np.rad2deg(lo[idx])), float(np.rad2deg(hi[idx]))],
                "midpoint_rad": float((lo[idx] + hi[idx]) / 2.0),
            }
        )
    return out


def to_units(
    norm_values: Sequence[float] | np.ndarray,
    lo: np.ndarray,
    hi: np.ndarray,
    units: str = "normalized",
) -> np.ndarray:
    """Convert 6-joint SO-101 values from robocoder normalized units to the requested export units.

    - `normalized`: LeRobot `use_degrees=False` (`RANGE_M100_100` for 5 arm joints, `RANGE_0_100` for gripper).
    - `degrees`: LeRobot `use_degrees=True` (`MotorNormMode.DEGREES` relative to calibrated midpoint for
      5 arm joints; `RANGE_0_100` for gripper, matching `so101_follower`).
    - `radians`: raw MuJoCo MJCF joint angles (rad) for all 6 joints.
    """
    arr = np.asarray(norm_values, dtype=np.float64)
    if arr.shape != (6,):
        raise ValueError(f"expected 6 joint values, got shape {arr.shape}")
    if units == "normalized":
        return arr.copy()
    if units == "radians":
        return so101.to_radians(arr, lo, hi)
    if units == "degrees":
        rad = so101.to_radians(arr, lo, hi)
        mid = (lo + hi) / 2.0
        out = np.empty(6, dtype=np.float64)
        out[: so101.N_ARM] = np.rad2deg(rad[: so101.N_ARM] - mid[: so101.N_ARM])
        out[so101.N_ARM :] = arr[so101.N_ARM :]  # gripper remains RANGE_0_100 in LeRobot so101_follower
        return out
    raise ValueError(f"unsupported units {units!r}; choose from {', '.join(UNITS)}")


def from_units(
    values: Sequence[float] | np.ndarray,
    lo: np.ndarray,
    hi: np.ndarray,
    units: str = "normalized",
) -> np.ndarray:
    """Inverse of `to_units`: convert exported 6-joint values back to robocoder normalized units."""
    arr = np.asarray(values, dtype=np.float64)
    if arr.shape != (6,):
        raise ValueError(f"expected 6 joint values, got shape {arr.shape}")
    if units == "normalized":
        return arr.copy()
    if units == "radians":
        return so101.to_normalized(arr, lo, hi)
    if units == "degrees":
        mid = (lo + hi) / 2.0
        rad = np.empty(6, dtype=np.float64)
        rad[: so101.N_ARM] = mid[: so101.N_ARM] + np.deg2rad(arr[: so101.N_ARM])
        rad[so101.N_ARM :] = so101.to_radians(
            np.concatenate([np.zeros(so101.N_ARM), arr[so101.N_ARM :]]), lo, hi
        )[so101.N_ARM :]
        norm = so101.to_normalized(rad, lo, hi)
        norm[so101.N_ARM :] = arr[so101.N_ARM :]
        return norm
    raise ValueError(f"unsupported units {units!r}; choose from {', '.join(UNITS)}")


def _unit_bounds(lo: np.ndarray, hi: np.ndarray, units: str) -> tuple[np.ndarray, np.ndarray]:
    low = to_units(so101.NORM_LO, lo, hi, units)
    high = to_units(so101.NORM_HI, lo, hi, units)
    return low, high


def _optional_module(name: str) -> Any | None:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def _resolve_data_format(requested: str) -> str:
    if requested not in DATA_FORMATS:
        raise ExportError(f"unsupported format {requested!r}; choose from {', '.join(DATA_FORMATS)}")
    if requested == "auto":
        if _optional_module("pyarrow") is not None and _optional_module("pyarrow.parquet") is not None:
            return "parquet"
        return "jsonl"
    if requested == "parquet":
        if _optional_module("pyarrow") is None or _optional_module("pyarrow.parquet") is None:
            raise ExportError(
                "format 'parquet' requires optional dependency 'pyarrow' "
                "(install with `pip install pyarrow` or use `--format jsonl`)"
            )
    if requested == "lerobot":
        if _optional_module("lerobot.datasets.lerobot_dataset") is None:
            raise ExportError(
                "format 'lerobot' requires optional dependency 'lerobot' "
                "(install with `pip install lerobot` or use `--format auto` / `--format jsonl`)"
            )
    return requested


def _check_out_dir(out_dir: Path, overwrite: bool) -> None:
    if out_dir.is_symlink():
        raise ExportError(f"refusing to write through symlink output path: {out_dir}")
    if out_dir.exists():
        if not out_dir.is_dir():
            raise ExportError(f"output path exists and is not a directory: {out_dir}")
        entries = list(out_dir.iterdir())
        if entries:
            if not overwrite:
                raise ExportError(
                    f"output directory already exists and is not empty: {out_dir} (pass --overwrite to replace)"
                )
            looks_like_dataset = (out_dir / "meta" / "info.json").is_file() or (
                out_dir / "meta" / "robocoder_export.json"
            ).is_file()
            if not looks_like_dataset:
                raise ExportError(
                    f"refusing to overwrite non-dataset directory {out_dir} (no meta/info.json found)"
                )


def _prepare_out_dir(out_dir: Path, overwrite: bool) -> None:
    _check_out_dir(out_dir, overwrite=overwrite)
    if out_dir.exists():
        if list(out_dir.iterdir()):
            for sub in ("meta", "data"):
                target = out_dir / sub
                if target.is_symlink():
                    raise ExportError(f"refusing to remove symlink inside output directory: {target}")
                if target.is_dir():
                    shutil.rmtree(target)
                elif target.exists():
                    target.unlink()
    else:
        out_dir.mkdir(parents=True, exist_ok=True)


def _validate_seeds(seeds: Sequence[int]) -> list[int]:
    seed_list = list(seeds)
    if not seed_list:
        raise ExportError("seeds must not be empty")
    seen: set[int] = set()
    dups: list[int] = []
    for s in seed_list:
        if isinstance(s, bool) or not isinstance(s, int) or s < 0:
            raise ExportError(f"invalid seed {s!r} (seeds must be integers >= 0)")
        if s in seen and s not in dups:
            dups.append(s)
        seen.add(s)
    if dups:
        raise ExportError(f"duplicate seed(s) requested: {dups}")
    return seed_list


def _extract_episode_from_seed(
    report: EpisodeReport,
    report_dir: Path,
    seed_result: SeedResult,
    task: TaskSpec,
) -> _ExtractedEpisode:
    check = replay_seed(report, report_dir, seed_result)
    if check.status != "verified":
        detail = "; ".join(check.differences) or check.status
        raise ExportError(f"seed {seed_result.seed} failed replay verification ({check.status}): {detail}")

    replay_path = _within(report_dir, str(seed_result.replay_file))
    if replay_path is None:
        raise ExportError(f"seed {seed_result.seed} replay_file resolves outside {report_dir}")
    rec = load_json(replay_path)
    actions = rec["actions"]
    params, latency, rand_errors = _randomization(seed_result, task)
    if rand_errors:
        raise ExportError(f"seed {seed_result.seed} has invalid randomization: {'; '.join(rand_errors)}")

    backend = MujocoBackend(task)
    backend.randomize(params)
    backend.reset(seed_result.seed)
    pending: deque[list[float]] = deque()

    states_norm: list[list[float]] = []
    actions_norm: list[list[float]] = []
    target_xyz: list[float] = [0.0, 0.0, 0.0]

    for k, act in enumerate(actions):
        obs = backend.observe()
        if k == 0:
            target_xyz = [float(x) for x in obs["target"]]
        state_vec = [float(obs["state"][feat]) for feat in MOTOR_FEATURE_NAMES]
        act_vec = [float(x) for x in act]
        if len(act_vec) != len(JOINT_NAMES):
            raise ExportError(f"seed {seed_result.seed} step {k}: expected 6 action dims, got {len(act_vec)}")
        if not all(math.isfinite(x) for x in state_vec + act_vec):
            raise ExportError(f"seed {seed_result.seed} step {k}: non-finite state or action")
        states_norm.append(state_vec)
        actions_norm.append(act_vec)

        to_apply: list[float] | None = act_vec
        if latency:
            pending.append(act_vec)
            to_apply = pending.popleft() if len(pending) > latency else None
        if to_apply is not None:
            backend.apply(to_apply)
        backend.step()

    safety = seed_result.safety if isinstance(seed_result.safety, dict) else {}
    return _ExtractedEpisode(
        seed=seed_result.seed,
        passed=bool(seed_result.passed),
        failure_reason=seed_result.failure_reason,
        clamped_steps=safety.get("clamped_steps"),
        trip_reason=safety.get("trip_reason"),
        target_xyz=target_xyz,
        states_norm=states_norm,
        actions_norm=actions_norm,
    )


def _lerobot_features_spec() -> dict[str, dict[str, Any]]:
    return {
        "observation.state": {
            "dtype": "float32",
            "shape": [len(JOINT_NAMES)],
            "names": list(MOTOR_FEATURE_NAMES),
        },
        "action": {
            "dtype": "float32",
            "shape": [len(JOINT_NAMES)],
            "names": list(MOTOR_FEATURE_NAMES),
        },
        "timestamp": {"dtype": "float32", "shape": [1], "names": None},
        "frame_index": {"dtype": "int64", "shape": [1], "names": None},
        "episode_index": {"dtype": "int64", "shape": [1], "names": None},
        "index": {"dtype": "int64", "shape": [1], "names": None},
        "task_index": {"dtype": "int64", "shape": [1], "names": None},
    }


def _episode_stats(rows: list[dict[str, Any]]) -> dict[str, dict[str, list[Any]]]:
    n = len(rows)
    stats: dict[str, dict[str, list[Any]]] = {}
    for key in ("observation.state", "action"):
        arr = np.asarray([r[key] for r in rows], dtype=np.float64)
        stats[key] = {
            "min": [float(x) for x in arr.min(axis=0)],
            "max": [float(x) for x in arr.max(axis=0)],
            "mean": [float(x) for x in arr.mean(axis=0)],
            "std": [float(x) for x in arr.std(axis=0)],
            "count": [n],
        }
    for key in ("timestamp", "frame_index", "episode_index", "index", "task_index"):
        arr = np.asarray([r[key] for r in rows], dtype=np.float64)
        stats[key] = {
            "min": [float(arr.min())],
            "max": [float(arr.max())],
            "mean": [float(arr.mean())],
            "std": [float(arr.std())],
            "count": [n],
        }
    return stats


def _build_episode_rows(
    episodes: list[_ExtractedEpisode],
    lo: np.ndarray,
    hi: np.ndarray,
    units: str,
    fps: int,
) -> list[list[dict[str, Any]]]:
    all_rows: list[list[dict[str, Any]]] = []
    global_index = 0
    for ep_idx, ep in enumerate(episodes):
        ep_rows: list[dict[str, Any]] = []
        for frame_idx, (st_norm, act_norm) in enumerate(zip(ep.states_norm, ep.actions_norm)):
            state_f32 = np.asarray(to_units(st_norm, lo, hi, units), dtype=np.float32)
            action_f32 = np.asarray(to_units(act_norm, lo, hi, units), dtype=np.float32)
            ts_f32 = float(np.float32(frame_idx / float(fps)))
            ep_rows.append(
                {
                    "observation.state": [float(x) for x in state_f32],
                    "action": [float(x) for x in action_f32],
                    "timestamp": ts_f32,
                    "frame_index": int(frame_idx),
                    "episode_index": int(ep_idx),
                    "index": int(global_index),
                    "task_index": 0,
                }
            )
            global_index += 1
        all_rows.append(ep_rows)
    return all_rows


def _write_episode_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(row, separators=(",", ":")) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_episode_parquet(path: Path, rows: list[dict[str, Any]]) -> None:
    pa = importlib.import_module("pyarrow")
    pq = importlib.import_module("pyarrow.parquet")
    path.parent.mkdir(parents=True, exist_ok=True)
    vec6 = pa.list_(pa.float32(), len(JOINT_NAMES))
    table = pa.table(
        {
            "observation.state": pa.array([r["observation.state"] for r in rows], type=vec6),
            "action": pa.array([r["action"] for r in rows], type=vec6),
            "timestamp": pa.array([r["timestamp"] for r in rows], type=pa.float32()),
            "frame_index": pa.array([r["frame_index"] for r in rows], type=pa.int64()),
            "episode_index": pa.array([r["episode_index"] for r in rows], type=pa.int64()),
            "index": pa.array([r["index"] for r in rows], type=pa.int64()),
            "task_index": pa.array([r["task_index"] for r in rows], type=pa.int64()),
        }
    )
    pq.write_table(table, path)


def _write_provenance(
    out_dir: Path,
    task: TaskSpec,
    report: EpisodeReport,
    source_kind: str,
    repo_id: str,
    units: str,
    data_format: str,
    episodes_meta: list[dict[str, Any]],
    warnings: list[str],
) -> None:
    cfg = task_safety_config(task)
    safety_limits = (
        {
            "control": cfg.control,
            "mode": cfg.mode,
            "q_min": list(cfg.q_min) if cfg.q_min is not None else None,
            "q_max": list(cfg.q_max) if cfg.q_max is not None else None,
            "max_relative_target": cfg.max_relative_target,
            "qd_max": cfg.qd_max,
            "watchdog_s": cfg.watchdog_s,
            "consecutive_clamp_trip": cfg.consecutive_clamp_trip,
        }
        if cfg is not None
        else None
    )
    payload = {
        "schema_version": 1,
        "sim_only": True,
        "task": task.name,
        "task_version": task.version,
        "task_hash": task_hash(task),
        "controller_sha256": report.controller_sha256,
        "source_kind": source_kind,
        "repo_id": repo_id,
        "robot_type": ROBOT_TYPE,
        "codebase_version": LEROBOT_CODEBASE_VERSION,
        "fps": task.control_hz,
        "units": units,
        "use_degrees": units == "degrees",
        "data_format": data_format,
        "joint_names": list(JOINT_NAMES),
        "motor_features": list(MOTOR_FEATURE_NAMES),
        "joints": so101_joint_spec(),
        "safety_limits": safety_limits,
        "assumptions": [
            "Simulation only: never run on or validated against physical SO-101 hardware.",
            "Assumes LeRobot calibration min/max equals the MJCF joint ranges in robocoder/tasks/so101_reach/so101.xml.",
            "Joint drive_mode signs, homing offsets, wrist_roll calibration offset, and motor bus latency are not modelled.",
        ],
        "warnings": warnings,
        "episodes": episodes_meta,
    }
    meta_dir = out_dir / "meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    (meta_dir / "robocoder_export.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _write_dataset(
    out_dir: Path,
    task: TaskSpec,
    report: EpisodeReport,
    episodes: list[_ExtractedEpisode],
    *,
    source_kind: str,
    units: str,
    data_format: str,
    repo_id: str,
    overwrite: bool,
) -> ExportSummary:
    resolved_format = _resolve_data_format(data_format)
    if units not in UNITS:
        raise ExportError(f"unsupported units {units!r}; choose from {', '.join(UNITS)}")

    lo, hi = _so101_model_ranges(task)
    all_rows = _build_episode_rows(episodes, lo, hi, units, task.control_hz)
    total_episodes = len(all_rows)
    total_frames = sum(len(r) for r in all_rows)
    if total_episodes == 0 or total_frames == 0:
        raise ExportError("no frames to export")

    warnings: list[str] = []
    if resolved_format == "jsonl":
        warnings.append(
            "wrote JSONL episode files because pyarrow is not installed (or --format jsonl was chosen); "
            "install pyarrow or lerobot to emit .parquet files directly for lerobot-replay"
        )
    if any(not ep.passed for ep in episodes):
        failed_seeds = [ep.seed for ep in episodes if not ep.passed]
        warnings.append(f"exported failing episode(s) for seed(s): {failed_seeds} (use --only-passed to exclude)")
    if any(ep.trip_reason for ep in episodes):
        tripped = [(ep.seed, ep.trip_reason) for ep in episodes if ep.trip_reason]
        warnings.append(f"exported episode(s) with safety trips: {tripped}")

    episodes_meta = [
        {
            "episode_index": idx,
            "seed": ep.seed,
            "passed": ep.passed,
            "failure_reason": ep.failure_reason,
            "frames": len(all_rows[idx]),
            "clamped_steps": ep.clamped_steps,
            "trip_reason": ep.trip_reason,
            "target_xyz": ep.target_xyz,
        }
        for idx, ep in enumerate(episodes)
    ]

    _prepare_out_dir(out_dir, overwrite=overwrite)

    if resolved_format == "lerobot":
        lr_mod = importlib.import_module("lerobot.datasets.lerobot_dataset")
        ds_cls = lr_mod.LeRobotDataset
        lr_features = {
            "observation.state": {
                "dtype": "float32",
                "shape": (len(JOINT_NAMES),),
                "names": list(MOTOR_FEATURE_NAMES),
            },
            "action": {
                "dtype": "float32",
                "shape": (len(JOINT_NAMES),),
                "names": list(MOTOR_FEATURE_NAMES),
            },
        }
        ds = ds_cls.create(
            repo_id=repo_id,
            fps=task.control_hz,
            features=lr_features,
            root=out_dir,
            robot_type=ROBOT_TYPE,
            use_videos=False,
        )
        for ep_rows in all_rows:
            for row in ep_rows:
                frame = {
                    "observation.state": np.asarray(row["observation.state"], dtype=np.float32),
                    "action": np.asarray(row["action"], dtype=np.float32),
                }
                ds.add_frame(frame, task=task.goal)
            ds.save_episode()
        _write_provenance(out_dir, task, report, source_kind, repo_id, units, resolved_format, episodes_meta, warnings)
    else:
        ext = "parquet" if resolved_format == "parquet" else "jsonl"
        data_path_tpl = f"data/chunk-{{episode_chunk:03d}}/episode_{{episode_index:06d}}.{ext}"
        total_chunks = max(1, math.ceil(total_episodes / CHUNKS_SIZE))

        meta_dir = out_dir / "meta"
        meta_dir.mkdir(parents=True, exist_ok=True)

        info = {
            "codebase_version": LEROBOT_CODEBASE_VERSION,
            "robot_type": ROBOT_TYPE,
            "total_episodes": total_episodes,
            "total_frames": total_frames,
            "total_tasks": 1,
            "total_videos": 0,
            "total_chunks": total_chunks,
            "chunks_size": CHUNKS_SIZE,
            "fps": task.control_hz,
            "splits": {"train": f"0:{total_episodes}"},
            "data_path": data_path_tpl,
            "video_path": None,
            "features": _lerobot_features_spec(),
        }
        (meta_dir / "info.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
        (meta_dir / "tasks.jsonl").write_text(
            json.dumps({"task_index": 0, "task": task.goal}) + "\n", encoding="utf-8"
        )

        ep_lines: list[str] = []
        stat_lines: list[str] = []
        for ep_idx, ep_rows in enumerate(all_rows):
            ep_chunk = ep_idx // CHUNKS_SIZE
            rel_data = data_path_tpl.format(episode_chunk=ep_chunk, episode_index=ep_idx)
            target_file = out_dir / rel_data
            if resolved_format == "parquet":
                _write_episode_parquet(target_file, ep_rows)
            else:
                _write_episode_jsonl(target_file, ep_rows)
            ep_lines.append(
                json.dumps({"episode_index": ep_idx, "tasks": [task.goal], "length": len(ep_rows)})
            )
            stat_lines.append(json.dumps({"episode_index": ep_idx, "stats": _episode_stats(ep_rows)}))

        (meta_dir / "episodes.jsonl").write_text("\n".join(ep_lines) + "\n", encoding="utf-8")
        (meta_dir / "episodes_stats.jsonl").write_text("\n".join(stat_lines) + "\n", encoding="utf-8")
        _write_provenance(out_dir, task, report, source_kind, repo_id, units, resolved_format, episodes_meta, warnings)

    return ExportSummary(
        out_dir=str(out_dir),
        task=task.name,
        robot_type=ROBOT_TYPE,
        codebase_version=LEROBOT_CODEBASE_VERSION,
        data_format=resolved_format,
        units=units,
        fps=task.control_hz,
        total_episodes=total_episodes,
        total_frames=total_frames,
        repo_id=repo_id,
        episodes=episodes_meta,
        warnings=warnings,
    )


def export_report(
    report_path: Path | str,
    out_dir: Path | str,
    *,
    seeds: Sequence[int] | None = None,
    units: str = "normalized",
    data_format: str = "auto",
    repo_id: str = DEFAULT_REPO_ID,
    only_passed: bool = False,
    overwrite: bool = False,
) -> ExportSummary:
    """Export an existing `so101_reach` eval `report.json` (or directory containing it) to LeRobot format."""
    src = Path(report_path)
    if src.is_dir():
        src = src / "report.json"
    if not src.is_file():
        raise ExportError(f"report.json not found: {src}")
    if is_run_result_file(src):
        raise ExportError(
            f"{src} is a run result JSON, not an eval report; pass a saved controller "
            "(results/controllers/<stem>.py) or an attempt eval report (runs/<run>/attempt_*/eval/report.json)"
        )
    try:
        report = EpisodeReport.from_json(src.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ExportError(f"could not read episode report {src}: {type(exc).__name__}: {exc}") from exc

    if report.task not in SUPPORTED_TASKS:
        raise ExportError(
            f"export-lerobot only supports {', '.join(SUPPORTED_TASKS)}; report is for task {report.task!r}"
        )

    task = _so101_task()
    _resolve_data_format(data_format)
    if units not in UNITS:
        raise ExportError(f"unsupported units {units!r}; choose from {', '.join(UNITS)}")
    _check_out_dir(Path(out_dir), overwrite=overwrite)
    selected = list(report.seeds)
    if seeds is not None:
        wanted = _validate_seeds(seeds)
        by_seed = {s.seed: s for s in selected}
        missing = [s for s in wanted if s not in by_seed]
        if missing:
            raise ExportError(f"requested seed(s) {missing} not present in {src} (available: {sorted(by_seed)})")
        selected = [by_seed[s] for s in wanted]

    if only_passed:
        selected = [s for s in selected if s.passed]
        if not selected:
            raise ExportError("no passing episodes available to export (--only-passed)")

    episodes: list[_ExtractedEpisode] = []
    for sr in selected:
        ep = _extract_episode_from_seed(report, src.parent, sr, task)
        if ep.actions_norm:
            episodes.append(ep)

    if not episodes:
        raise ExportError("no episodes with recorded actions to export")

    return _write_dataset(
        Path(out_dir),
        task,
        report,
        episodes,
        source_kind="report",
        units=units,
        data_format=data_format,
        repo_id=repo_id,
        overwrite=overwrite,
    )


def export_controller(
    controller_path: Path | str,
    out_dir: Path | str,
    *,
    seeds: Sequence[int] = (0, 1, 2),
    units: str = "normalized",
    data_format: str = "auto",
    repo_id: str = DEFAULT_REPO_ID,
    only_passed: bool = False,
    overwrite: bool = False,
) -> ExportSummary:
    """Evaluate a controller on `so101_reach` through the sandbox + safety envelope and export to LeRobot format."""
    ctrl = Path(controller_path)
    if not ctrl.is_file():
        raise ExportError(f"controller file not found: {ctrl}")
    seed_list = _validate_seeds(seeds)

    # Validate format/units/out_dir early before spending time running episodes.
    _resolve_data_format(data_format)
    if units not in UNITS:
        raise ExportError(f"unsupported units {units!r}; choose from {', '.join(UNITS)}")
    _check_out_dir(Path(out_dir), overwrite=overwrite)

    task = _so101_task()
    with tempfile.TemporaryDirectory(prefix="robocoder_export_lerobot_") as tmp:
        eval_dir = Path(tmp) / "eval"
        report = evaluate(task, ctrl, seed_list, eval_dir, render=False)
        selected = [s for s in report.seeds if s.passed] if only_passed else list(report.seeds)
        if only_passed and not selected:
            raise ExportError("no passing episodes available to export (--only-passed)")
        episodes = []
        for sr in selected:
            ep = _extract_episode_from_seed(report, eval_dir, sr, task)
            if ep.actions_norm:
                episodes.append(ep)
        if not episodes:
            raise ExportError("no episodes with recorded actions to export")
        return _write_dataset(
            Path(out_dir),
            task,
            report,
            episodes,
            source_kind="controller",
            units=units,
            data_format=data_format,
            repo_id=repo_id,
            overwrite=overwrite,
        )


def load_episode_rows(dataset_dir: Path | str, episode_index: int) -> list[dict[str, Any]]:
    """Load one exported episode's rows (works for both `.jsonl` and `.parquet`)."""
    root = Path(dataset_dir)
    info = json.loads((root / "meta" / "info.json").read_text(encoding="utf-8"))
    chunks_size = int(info["chunks_size"])
    data_path_tpl = str(info["data_path"])
    rel = data_path_tpl.format(episode_chunk=episode_index // chunks_size, episode_index=episode_index)
    file_path = _within(root, rel)
    if file_path is None or not file_path.is_file():
        raise ExportError(f"episode {episode_index} data file missing: {rel}")

    if file_path.suffix == ".jsonl":
        return [json.loads(line) for line in file_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if file_path.suffix == ".parquet":
        pq = _optional_module("pyarrow.parquet")
        if pq is None:
            raise ExportError("reading .parquet episode files requires pyarrow")
        table = pq.read_table(file_path)
        return table.to_pylist()
    raise ExportError(f"unsupported episode data extension: {file_path.suffix}")


def validate_dataset(dataset_dir: Path | str) -> list[str]:
    """Validate an exported dataset directory against the documented LeRobot v2.1 + SO-101 schema.

    Returns a list of error strings (empty when valid).
    """
    root = Path(dataset_dir)
    errors: list[str] = []

    meta_dir = root / "meta"
    info_path = meta_dir / "info.json"
    tasks_path = meta_dir / "tasks.jsonl"
    episodes_path = meta_dir / "episodes.jsonl"
    stats_path = meta_dir / "episodes_stats.jsonl"

    for req in (info_path, tasks_path, episodes_path, stats_path):
        if not req.is_file():
            errors.append(f"missing required metadata file: {req.relative_to(root)}")
    if errors:
        return errors

    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"meta/info.json is not valid JSON: {exc}"]

    if info.get("codebase_version") != LEROBOT_CODEBASE_VERSION:
        errors.append(f"codebase_version must be {LEROBOT_CODEBASE_VERSION!r}, got {info.get('codebase_version')!r}")
    if info.get("robot_type") != ROBOT_TYPE:
        errors.append(f"robot_type must be {ROBOT_TYPE!r}, got {info.get('robot_type')!r}")
    fps = info.get("fps")
    if fps != _so101_task().control_hz:
        errors.append(f"fps must be {_so101_task().control_hz}, got {fps!r}")
    if not isinstance(info.get("chunks_size"), int) or info["chunks_size"] < 1:
        errors.append(f"invalid chunks_size: {info.get('chunks_size')!r}")

    expected_features = _lerobot_features_spec()
    features = info.get("features")
    if not isinstance(features, dict):
        errors.append("meta/info.json missing features dict")
    else:
        for feat_name, want in expected_features.items():
            got = features.get(feat_name)
            if not isinstance(got, dict):
                errors.append(f"missing feature {feat_name!r} in meta/info.json")
                continue
            if got.get("dtype") != want["dtype"]:
                errors.append(f"feature {feat_name!r} dtype {got.get('dtype')!r} != {want['dtype']!r}")
            if got.get("shape") != want["shape"]:
                errors.append(f"feature {feat_name!r} shape {got.get('shape')!r} != {want['shape']!r}")
            if got.get("names") != want["names"]:
                errors.append(f"feature {feat_name!r} names {got.get('names')!r} != {want['names']!r}")

    tasks = [json.loads(line) for line in tasks_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(tasks) != info.get("total_tasks"):
        errors.append(f"meta/tasks.jsonl has {len(tasks)} entries, info.json says {info.get('total_tasks')}")

    episodes = [json.loads(line) for line in episodes_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(episodes) != info.get("total_episodes"):
        errors.append(f"meta/episodes.jsonl has {len(episodes)} entries, info.json says {info.get('total_episodes')}")

    stats_list = [json.loads(line) for line in stats_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(stats_list) != len(episodes):
        errors.append(f"meta/episodes_stats.jsonl has {len(stats_list)} entries for {len(episodes)} episodes")

    # Optional provenance unit check against SO-101 MJCF limits.
    units: str | None = None
    prov_path = meta_dir / "robocoder_export.json"
    if prov_path.is_file():
        try:
            prov = json.loads(prov_path.read_text(encoding="utf-8"))
            if prov.get("units") in UNITS:
                units = prov["units"]
        except Exception as exc:
            errors.append(f"meta/robocoder_export.json invalid JSON: {exc}")
    lo, hi = _so101_model_ranges()
    unit_lo, unit_hi = _unit_bounds(lo, hi, units) if units else (None, None)

    total_frames = 0
    global_idx = 0
    for ep_idx, ep_meta in enumerate(episodes):
        if ep_meta.get("episode_index") != ep_idx:
            errors.append(f"episodes.jsonl row {ep_idx} has episode_index={ep_meta.get('episode_index')!r}")
        expected_len = ep_meta.get("length")
        try:
            rows = load_episode_rows(root, ep_idx)
        except Exception as exc:
            errors.append(f"episode {ep_idx} unreadable: {exc}")
            continue
        if len(rows) != expected_len:
            errors.append(f"episode {ep_idx} has {len(rows)} rows, episodes.jsonl says {expected_len}")
        total_frames += len(rows)
        for frame_idx, row in enumerate(rows):
            missing_cols = [c for c in REQUIRED_COLUMNS if c not in row]
            if missing_cols:
                errors.append(f"episode {ep_idx} frame {frame_idx} missing columns {missing_cols}")
                break
            if row["episode_index"] != ep_idx or row["frame_index"] != frame_idx or row["index"] != global_idx:
                errors.append(f"episode {ep_idx} frame {frame_idx} index mismatch")
                break
            if isinstance(fps, int) and fps > 0 and abs(float(row["timestamp"]) - frame_idx / float(fps)) > 1e-4:
                errors.append(f"episode {ep_idx} frame {frame_idx} timestamp {row['timestamp']} != {frame_idx / fps}")
                break
            for vec_key in ("observation.state", "action"):
                vec = row[vec_key]
                if not isinstance(vec, list) or len(vec) != len(JOINT_NAMES) or not all(
                    isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in vec
                ):
                    errors.append(f"episode {ep_idx} frame {frame_idx} invalid {vec_key}")
                    break
                if vec_key == "action" and unit_lo is not None and unit_hi is not None:
                    span = unit_hi - unit_lo
                    tol = np.maximum(1e-3, 1e-4 * span)
                    if any(v < lo_i - t_i or v > hi_i + t_i for v, lo_i, hi_i, t_i in zip(vec, unit_lo, unit_hi, tol)):
                        errors.append(f"episode {ep_idx} frame {frame_idx} action outside SO-101 {units} limits")
                        break
            global_idx += 1

        if ep_idx < len(stats_list):
            st_entry = stats_list[ep_idx]
            if st_entry.get("episode_index") != ep_idx:
                errors.append(f"episodes_stats.jsonl row {ep_idx} has wrong episode_index")
            st = st_entry.get("stats", {})
            for col in REQUIRED_COLUMNS:
                if col not in st:
                    errors.append(f"episodes_stats.jsonl episode {ep_idx} missing stats for {col!r}")
                elif st[col].get("count") != [len(rows)]:
                    errors.append(f"episodes_stats.jsonl episode {ep_idx} {col!r} count != [{len(rows)}]")

    if total_frames != info.get("total_frames"):
        errors.append(f"total_frames {total_frames} != meta/info.json total_frames {info.get('total_frames')}")

    return errors
