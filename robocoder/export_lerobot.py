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
import inspect
import json
import math
import re
import shutil
import string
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


_REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
_SAFE_INT_FMT_RE = re.compile(r"^(?:0?[1-9]\d?)?d$")
_LEROBOT_MODULE_CANDIDATES: tuple[str, ...] = (
    "lerobot.datasets.lerobot_dataset",
    "lerobot.common.datasets.lerobot_dataset",
)


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_finite_number(val: Any) -> bool:
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return False
    try:
        return math.isfinite(float(val))
    except OverflowError:
        return False


def _optional_module(name: str) -> Any | None:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def _resolve_lerobot_dataset_cls() -> Any | None:
    for mod_name in _LEROBOT_MODULE_CANDIDATES:
        mod = _optional_module(mod_name)
        cls = getattr(mod, "LeRobotDataset", None) if mod is not None else None
        if cls is not None:
            return cls
    return None


def _validate_repo_id(repo_id: str) -> str:
    if not isinstance(repo_id, str) or not repo_id or any(ch.isspace() for ch in repo_id):
        raise ExportError(f"invalid repo_id {repo_id!r}: expected '<owner>/<name>' without spaces")
    parts = repo_id.split("/")
    if len(parts) != 2 or any(not _REPO_SEGMENT_RE.fullmatch(p) or ".." in p for p in parts):
        raise ExportError(
            f"invalid repo_id {repo_id!r}: expected '<owner>/<name>' with alphanumeric, '.', '_', or '-' characters"
        )
    return repo_id


def _validate_out_dir_arg(out_dir: Path | str) -> Path:
    if isinstance(out_dir, str) and not out_dir.strip():
        raise ExportError("output path (--out) must not be empty")
    return Path(out_dir)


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
        if _resolve_lerobot_dataset_cls() is None:
            raise ExportError(
                "format 'lerobot' requires optional dependency 'lerobot' "
                "(install with `pip install lerobot` or use `--format auto` / `--format jsonl`)"
            )
    return requested


def _is_valid_dataset_marker(out_dir: Path) -> bool:
    meta_dir = out_dir / "meta"
    if meta_dir.is_symlink() or not meta_dir.is_dir():
        return False
    info_path = meta_dir / "info.json"
    if not info_path.is_symlink() and info_path.is_file():
        try:
            data = json.loads(info_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("codebase_version"), str) and (
                "robot_type" in data or "features" in data
            ):
                return True
        except Exception:
            pass
    prov_path = meta_dir / "robocoder_export.json"
    if not prov_path.is_symlink() and prov_path.is_file():
        try:
            data = json.loads(prov_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("schema_version") == 1 and "robot_type" in data:
                return True
        except Exception:
            pass
    return False


def _check_lerobot_removable(out_dir: Path) -> None:
    resolved = out_dir.resolve()
    cwd = Path.cwd().resolve()
    if resolved == resolved.parent:
        raise ExportError(f"refusing to overwrite filesystem root for --format lerobot: {out_dir}")
    if resolved == cwd or resolved in cwd.parents:
        raise ExportError(
            f"refusing to overwrite current working directory (or ancestor) for --format lerobot: {out_dir}"
        )


def _check_out_dir(out_dir: Path, overwrite: bool, *, resolved_format: str | None = None) -> None:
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
            if not _is_valid_dataset_marker(out_dir):
                raise ExportError(
                    f"refusing to overwrite non-dataset directory {out_dir} (no valid meta/info.json found)"
                )
        if resolved_format == "lerobot":
            _check_lerobot_removable(out_dir)


def _prepare_out_dir(out_dir: Path, overwrite: bool, *, resolved_format: str) -> None:
    _check_out_dir(out_dir, overwrite=overwrite, resolved_format=resolved_format)
    managed_subs = ("meta", "data", "videos", "images") if resolved_format == "lerobot" else ("meta", "data")
    if out_dir.exists():
        if list(out_dir.iterdir()):
            # Validate all managed entries before deleting anything so a failure never leaves partial deletion.
            for sub in managed_subs:
                target = out_dir / sub
                if target.is_symlink():
                    raise ExportError(f"refusing to remove symlink inside output directory: {target}")
            if resolved_format == "lerobot":
                leftovers = [p.name for p in out_dir.iterdir() if p.name not in managed_subs]
                if leftovers:
                    raise ExportError(
                        f"refusing to overwrite {out_dir} for --format lerobot: unexpected non-dataset entries {leftovers}"
                    )
            for sub in managed_subs:
                target = out_dir / sub
                if target.is_dir():
                    shutil.rmtree(target)
                elif target.exists():
                    target.unlink()
        if resolved_format == "lerobot":
            # Upstream LeRobotDataset.create() calls root.mkdir(parents=True, exist_ok=False).
            out_dir.rmdir()
    elif resolved_format != "lerobot":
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
        if (
            check.status == "no_replay_data"
            and seed_result.steps == 0
            and not seed_result.passed
            and check.differences == ["episode ended before step 0 (no observations recorded)"]
        ):
            replay_path = _within(report_dir, str(seed_result.replay_file))
            if replay_path is not None:
                rec0 = load_json(replay_path)
                if isinstance(rec0, dict) and rec0.get("obs") == [] and rec0.get("actions") == []:
                    safety0 = seed_result.safety if isinstance(seed_result.safety, dict) else {}
                    return _ExtractedEpisode(
                        seed=seed_result.seed,
                        passed=False,
                        failure_reason=seed_result.failure_reason,
                        clamped_steps=safety0.get("clamped_steps"),
                        trip_reason=safety0.get("trip_reason"),
                        target_xyz=[0.0, 0.0, 0.0],
                        states_norm=[],
                        actions_norm=[],
                    )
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
        norm_span = so101.NORM_HI - so101.NORM_LO
        norm_tol = np.maximum(1e-3, 1e-4 * norm_span)
        if any(
            v < float(lo_i - t_i) or v > float(hi_i + t_i)
            for v, lo_i, hi_i, t_i in zip(act_vec, so101.NORM_LO, so101.NORM_HI, norm_tol)
        ):
            raise ExportError(
                f"seed {seed_result.seed} step {k}: action outside SO-101 normalized bounds"
            )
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
        is_int_col = key != "timestamp"
        stats[key] = {
            "min": [int(arr.min())] if is_int_col else [float(arr.min())],
            "max": [int(arr.max())] if is_int_col else [float(arr.max())],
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
    *,
    codebase_version: str = LEROBOT_CODEBASE_VERSION,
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
        "codebase_version": codebase_version,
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


def _add_frame_accepts_task_kwarg(add_frame: Any) -> bool:
    try:
        sig = inspect.signature(add_frame)
    except (TypeError, ValueError):
        return False
    return "task" in sig.parameters


def _detect_codebase_version(out_dir: Path) -> str:
    info_path = out_dir / "meta" / "info.json"
    if not info_path.is_symlink() and info_path.is_file():
        try:
            data = json.loads(info_path.read_text(encoding="utf-8"))
            ver = data.get("codebase_version") if isinstance(data, dict) else None
            if isinstance(ver, str) and ver.strip():
                return ver
        except Exception:
            pass
    return LEROBOT_CODEBASE_VERSION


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
    extra_warnings: Sequence[str] = (),
) -> ExportSummary:
    resolved_format = _resolve_data_format(data_format)
    _validate_repo_id(repo_id)
    if units not in UNITS:
        raise ExportError(f"unsupported units {units!r}; choose from {', '.join(UNITS)}")

    lo, hi = _so101_model_ranges(task)
    all_rows = _build_episode_rows(episodes, lo, hi, units, task.control_hz)
    total_episodes = len(all_rows)
    total_frames = sum(len(r) for r in all_rows)
    if total_episodes == 0 or total_frames == 0:
        raise ExportError("no frames to export")

    warnings: list[str] = list(extra_warnings)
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

    _prepare_out_dir(out_dir, overwrite=overwrite, resolved_format=resolved_format)
    codebase_version = LEROBOT_CODEBASE_VERSION

    if resolved_format == "lerobot":
        ds_cls = _resolve_lerobot_dataset_cls()
        if ds_cls is None:
            raise ExportError(
                "format 'lerobot' requires optional dependency 'lerobot' "
                "(install with `pip install lerobot` or use `--format auto` / `--format jsonl`)"
            )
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
        use_task_kwarg = _add_frame_accepts_task_kwarg(ds.add_frame)
        for ep_rows in all_rows:
            for row in ep_rows:
                frame: dict[str, Any] = {
                    "observation.state": np.asarray(row["observation.state"], dtype=np.float32),
                    "action": np.asarray(row["action"], dtype=np.float32),
                }
                if use_task_kwarg:
                    ds.add_frame(frame, task=task.goal)
                else:
                    frame["task"] = task.goal
                    ds.add_frame(frame)
            ds.save_episode()
        finalize_fn = getattr(ds, "finalize", None)
        if callable(finalize_fn):
            finalize_fn()
        codebase_version = _detect_codebase_version(out_dir)
        _write_provenance(
            out_dir,
            task,
            report,
            source_kind,
            repo_id,
            units,
            resolved_format,
            episodes_meta,
            warnings,
            codebase_version=codebase_version,
        )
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
        _write_provenance(
            out_dir,
            task,
            report,
            source_kind,
            repo_id,
            units,
            resolved_format,
            episodes_meta,
            warnings,
            codebase_version=codebase_version,
        )

    return ExportSummary(
        out_dir=str(out_dir),
        task=task.name,
        robot_type=ROBOT_TYPE,
        codebase_version=codebase_version,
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

    out_path = _validate_out_dir_arg(out_dir)
    task = _so101_task()
    resolved_fmt = _resolve_data_format(data_format)
    _validate_repo_id(repo_id)
    if units not in UNITS:
        raise ExportError(f"unsupported units {units!r}; choose from {', '.join(UNITS)}")
    _check_out_dir(out_path, overwrite=overwrite, resolved_format=resolved_fmt)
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
    extra_warnings: list[str] = []
    for sr in selected:
        ep = _extract_episode_from_seed(report, src.parent, sr, task)
        if ep.actions_norm:
            episodes.append(ep)
        else:
            extra_warnings.append(f"skipped seed {ep.seed} because it had 0 recorded actions")

    if not episodes:
        raise ExportError("no episodes with recorded actions to export")

    return _write_dataset(
        out_path,
        task,
        report,
        episodes,
        source_kind="report",
        units=units,
        data_format=data_format,
        repo_id=repo_id,
        overwrite=overwrite,
        extra_warnings=extra_warnings,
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
    out_path = _validate_out_dir_arg(out_dir)

    # Validate format/units/repo_id/out_dir early before spending time running episodes.
    resolved_fmt = _resolve_data_format(data_format)
    _validate_repo_id(repo_id)
    if units not in UNITS:
        raise ExportError(f"unsupported units {units!r}; choose from {', '.join(UNITS)}")
    _check_out_dir(out_path, overwrite=overwrite, resolved_format=resolved_fmt)

    task = _so101_task()
    with tempfile.TemporaryDirectory(prefix="robocoder_export_lerobot_") as tmp:
        eval_dir = Path(tmp) / "eval"
        report = evaluate(task, ctrl, seed_list, eval_dir, render=False)
        selected = [s for s in report.seeds if s.passed] if only_passed else list(report.seeds)
        if only_passed and not selected:
            raise ExportError("no passing episodes available to export (--only-passed)")
        episodes: list[_ExtractedEpisode] = []
        extra_warnings: list[str] = []
        for sr in selected:
            ep = _extract_episode_from_seed(report, eval_dir, sr, task)
            if ep.actions_norm:
                episodes.append(ep)
            else:
                extra_warnings.append(f"skipped seed {ep.seed} because it had 0 recorded actions")
        if not episodes:
            raise ExportError("no episodes with recorded actions to export")
        return _write_dataset(
            out_path,
            task,
            report,
            episodes,
            source_kind="controller",
            units=units,
            data_format=data_format,
            repo_id=repo_id,
            overwrite=overwrite,
            extra_warnings=extra_warnings,
        )


def _format_data_path_safe(template: Any, *, episode_chunk: int, episode_index: int) -> str:
    if not isinstance(template, str) or not template or len(template) > 256:
        raise ExportError(f"invalid data_path template in meta/info.json: {template!r}")
    values = {"episode_chunk": episode_chunk, "episode_index": episode_index}
    out_parts: list[str] = []
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError as exc:
        raise ExportError(f"malformed data_path template in meta/info.json: {exc}") from exc
    for literal, field_name, format_spec, conversion in parsed:
        out_parts.append(literal)
        if field_name is None:
            continue
        if conversion is not None:
            raise ExportError(f"data_path template conversion !{conversion} is not allowed")
        if field_name not in values:
            raise ExportError(f"unsupported placeholder {{{field_name}}} in meta/info.json data_path")
        spec = format_spec or ""
        if spec:
            if not _SAFE_INT_FMT_RE.fullmatch(spec):
                raise ExportError(f"unsupported format spec {spec!r} in meta/info.json data_path")
            width_digits = spec[:-1].lstrip("0")
            if width_digits and int(width_digits) > 16:
                raise ExportError(f"format width too large in meta/info.json data_path: {spec!r}")
            out_parts.append(format(values[field_name], spec))
        else:
            out_parts.append(str(values[field_name]))
    formatted = "".join(out_parts)
    rel_path = Path(formatted)
    if (
        not formatted
        or "\x00" in formatted
        or "\\" in formatted
        or formatted.startswith("/")
        or rel_path.is_absolute()
        or ".." in rel_path.parts
    ):
        raise ExportError(f"unsafe data_path in meta/info.json: {formatted!r}")
    return formatted


def load_episode_rows(dataset_dir: Path | str, episode_index: int) -> list[dict[str, Any]]:
    """Load one exported episode's rows (works for both `.jsonl` and `.parquet`)."""
    if not _is_strict_int(episode_index) or episode_index < 0:
        raise ExportError(f"invalid episode_index: {episode_index!r}")
    root = Path(dataset_dir)
    if root.is_symlink():
        raise ExportError(f"dataset root must not be a symlink: {root}")
    info_path = root / "meta" / "info.json"
    if (root / "meta").is_symlink() or info_path.is_symlink():
        raise ExportError("meta/info.json must not be a symlink")
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ExportError(f"meta/info.json unreadable: {exc}") from exc
    if not isinstance(info, dict):
        raise ExportError("meta/info.json must be a JSON object")
    chunks_size = info.get("chunks_size")
    if not _is_strict_int(chunks_size) or chunks_size < 1:
        raise ExportError(f"invalid chunks_size in meta/info.json: {chunks_size!r}")
    rel = _format_data_path_safe(
        info.get("data_path"),
        episode_chunk=episode_index // chunks_size,
        episode_index=episode_index,
    )
    cur = root
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            raise ExportError(f"episode {episode_index} data path must not traverse a symlink: {cur}")
    file_path = _within(root, rel)
    if file_path is None or not file_path.is_file():
        raise ExportError(f"episode {episode_index} data file missing: {rel}")

    if file_path.suffix == ".jsonl":
        try:
            text = file_path.read_text(encoding="utf-8")
            return [json.loads(line) for line in text.splitlines() if line.strip()]
        except Exception as exc:
            raise ExportError(f"episode {episode_index} JSONL unreadable: {exc}") from exc
    if file_path.suffix == ".parquet":
        pq = _optional_module("pyarrow.parquet")
        if pq is None:
            raise ExportError("reading .parquet episode files requires pyarrow")
        try:
            table = pq.read_table(file_path)
            return table.to_pylist()
        except Exception as exc:
            raise ExportError(f"episode {episode_index} Parquet unreadable: {exc}") from exc
    raise ExportError(f"unsupported episode data extension: {file_path.suffix}")


def _read_jsonl_dicts(path: Path, label: str, errors: list[str]) -> list[dict[str, Any]] | None:
    try:
        text = path.read_text(encoding="utf-8")
    except Exception as exc:
        errors.append(f"{label} unreadable: {exc}")
        return None
    out: list[dict[str, Any]] = []
    bad = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except Exception as exc:
            errors.append(f"{label} line {lineno} is not valid JSON: {exc}")
            bad = True
            continue
        if not isinstance(obj, dict):
            errors.append(f"{label} line {lineno} must be a JSON object, got {type(obj).__name__}")
            bad = True
            continue
        out.append(obj)
    return None if bad else out


def validate_dataset(dataset_dir: Path | str) -> list[str]:
    """Validate an exported dataset directory against the documented LeRobot v2.1 + SO-101 schema.

    Returns a list of error strings (empty when valid).
    """
    root = Path(dataset_dir)
    errors: list[str] = []

    if root.is_symlink():
        return [f"dataset root must not be a symlink: {root}"]

    meta_dir = root / "meta"
    if meta_dir.is_symlink():
        return ["meta directory must not be a symlink"]

    info_path = meta_dir / "info.json"
    tasks_path = meta_dir / "tasks.jsonl"
    episodes_path = meta_dir / "episodes.jsonl"
    stats_path = meta_dir / "episodes_stats.jsonl"

    for req in (info_path, tasks_path, episodes_path, stats_path):
        rel = req.relative_to(root)
        if req.is_symlink():
            errors.append(f"metadata file must not be a symlink: {rel}")
        elif not req.is_file():
            errors.append(f"missing required metadata file: {rel}")
        elif _within(root, str(rel)) is None:
            errors.append(f"metadata file resolves outside dataset root: {rel}")
    if errors:
        return errors

    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"meta/info.json is not valid JSON: {exc}"]
    if not isinstance(info, dict):
        return [f"meta/info.json must be a JSON object, got {type(info).__name__}"]

    if info.get("codebase_version") != LEROBOT_CODEBASE_VERSION:
        errors.append(f"codebase_version must be {LEROBOT_CODEBASE_VERSION!r}, got {info.get('codebase_version')!r}")
    if info.get("robot_type") != ROBOT_TYPE:
        errors.append(f"robot_type must be {ROBOT_TYPE!r}, got {info.get('robot_type')!r}")
    fps = info.get("fps")
    want_fps = _so101_task().control_hz
    if not _is_strict_int(fps) or fps != want_fps:
        errors.append(f"fps must be {want_fps}, got {fps!r}")
    chunks_size = info.get("chunks_size")
    if not _is_strict_int(chunks_size) or chunks_size < 1:
        errors.append(f"invalid chunks_size: {chunks_size!r}")

    info_total_episodes = info.get("total_episodes")
    if not _is_strict_int(info_total_episodes) or info_total_episodes < 1:
        errors.append(f"total_episodes must be >= 1 (non-empty dataset), got {info_total_episodes!r}")
    info_total_frames = info.get("total_frames")
    if not _is_strict_int(info_total_frames) or info_total_frames < 1:
        errors.append(f"total_frames must be >= 1 (non-empty dataset), got {info_total_frames!r}")
    info_total_tasks = info.get("total_tasks")
    if not _is_strict_int(info_total_tasks) or info_total_tasks < 1:
        errors.append(f"total_tasks must be >= 1, got {info_total_tasks!r}")
    info_total_videos = info.get("total_videos")
    if not _is_strict_int(info_total_videos) or info_total_videos != 0:
        errors.append(f"total_videos must be 0, got {info_total_videos!r}")
    info_total_chunks = info.get("total_chunks")
    if not _is_strict_int(info_total_chunks) or info_total_chunks < 1:
        errors.append(f"total_chunks must be >= 1, got {info_total_chunks!r}")
    elif (
        _is_strict_int(info_total_episodes)
        and info_total_episodes >= 1
        and _is_strict_int(chunks_size)
        and chunks_size >= 1
    ):
        want_chunks = max(1, (info_total_episodes + chunks_size - 1) // chunks_size)
        if info_total_chunks != want_chunks:
            errors.append(f"total_chunks must be {want_chunks}, got {info_total_chunks!r}")
    splits = info.get("splits")
    if not isinstance(splits, dict) or not splits:
        errors.append(f"splits must be a non-empty dict, got {splits!r}")
    elif _is_strict_int(info_total_episodes) and info_total_episodes >= 1:
        want_train = f"0:{info_total_episodes}"
        if splits.get("train") != want_train:
            errors.append(f"splits['train'] must be {want_train!r}, got {splits.get('train')!r}")
        for sp_name, sp_val in splits.items():
            if not isinstance(sp_name, str) or not isinstance(sp_val, str):
                errors.append(f"splits entry {sp_name!r} must map string to 'start:end', got {sp_val!r}")
                continue
            parts = sp_val.split(":")
            if len(parts) != 2 or not all(p.isdigit() for p in parts):
                errors.append(f"splits[{sp_name!r}] has invalid range {sp_val!r}")
                continue
            s_lo, s_hi = int(parts[0]), int(parts[1])
            if s_lo < 0 or s_hi < s_lo or s_hi > info_total_episodes:
                errors.append(f"splits[{sp_name!r}] range {sp_val!r} out of bounds for {info_total_episodes} episodes")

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
            got_shape = got.get("shape")
            if (
                not isinstance(got_shape, list)
                or len(got_shape) != len(want["shape"])
                or not all(_is_strict_int(d) and d == w for d, w in zip(got_shape, want["shape"]))
            ):
                errors.append(f"feature {feat_name!r} shape {got_shape!r} != {want['shape']!r}")
            if got.get("names") != want["names"]:
                errors.append(f"feature {feat_name!r} names {got.get('names')!r} != {want['names']!r}")

    tasks = _read_jsonl_dicts(tasks_path, "meta/tasks.jsonl", errors)
    valid_task_indices: set[int] = set()
    valid_task_descs: set[str] = set()
    if tasks is not None:
        if len(tasks) != info_total_tasks:
            errors.append(f"meta/tasks.jsonl has {len(tasks)} entries, info.json says {info_total_tasks}")
        for idx, t_entry in enumerate(tasks):
            t_idx = t_entry.get("task_index")
            t_desc = t_entry.get("task")
            if not _is_strict_int(t_idx) or t_idx < 0:
                errors.append(f"meta/tasks.jsonl row {idx} has invalid task_index {t_idx!r}")
            elif t_idx in valid_task_indices:
                errors.append(f"meta/tasks.jsonl row {idx} has duplicate task_index {t_idx}")
            else:
                valid_task_indices.add(t_idx)
            if not isinstance(t_desc, str) or not t_desc:
                errors.append(f"meta/tasks.jsonl row {idx} has invalid task description")
            else:
                valid_task_descs.add(t_desc)

    episodes = _read_jsonl_dicts(episodes_path, "meta/episodes.jsonl", errors)
    if episodes is not None and len(episodes) != info_total_episodes:
        errors.append(f"meta/episodes.jsonl has {len(episodes)} entries, info.json says {info_total_episodes}")

    stats_list = _read_jsonl_dicts(stats_path, "meta/episodes_stats.jsonl", errors)
    if stats_list is not None and episodes is not None and len(stats_list) != len(episodes):
        errors.append(f"meta/episodes_stats.jsonl has {len(stats_list)} entries for {len(episodes)} episodes")

    # Optional provenance unit check against SO-101 MJCF limits.
    units: str | None = None
    prov_path = meta_dir / "robocoder_export.json"
    if prov_path.is_symlink():
        errors.append("metadata file must not be a symlink: meta/robocoder_export.json")
    elif prov_path.is_file():
        try:
            prov = json.loads(prov_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"meta/robocoder_export.json invalid JSON: {exc}")
            prov = None
        if prov is not None:
            if not isinstance(prov, dict):
                errors.append("meta/robocoder_export.json must be a JSON object")
            else:
                prov_units = prov.get("units")
                if prov_units in UNITS:
                    units = prov_units
                else:
                    errors.append(f"meta/robocoder_export.json has invalid units: {prov_units!r}")
    lo, hi = _so101_model_ranges()
    unit_lo, unit_hi = _unit_bounds(lo, hi, units) if units else (None, None)

    if episodes is None:
        return errors

    total_frames = 0
    global_idx = 0
    for ep_idx, ep_meta in enumerate(episodes):
        ep_meta_idx = ep_meta.get("episode_index")
        if not _is_strict_int(ep_meta_idx) or ep_meta_idx != ep_idx:
            errors.append(f"episodes.jsonl row {ep_idx} has episode_index={ep_meta_idx!r}")
        expected_len = ep_meta.get("length")
        if not _is_strict_int(expected_len) or expected_len < 1:
            errors.append(f"episodes.jsonl row {ep_idx} has invalid length={expected_len!r}")
        ep_tasks = ep_meta.get("tasks")
        if (
            not isinstance(ep_tasks, list)
            or not ep_tasks
            or not all(isinstance(t, str) and bool(t) for t in ep_tasks)
            or (valid_task_descs and not all(t in valid_task_descs for t in ep_tasks))
        ):
            errors.append(f"episodes.jsonl row {ep_idx} has invalid or unknown tasks={ep_tasks!r}")
        try:
            rows = load_episode_rows(root, ep_idx)
        except Exception as exc:
            errors.append(f"episode {ep_idx} unreadable: {exc}")
            if _is_strict_int(expected_len) and expected_len > 0:
                global_idx += expected_len
            continue
        if len(rows) != expected_len:
            errors.append(f"episode {ep_idx} has {len(rows)} rows, episodes.jsonl says {expected_len}")
        total_frames += len(rows)

        ep_start_global_idx = global_idx
        seen_kinds: set[str] = set()

        def _record(kind: str, msg: str) -> None:
            if kind not in seen_kinds:
                seen_kinds.add(kind)
                errors.append(msg)

        for frame_idx, row in enumerate(rows):
            expected_gidx = ep_start_global_idx + frame_idx
            if not isinstance(row, dict):
                _record("non_dict", f"episode {ep_idx} frame {frame_idx} row must be a JSON object")
                continue
            missing_cols = [c for c in REQUIRED_COLUMNS if c not in row]
            if missing_cols:
                _record("missing_cols", f"episode {ep_idx} frame {frame_idx} missing columns {missing_cols}")
                continue
            if (
                not _is_strict_int(row["episode_index"])
                or not _is_strict_int(row["frame_index"])
                or not _is_strict_int(row["index"])
                or row["episode_index"] != ep_idx
                or row["frame_index"] != frame_idx
                or row["index"] != expected_gidx
            ):
                _record("index", f"episode {ep_idx} frame {frame_idx} index mismatch")
            t_idx = row["task_index"]
            if not _is_strict_int(t_idx) or (valid_task_indices and t_idx not in valid_task_indices) or t_idx < 0:
                _record("task_index", f"episode {ep_idx} frame {frame_idx} invalid task_index {t_idx!r}")
            ts = row["timestamp"]
            if not _is_finite_number(ts) or (
                _is_strict_int(fps) and _is_finite_number(fps) and fps > 0 and abs(float(ts) - frame_idx / float(fps)) > 1e-4
            ):
                _record("timestamp", f"episode {ep_idx} frame {frame_idx} invalid timestamp {ts!r}")
            for vec_key in ("observation.state", "action"):
                vec = row[vec_key]
                if not isinstance(vec, list) or len(vec) != len(JOINT_NAMES) or not all(
                    _is_finite_number(x) for x in vec
                ):
                    _record(vec_key, f"episode {ep_idx} frame {frame_idx} invalid {vec_key}")
                    continue
                if vec_key == "action" and unit_lo is not None and unit_hi is not None:
                    span = unit_hi - unit_lo
                    tol = np.maximum(1e-3, 1e-4 * span)
                    if any(v < lo_i - t_i or v > hi_i + t_i for v, lo_i, hi_i, t_i in zip(vec, unit_lo, unit_hi, tol)):
                        _record("action_bounds", f"episode {ep_idx} frame {frame_idx} action outside SO-101 {units} limits")

        global_idx = ep_start_global_idx + len(rows)

        expected_stats: dict[str, dict[str, list[Any]]] | None = None
        if rows and not (seen_kinds & {"non_dict", "missing_cols", "timestamp", "observation.state", "action"}):
            if all(
                _is_strict_int(r["frame_index"])
                and _is_strict_int(r["episode_index"])
                and _is_strict_int(r["index"])
                and _is_strict_int(r["task_index"])
                and _is_finite_number(r["frame_index"])
                and _is_finite_number(r["episode_index"])
                and _is_finite_number(r["index"])
                and _is_finite_number(r["task_index"])
                for r in rows
            ):
                expected_stats = _episode_stats(rows)

        if stats_list is not None and ep_idx < len(stats_list):
            st_entry = stats_list[ep_idx]
            st_ep_idx = st_entry.get("episode_index")
            if not _is_strict_int(st_ep_idx) or st_ep_idx != ep_idx:
                errors.append(f"episodes_stats.jsonl row {ep_idx} has wrong episode_index")
            st = st_entry.get("stats")
            if not isinstance(st, dict):
                errors.append(f"episodes_stats.jsonl episode {ep_idx} stats must be an object")
            else:
                for col in REQUIRED_COLUMNS:
                    col_st = st.get(col)
                    if not isinstance(col_st, dict):
                        errors.append(f"episodes_stats.jsonl episode {ep_idx} missing stats for {col!r}")
                        continue
                    cnt = col_st.get("count")
                    if (
                        not isinstance(cnt, list)
                        or len(cnt) != 1
                        or not _is_strict_int(cnt[0])
                        or cnt[0] != len(rows)
                    ):
                        errors.append(f"episodes_stats.jsonl episode {ep_idx} {col!r} count != [{len(rows)}]")
                    want_dim = len(JOINT_NAMES) if col in ("observation.state", "action") else 1
                    parsed_stats: dict[str, list[float]] = {}
                    for stat_key in ("min", "max", "mean", "std"):
                        vals = col_st.get(stat_key)
                        if (
                            not isinstance(vals, list)
                            or len(vals) != want_dim
                            or not all(_is_finite_number(v) for v in vals)
                        ):
                            errors.append(
                                f"episodes_stats.jsonl episode {ep_idx} {col!r} invalid {stat_key!r} stats"
                            )
                        else:
                            parsed_stats[stat_key] = [float(v) for v in vals]
                    if "std" in parsed_stats and any(v < -1e-9 for v in parsed_stats["std"]):
                        errors.append(f"episodes_stats.jsonl episode {ep_idx} {col!r} has negative std")
                    if (
                        "min" in parsed_stats
                        and "max" in parsed_stats
                        and any(lo_v > hi_v + 1e-9 for lo_v, hi_v in zip(parsed_stats["min"], parsed_stats["max"]))
                    ):
                        errors.append(f"episodes_stats.jsonl episode {ep_idx} {col!r} has min > max")
                    if expected_stats is not None:
                        for stat_key, got_vals in parsed_stats.items():
                            want_vals = expected_stats[col][stat_key]
                            if any(
                                not math.isclose(g, float(w), rel_tol=1e-4, abs_tol=1e-4)
                                for g, w in zip(got_vals, want_vals)
                            ):
                                errors.append(
                                    f"episodes_stats.jsonl episode {ep_idx} {col!r} {stat_key!r} mismatch with episode data"
                                )

    if total_frames != info_total_frames:
        errors.append(f"total_frames {total_frames} != meta/info.json total_frames {info_total_frames}")

    return errors
