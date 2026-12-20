"""Tests for SO-101 LeRobot dataset export (robocoder.export_lerobot + CLI)."""

from __future__ import annotations

import json
import math
import subprocess
import sys
import types
from pathlib import Path

import mujoco
import numpy as np
import pytest

from robocoder.cli import main as cli_main
from robocoder.episode import evaluate
from robocoder.export_lerobot import (
    CHUNKS_SIZE,
    JOINT_NAMES,
    LEROBOT_CODEBASE_VERSION,
    MOTOR_FEATURE_NAMES,
    ROBOT_TYPE,
    ExportError,
    export_controller,
    export_report,
    from_units,
    load_episode_rows,
    so101_joint_spec,
    to_units,
    validate_dataset,
)
from robocoder.tasks import get_task
from robocoder.tasks.so101_reach import task as so101

TASK = get_task("so101_reach")
EXPECTED_LEROBOT_JOINTS = (
    "shoulder_pan",
    "shoulder_lift",
    "elbow_flex",
    "wrist_flex",
    "wrist_roll",
    "gripper",
)
EXPECTED_MOTOR_FEATURES = tuple(f"{n}.pos" for n in EXPECTED_LEROBOT_JOINTS)


def test_joint_order_and_names_match_so101_mjcf_and_lerobot() -> None:
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    mjcf_joints = tuple(model.joint(i).name for i in range(model.njnt))
    mjcf_actuators = tuple(model.actuator(i).name for i in range(model.nu))

    assert JOINT_NAMES == EXPECTED_LEROBOT_JOINTS
    assert JOINT_NAMES == tuple(so101.JOINTS)
    assert JOINT_NAMES == mjcf_joints
    assert JOINT_NAMES == mjcf_actuators
    assert MOTOR_FEATURE_NAMES == EXPECTED_MOTOR_FEATURES

    spec = so101_joint_spec()
    assert len(spec) == 6
    lo, hi = so101.joint_ranges(model)
    for idx, entry in enumerate(spec):
        assert entry["name"] == EXPECTED_LEROBOT_JOINTS[idx]
        assert entry["feature"] == EXPECTED_MOTOR_FEATURES[idx]
        assert entry["range_rad"] == pytest.approx([float(lo[idx]), float(hi[idx])])
        expected_mode = "RANGE_M100_100" if idx < 5 else "RANGE_0_100"
        assert entry["norm_mode"] == expected_mode


def test_unit_conversions_against_so101_mjcf_model() -> None:
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    lo, hi = so101.joint_ranges(model)
    mid = (lo + hi) / 2.0

    # Normalized: arm -100..100, gripper 0..100 (identity w.r.t. so101_reach action/obs space).
    norm_lo = np.array([-100.0, -100.0, -100.0, -100.0, -100.0, 0.0])
    norm_mid = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 50.0])
    norm_hi = np.full(6, 100.0)
    assert np.allclose(to_units(norm_lo, lo, hi, "normalized"), norm_lo)
    assert np.allclose(to_units(norm_hi, lo, hi, "normalized"), norm_hi)

    # Radians: exact MJCF joint ranges.
    assert np.allclose(to_units(norm_lo, lo, hi, "radians"), lo)
    assert np.allclose(to_units(norm_mid, lo, hi, "radians"), mid)
    assert np.allclose(to_units(norm_hi, lo, hi, "radians"), hi)

    # Degrees (LeRobot use_degrees=True): 5 arm joints in degrees relative to calibration midpoint; gripper stays 0..100.
    half_span_deg = np.rad2deg((hi[:5] - lo[:5]) / 2.0)
    deg_lo = to_units(norm_lo, lo, hi, "degrees")
    deg_mid = to_units(norm_mid, lo, hi, "degrees")
    deg_hi = to_units(norm_hi, lo, hi, "degrees")
    assert np.allclose(deg_lo[:5], -half_span_deg)
    assert deg_lo[5] == pytest.approx(0.0)
    assert np.allclose(deg_mid[:5], 0.0)
    assert deg_mid[5] == pytest.approx(50.0)
    assert np.allclose(deg_hi[:5], half_span_deg)
    assert deg_hi[5] == pytest.approx(100.0)

    # Round-trip all three unit modes across random poses inside MJCF bounds.
    rng = np.random.default_rng(42)
    for units in ("normalized", "degrees", "radians"):
        for _ in range(15):
            q_rad = rng.uniform(lo, hi)
            q_norm = so101.to_normalized(q_rad, lo, hi)
            converted = to_units(q_norm, lo, hi, units)
            back = from_units(converted, lo, hi, units)
            assert np.allclose(back, q_norm, atol=1e-6), units

    with pytest.raises(ValueError, match="units"):
        to_units(norm_mid, lo, hi, "ticks")


def test_export_controller_reference_schema_and_values(tmp_path: Path) -> None:
    out_dir = tmp_path / "ds_ref"
    summary = export_controller(
        TASK.reference_path,
        out_dir,
        seeds=[0, 1],
        units="normalized",
        data_format="jsonl",
    )

    assert summary.total_episodes == 2
    assert summary.total_frames > 0
    assert summary.fps == TASK.control_hz == 50
    assert summary.units == "normalized"
    assert summary.data_format == "jsonl"
    assert all(ep["passed"] for ep in summary.episodes)

    # Documented LeRobot v2.1 metadata files.
    info_path = out_dir / "meta" / "info.json"
    tasks_path = out_dir / "meta" / "tasks.jsonl"
    episodes_path = out_dir / "meta" / "episodes.jsonl"
    stats_path = out_dir / "meta" / "episodes_stats.jsonl"
    prov_path = out_dir / "meta" / "robocoder_export.json"
    for p in (info_path, tasks_path, episodes_path, stats_path, prov_path):
        assert p.is_file(), f"missing {p}"

    info = json.loads(info_path.read_text(encoding="utf-8"))
    assert info["codebase_version"] == LEROBOT_CODEBASE_VERSION == "v2.1"
    assert info["robot_type"] == ROBOT_TYPE == "so101_follower"
    assert info["fps"] == 50
    assert info["total_episodes"] == 2
    assert info["total_frames"] == summary.total_frames
    assert info["total_tasks"] == 1
    assert info["total_videos"] == 0
    assert info["total_chunks"] == 1
    assert info["chunks_size"] == CHUNKS_SIZE
    assert info["splits"] == {"train": "0:2"}
    assert info["video_path"] is None

    features = info["features"]
    for key in ("observation.state", "action"):
        assert features[key]["dtype"] == "float32"
        assert features[key]["shape"] == [6]
        assert features[key]["names"] == list(EXPECTED_MOTOR_FEATURES)
    assert features["timestamp"] == {"dtype": "float32", "shape": [1], "names": None}
    for key in ("frame_index", "episode_index", "index", "task_index"):
        assert features[key] == {"dtype": "int64", "shape": [1], "names": None}

    tasks = [json.loads(line) for line in tasks_path.read_text(encoding="utf-8").splitlines()]
    assert tasks == [{"task_index": 0, "task": TASK.goal}]

    episodes = [json.loads(line) for line in episodes_path.read_text(encoding="utf-8").splitlines()]
    assert len(episodes) == 2
    assert [e["episode_index"] for e in episodes] == [0, 1]
    assert sum(e["length"] for e in episodes) == info["total_frames"]
    assert all(e["tasks"] == [TASK.goal] for e in episodes)

    # Check frame-level alignment, timestamps, indices, units, and safety bounds.
    global_idx = 0
    for ep_idx, ep_meta in enumerate(episodes):
        rows = load_episode_rows(out_dir, ep_idx)
        assert len(rows) == ep_meta["length"]
        for k, row in enumerate(rows):
            assert row["episode_index"] == ep_idx
            assert row["frame_index"] == k
            assert row["index"] == global_idx
            assert row["task_index"] == 0
            assert row["timestamp"] == pytest.approx(k / 50.0, abs=1e-6)
            state = row["observation.state"]
            action = row["action"]
            assert len(state) == 6 and len(action) == 6
            assert all(math.isfinite(x) for x in state + action)
            # Arm joints in [-100, 100], gripper in [0, 100] (allow tiny float32 margin).
            assert all(-100.01 <= x <= 100.01 for x in action[:5])
            assert -0.01 <= action[5] <= 100.01
            # Safety max_relative_target = 15 normalized units per step.
            assert all(abs(a - s) <= 15.05 for a, s in zip(action, state))
            global_idx += 1

    # episodes_stats.jsonl matches actual rows.
    stats_lines = [json.loads(line) for line in stats_path.read_text(encoding="utf-8").splitlines()]
    assert len(stats_lines) == 2
    rows0 = load_episode_rows(out_dir, 0)
    actions0 = np.array([r["action"] for r in rows0], dtype=np.float64)
    st0 = stats_lines[0]["stats"]["action"]
    assert st0["count"] == [len(rows0)]
    assert np.allclose(st0["min"], actions0.min(axis=0), atol=1e-5)
    assert np.allclose(st0["max"], actions0.max(axis=0), atol=1e-5)
    assert np.allclose(st0["mean"], actions0.mean(axis=0), atol=1e-5)
    assert np.allclose(st0["std"], actions0.std(axis=0), atol=1e-5)

    # Provenance sidecar explicitly marks sim-only status and records safety limits.
    prov = json.loads(prov_path.read_text(encoding="utf-8"))
    assert prov["task"] == "so101_reach"
    assert prov["sim_only"] is True
    assert prov["units"] == "normalized"
    assert prov["joint_names"] == list(EXPECTED_LEROBOT_JOINTS)
    assert prov["safety_limits"]["max_relative_target"] == pytest.approx(15.0)
    assert prov["safety_limits"]["qd_max"] == pytest.approx(5.0)

    # Schema validator returns zero errors.
    assert validate_dataset(out_dir) == []


def test_export_from_saved_eval_report_matches_controller_export(tmp_path: Path) -> None:
    eval_dir = tmp_path / "eval_out"
    evaluate(TASK, TASK.reference_path, [0], eval_dir, render=False)

    ds_from_report = tmp_path / "ds_report"
    ds_from_ctrl = tmp_path / "ds_ctrl"
    export_report(eval_dir / "report.json", ds_from_report, units="normalized", data_format="jsonl")
    export_controller(TASK.reference_path, ds_from_ctrl, seeds=[0], units="normalized", data_format="jsonl")

    assert validate_dataset(ds_from_report) == []
    rows_rep = load_episode_rows(ds_from_report, 0)
    rows_ctrl = load_episode_rows(ds_from_ctrl, 0)
    assert len(rows_rep) == len(rows_ctrl)
    for r1, r2 in zip(rows_rep, rows_ctrl):
        assert np.allclose(r1["observation.state"], r2["observation.state"], atol=1e-6)
        assert np.allclose(r1["action"], r2["action"], atol=1e-6)
        assert r1["timestamp"] == pytest.approx(r2["timestamp"], abs=1e-6)


def test_export_units_degrees_and_radians_agree_with_normalized(tmp_path: Path) -> None:
    eval_dir = tmp_path / "eval_out"
    evaluate(TASK, TASK.reference_path, [0], eval_dir, render=False)

    ds_norm = tmp_path / "ds_norm"
    ds_deg = tmp_path / "ds_deg"
    ds_rad = tmp_path / "ds_rad"
    export_report(eval_dir, ds_norm, units="normalized", data_format="jsonl")
    export_report(eval_dir, ds_deg, units="degrees", data_format="jsonl")
    export_report(eval_dir, ds_rad, units="radians", data_format="jsonl")

    assert validate_dataset(ds_deg) == []
    assert validate_dataset(ds_rad) == []

    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    lo, hi = so101.joint_ranges(model)
    rows_n = load_episode_rows(ds_norm, 0)
    rows_d = load_episode_rows(ds_deg, 0)
    rows_r = load_episode_rows(ds_rad, 0)
    assert len(rows_n) == len(rows_d) == len(rows_r)
    for rn, rd, rr in zip(rows_n, rows_d, rows_r):
        assert np.allclose(rd["observation.state"], to_units(rn["observation.state"], lo, hi, "degrees"), atol=1e-4)
        assert np.allclose(rd["action"], to_units(rn["action"], lo, hi, "degrees"), atol=1e-4)
        assert np.allclose(rr["observation.state"], to_units(rn["observation.state"], lo, hi, "radians"), atol=1e-5)
        assert np.allclose(rr["action"], to_units(rn["action"], lo, hi, "radians"), atol=1e-5)


def test_export_rejects_non_so101_task_and_tampered_replay(tmp_path: Path) -> None:
    cartpole = get_task("cartpole_balance")
    cp_dir = tmp_path / "cp_eval"
    evaluate(cartpole, cartpole.reference_path, [0], cp_dir, render=False)
    with pytest.raises(ExportError, match="so101_reach"):
        export_report(cp_dir / "report.json", tmp_path / "out_cp")

    # Tampered replay.json.gz action log must be rejected instead of silently exported.
    so_dir = tmp_path / "so_eval"
    evaluate(TASK, TASK.reference_path, [0], so_dir, render=False)
    import gzip

    rp = so_dir / "seed_0" / "replay.json.gz"
    rec = json.loads(gzip.decompress(rp.read_bytes()).decode("utf-8"))
    rec["actions"][0][0] = 99.999
    rp.write_bytes(gzip.compress(json.dumps(rec).encode("utf-8")))
    with pytest.raises(ExportError, match="replay"):
        export_report(so_dir / "report.json", tmp_path / "out_tampered")


def test_only_passed_filters_or_errors_when_none_pass(tmp_path: Path) -> None:
    zero_ctrl = tmp_path / "zero.py"
    zero_ctrl.write_text("def control(obs, t):\n    return [0.0] * 6\n", encoding="utf-8")

    # Without --only-passed, failing trajectory still exports with passed=False in provenance.
    out_all = tmp_path / "ds_zero"
    summary = export_controller(zero_ctrl, out_all, seeds=[0], data_format="jsonl")
    assert summary.total_episodes == 1
    assert summary.episodes[0]["passed"] is False
    assert validate_dataset(out_all) == []

    # With only_passed=True, exporting a failing controller raises ExportError cleanly.
    with pytest.raises(ExportError, match="no passing"):
        export_controller(zero_ctrl, tmp_path / "ds_zero_pass", seeds=[0], only_passed=True, data_format="jsonl")


def test_optional_parquet_and_lerobot_backends_without_heavy_deps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    eval_dir = tmp_path / "eval_out"
    evaluate(TASK, TASK.reference_path, [0], eval_dir, render=False)

    # Simulate missing optional deps: parquet and lerobot raise ExportError with install hint.
    monkeypatch.setitem(sys.modules, "pyarrow", None)
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", None)
    monkeypatch.setitem(sys.modules, "lerobot", None)
    monkeypatch.setitem(sys.modules, "lerobot.datasets", None)
    monkeypatch.setitem(sys.modules, "lerobot.datasets.lerobot_dataset", None)

    with pytest.raises(ExportError, match="pyarrow"):
        export_report(eval_dir, tmp_path / "out_pq_missing", data_format="parquet")
    with pytest.raises(ExportError, match="lerobot"):
        export_report(eval_dir, tmp_path / "out_lr_missing", data_format="lerobot")

    # auto gracefully falls back to jsonl when pyarrow is absent.
    auto_dir = tmp_path / "out_auto"
    summary = export_report(eval_dir, auto_dir, data_format="auto")
    assert summary.data_format == "jsonl"
    assert validate_dataset(auto_dir) == []

    # Optional lerobot writer path tested via a strict mock matching real LeRobotDataset v3.0:
    # - create() enforces exist_ok=False (fails with FileExistsError if root was pre-created)
    # - add_frame(frame) expects "task" inside frame (no task= kwarg)
    # - finalize() must be called to flush metadata
    recorded: dict = {"frames": [], "saved": 0, "finalized": 0}

    class FakeLeRobotDataset:
        def __init__(self, root: Path):
            self.root = root

        @classmethod
        def create(cls, *, repo_id, fps, features, root=None, robot_type=None, use_videos=False):
            root_path = Path(root)
            root_path.mkdir(parents=True, exist_ok=False)  # matches upstream LeRobotDataset.create
            recorded["create"] = {
                "repo_id": repo_id,
                "fps": fps,
                "features": features,
                "root": root_path,
                "robot_type": robot_type,
                "use_videos": use_videos,
            }
            return cls(root_path)

        def add_frame(self, frame):
            assert "task" in frame, "v3.0 add_frame requires task inside frame dict"
            recorded["frames"].append(frame)

        def save_episode(self):
            recorded["saved"] += 1

        def finalize(self):
            recorded["finalized"] += 1
            meta = self.root / "meta"
            meta.mkdir(parents=True, exist_ok=True)
            (meta / "info.json").write_text(
                json.dumps({"codebase_version": "v3.0", "robot_type": ROBOT_TYPE}),
                encoding="utf-8",
            )

    fake_pkg = types.ModuleType("lerobot")
    fake_ds_pkg = types.ModuleType("lerobot.datasets")
    fake_ds_mod = types.ModuleType("lerobot.datasets.lerobot_dataset")
    fake_ds_mod.LeRobotDataset = FakeLeRobotDataset
    monkeypatch.setitem(sys.modules, "lerobot", fake_pkg)
    monkeypatch.setitem(sys.modules, "lerobot.datasets", fake_ds_pkg)
    monkeypatch.setitem(sys.modules, "lerobot.datasets.lerobot_dataset", fake_ds_mod)

    lr_out = tmp_path / "out_lr"
    lr_summary = export_report(eval_dir, lr_out, data_format="lerobot", repo_id="tester/so101_reach_demo")
    assert lr_summary.data_format == "lerobot"
    assert lr_summary.codebase_version == "v3.0"
    assert recorded["create"]["repo_id"] == "tester/so101_reach_demo"
    assert recorded["create"]["fps"] == 50
    assert recorded["create"]["robot_type"] == "so101_follower"
    assert recorded["create"]["use_videos"] is False
    assert recorded["create"]["features"]["observation.state"]["names"] == list(EXPECTED_MOTOR_FEATURES)
    assert recorded["create"]["features"]["action"]["names"] == list(EXPECTED_MOTOR_FEATURES)
    assert recorded["saved"] == 1
    assert recorded["finalized"] == 1
    assert len(recorded["frames"]) == lr_summary.total_frames
    first_frame = recorded["frames"][0]
    assert first_frame["task"] == TASK.goal
    assert isinstance(first_frame["observation.state"], np.ndarray)
    assert first_frame["observation.state"].dtype == np.float32
    assert first_frame["observation.state"].shape == (6,)
    assert first_frame["action"].dtype == np.float32
    assert first_frame["action"].shape == (6,)
    prov = json.loads((lr_out / "meta" / "robocoder_export.json").read_text(encoding="utf-8"))
    assert prov["codebase_version"] == "v3.0"

    # --overwrite with --format lerobot also removes the previous dataset root cleanly before create().
    lr_summary2 = export_report(
        eval_dir, lr_out, data_format="lerobot", repo_id="tester/so101_reach_demo", overwrite=True
    )
    assert lr_summary2.total_episodes == 1
    assert recorded["finalized"] == 2

    # Legacy v2.1 module path (lerobot.common.datasets.lerobot_dataset) with add_frame(frame, task=...) kwarg.
    legacy_rec: dict = {"frames": [], "saved": 0}

    class LegacyLeRobotDataset:
        def __init__(self, root: Path):
            self.root = root

        @classmethod
        def create(cls, *, repo_id, fps, features, root=None, robot_type=None, use_videos=False):
            root_path = Path(root)
            root_path.mkdir(parents=True, exist_ok=False)
            return cls(root_path)

        def add_frame(self, frame, task):
            legacy_rec["frames"].append((frame, task))

        def save_episode(self):
            legacy_rec["saved"] += 1
            meta = self.root / "meta"
            meta.mkdir(parents=True, exist_ok=True)
            (meta / "info.json").write_text(
                json.dumps({"codebase_version": "v2.1", "robot_type": ROBOT_TYPE}),
                encoding="utf-8",
            )

    monkeypatch.setitem(sys.modules, "lerobot.datasets", None)
    monkeypatch.setitem(sys.modules, "lerobot.datasets.lerobot_dataset", None)
    fake_common = types.ModuleType("lerobot.common")
    fake_common_ds = types.ModuleType("lerobot.common.datasets")
    fake_common_mod = types.ModuleType("lerobot.common.datasets.lerobot_dataset")
    fake_common_mod.LeRobotDataset = LegacyLeRobotDataset
    monkeypatch.setitem(sys.modules, "lerobot.common", fake_common)
    monkeypatch.setitem(sys.modules, "lerobot.common.datasets", fake_common_ds)
    monkeypatch.setitem(sys.modules, "lerobot.common.datasets.lerobot_dataset", fake_common_mod)

    legacy_out = tmp_path / "out_lr_v21"
    legacy_summary = export_report(eval_dir, legacy_out, data_format="lerobot")
    assert legacy_summary.codebase_version == "v2.1"
    assert legacy_rec["saved"] == 1
    assert legacy_rec["frames"][0][1] == TASK.goal


def test_validate_dataset_catches_schema_corruption(tmp_path: Path) -> None:
    out_dir = tmp_path / "ds_val"
    export_controller(TASK.reference_path, out_dir, seeds=[0], data_format="jsonl")
    assert validate_dataset(out_dir) == []

    # Corrupt joint order in meta/info.json -> validator must report error.
    info_path = out_dir / "meta" / "info.json"
    info = json.loads(info_path.read_text(encoding="utf-8"))
    info["features"]["action"]["names"] = list(reversed(EXPECTED_MOTOR_FEATURES))
    info_path.write_text(json.dumps(info, indent=2), encoding="utf-8")
    errors = validate_dataset(out_dir)
    assert any("names" in e for e in errors), errors


def test_cli_export_lerobot_end_to_end_and_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out_dir = tmp_path / "cli_ds"
    rc = cli_main(
        [
            "export-lerobot",
            str(TASK.reference_path),
            "--out",
            str(out_dir),
            "--seeds",
            "0",
            "--format",
            "jsonl",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total_episodes"] == 1
    assert payload["robot_type"] == "so101_follower"
    assert payload["data_format"] == "jsonl"
    assert validate_dataset(out_dir) == []

    # Refuses to overwrite existing non-empty output without --overwrite.
    rc2 = cli_main(
        [
            "export-lerobot",
            str(TASK.reference_path),
            "--out",
            str(out_dir),
            "--seeds",
            "0",
            "--format",
            "jsonl",
        ]
    )
    assert rc2 == 2
    assert "already exists" in capsys.readouterr().err

    # --overwrite succeeds cleanly.
    rc3 = cli_main(
        [
            "export-lerobot",
            str(TASK.reference_path),
            "--out",
            str(out_dir),
            "--seeds",
            "0",
            "--format",
            "jsonl",
            "--overwrite",
        ]
    )
    assert rc3 == 0

    # Missing source exits 2 without writing anything.
    missing_out = tmp_path / "never_created"
    rc4 = cli_main(["export-lerobot", str(tmp_path / "missing.py"), "--out", str(missing_out)])
    assert rc4 == 2
    assert not missing_out.exists()


def test_cli_export_lerobot_subprocess_help() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "robocoder.cli", "export-lerobot", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "so101_reach" in proc.stdout
    assert "--units" in proc.stdout
    assert "--format" in proc.stdout


def test_export_uses_post_safety_filter_actions_not_raw_commands(tmp_path: Path) -> None:
    # Controller commands huge out-of-range jumps; safety envelope clamps to bounds and max_relative_target=15.
    bad_ctrl = tmp_path / "huge.py"
    bad_ctrl.write_text("def control(obs, t):\n    return [1e6, -1e6, 500.0, -500.0, 200.0, -50.0]\n", encoding="utf-8")
    out_dir = tmp_path / "ds_clamped"
    summary = export_controller(bad_ctrl, out_dir, seeds=[0], units="normalized", data_format="jsonl")
    assert summary.total_frames > 0
    assert summary.episodes[0]["clamped_steps"] > 0
    assert validate_dataset(out_dir) == []

    rows = load_episode_rows(out_dir, 0)
    for row in rows:
        act = row["action"]
        st = row["observation.state"]
        assert all(-100.01 <= x <= 100.01 for x in act[:5])
        assert -0.01 <= act[5] <= 100.01
        assert all(abs(a - s) <= 15.05 for a, s in zip(act, st))


def test_export_domain_randomized_report(tmp_path: Path) -> None:
    eval_dir = tmp_path / "eval_rand"
    evaluate(TASK, TASK.reference_path, [1000], eval_dir, render=False, rand_salt="test-salt")
    out_dir = tmp_path / "ds_rand"
    summary = export_report(eval_dir / "report.json", out_dir, units="normalized", data_format="jsonl")
    assert summary.total_episodes == 1
    assert summary.total_frames > 0
    assert validate_dataset(out_dir) == []


def test_export_report_seed_selection_and_run_result_rejection(tmp_path: Path) -> None:
    eval_dir = tmp_path / "eval_multi"
    evaluate(TASK, TASK.reference_path, [0, 1], eval_dir, render=False)

    out_sub = tmp_path / "ds_seed1"
    summary = export_report(eval_dir, out_sub, seeds=[1], data_format="jsonl")
    assert summary.total_episodes == 1
    assert summary.episodes[0]["seed"] == 1
    assert validate_dataset(out_sub) == []

    with pytest.raises(ExportError, match="not present"):
        export_report(eval_dir, tmp_path / "ds_missing_seed", seeds=[99], data_format="jsonl")

    # Duplicate seeds rejected cleanly.
    with pytest.raises(ExportError, match="duplicate"):
        export_report(eval_dir, tmp_path / "ds_dup_rep", seeds=[0, 0], data_format="jsonl")
    with pytest.raises(ExportError, match="duplicate"):
        export_controller(TASK.reference_path, tmp_path / "ds_dup_ctrl", seeds=[0, 0], data_format="jsonl")

    # RunResult JSON (results/*.json) gives a helpful hint instead of a raw parse error.
    fake_run = tmp_path / "run_result.json"
    fake_run.write_text(json.dumps({"run_id": "abc", "attempts": []}), encoding="utf-8")
    with pytest.raises(ExportError, match="run result"):
        export_report(fake_run, tmp_path / "ds_from_run")


def test_overwrite_guard_refuses_non_dataset_and_symlinks(tmp_path: Path) -> None:
    eval_dir = tmp_path / "eval_out"
    evaluate(TASK, TASK.reference_path, [0], eval_dir, render=False)

    # Non-dataset directory must NOT be deleted even with --overwrite.
    user_dir = tmp_path / "important_user_dir"
    user_dir.mkdir()
    keep = user_dir / "notes.txt"
    keep.write_text("do not delete", encoding="utf-8")
    with pytest.raises(ExportError, match="non-dataset"):
        export_report(eval_dir, user_dir, overwrite=True, data_format="jsonl")
    assert keep.is_file()

    # Symlink output path must be refused.
    real_dir = tmp_path / "real_target"
    real_dir.mkdir()
    link_dir = tmp_path / "link_target"
    link_dir.symlink_to(real_dir)
    with pytest.raises(ExportError, match="symlink"):
        export_report(eval_dir, link_dir, overwrite=True, data_format="jsonl")

    # export_controller fails fast on existing out_dir before running MuJoCo.
    with pytest.raises(ExportError, match="already exists"):
        export_controller(TASK.reference_path, user_dir, seeds=[0], overwrite=False, data_format="jsonl")


def test_parquet_writer_schema_via_mock_pyarrow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    eval_dir = tmp_path / "eval_out"
    evaluate(TASK, TASK.reference_path, [0, 1], eval_dir, render=False)

    written_paths: list[Path] = []
    captured_types: dict = {}

    class FakeTable:
        def __init__(self, columns):
            self.columns = columns

        def to_pylist(self):
            keys = list(self.columns)
            n = len(self.columns[keys[0]]["values"])
            return [{k: self.columns[k]["values"][i] for k in keys} for i in range(n)]

    fake_pa = types.ModuleType("pyarrow")
    fake_pa.float32 = lambda: "float32"
    fake_pa.int64 = lambda: "int64"
    fake_pa.list_ = lambda inner, size: f"fixed_size_list<{inner}>[{size}]"
    fake_pa.array = lambda values, type=None: {"values": list(values), "type": type}
    fake_pa.table = lambda cols: FakeTable(cols)

    fake_pq = types.ModuleType("pyarrow.parquet")

    def write_table(table, path):
        p = Path(path)
        written_paths.append(p)
        captured_types[p.name] = {k: v["type"] for k, v in table.columns.items()}
        p.write_text(json.dumps(table.columns), encoding="utf-8")

    def read_table(path):
        cols = json.loads(Path(path).read_text(encoding="utf-8"))
        return FakeTable(cols)

    fake_pq.write_table = write_table
    fake_pq.read_table = read_table

    monkeypatch.setitem(sys.modules, "pyarrow", fake_pa)
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", fake_pq)

    out_dir = tmp_path / "ds_pq"
    summary = export_report(eval_dir, out_dir, data_format="auto")
    assert summary.data_format == "parquet"
    assert written_paths == [
        out_dir / "data" / "chunk-000" / "episode_000000.parquet",
        out_dir / "data" / "chunk-000" / "episode_000001.parquet",
    ]
    want_types = {
        "observation.state": "fixed_size_list<float32>[6]",
        "action": "fixed_size_list<float32>[6]",
        "timestamp": "float32",
        "frame_index": "int64",
        "episode_index": "int64",
        "index": "int64",
        "task_index": "int64",
    }
    assert captured_types["episode_000000.parquet"] == want_types
    assert captured_types["episode_000001.parquet"] == want_types
    info = json.loads((out_dir / "meta" / "info.json").read_text(encoding="utf-8"))
    assert info["data_path"] == "data/chunk-{episode_chunk:03d}/episode_{episode_index:06d}.parquet"
    assert validate_dataset(out_dir) == []


def test_review_filesystem_and_security_guards(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    eval_dir = tmp_path / "eval_out"
    evaluate(TASK, TASK.reference_path, [0], eval_dir, render=False)

    # 1. Symlinked data/ inside an existing dataset must NOT delete meta/ before raising ExportError.
    ds_sym = tmp_path / "ds_sym_data"
    export_report(eval_dir, ds_sym, data_format="jsonl")
    outside_dir = tmp_path / "outside_keep"
    outside_dir.mkdir()
    import shutil

    shutil.rmtree(ds_sym / "data")
    (ds_sym / "data").symlink_to(outside_dir)
    with pytest.raises(ExportError, match="symlink"):
        export_report(eval_dir, ds_sym, overwrite=True, data_format="jsonl")
    assert (ds_sym / "meta" / "info.json").is_file(), "meta/ was destroyed before symlink check"

    # 2. Symlinked meta/info.json pointing outside a non-dataset dir must NOT pass overwrite guard.
    non_ds = tmp_path / "non_ds_tricky"
    (non_ds / "meta").mkdir(parents=True)
    outside_info = tmp_path / "outside_info.json"
    outside_info.write_text((ds_sym / "meta" / "info.json").read_text(encoding="utf-8"), encoding="utf-8")
    (non_ds / "meta" / "info.json").symlink_to(outside_info)
    (non_ds / "keep.txt").write_text("important", encoding="utf-8")
    with pytest.raises(ExportError):
        export_report(eval_dir, non_ds, overwrite=True, data_format="jsonl")
    assert (non_ds / "keep.txt").is_file()

    # 3. Malicious data_path format string and chunks_size=0 in meta/info.json must raise ExportError (no OOM/KeyError).
    ds_dos = tmp_path / "ds_dos"
    export_report(eval_dir, ds_dos, data_format="jsonl")
    info_path = ds_dos / "meta" / "info.json"
    orig_info = json.loads(info_path.read_text(encoding="utf-8"))

    for bad_patch in (
        {"data_path": "{episode_chunk:10000000000d}"},
        {"data_path": "{bad_key}"},
        {"data_path": "{episode_chunk.__class__}"},
        {"chunks_size": 0},
        {"chunks_size": True},
    ):
        patched = {**orig_info, **bad_patch}
        info_path.write_text(json.dumps(patched), encoding="utf-8")
        with pytest.raises(ExportError):
            load_episode_rows(ds_dos, 0)

    # 4. Symlinked meta/tasks.jsonl escaping dataset_dir must be caught by validate_dataset.
    info_path.write_text(json.dumps(orig_info), encoding="utf-8")
    outside_tasks = tmp_path / "outside_tasks.jsonl"
    outside_tasks.write_text((ds_dos / "meta" / "tasks.jsonl").read_text(encoding="utf-8"), encoding="utf-8")
    (ds_dos / "meta" / "tasks.jsonl").unlink()
    (ds_dos / "meta" / "tasks.jsonl").symlink_to(outside_tasks)
    errs = validate_dataset(ds_dos)
    assert errs and any("symlink" in e or "outside" in e for e in errs), errs

    # 5. Empty --out "" and hostile --repo-id rejected cleanly with exit 2.
    rc_empty_out = cli_main(["export-lerobot", str(eval_dir), "--out", ""])
    assert rc_empty_out == 2
    assert "error:" in capsys.readouterr().err

    for bad_repo in ("", "../evil", "a/b/c", "bad space"):
        rc_repo = cli_main(
            ["export-lerobot", str(eval_dir), "--out", str(tmp_path / "bad_repo_out"), "--repo-id", bad_repo]
        )
        assert rc_repo == 2
        assert "error:" in capsys.readouterr().err

    # 6. OSError (file used as parent dir of --out) exits 2 with clean stderr error instead of traceback.
    reg_file = tmp_path / "not_a_dir"
    reg_file.write_text("x", encoding="utf-8")
    rc_os = cli_main(["export-lerobot", str(eval_dir), "--out", str(reg_file / "sub")])
    assert rc_os == 2
    assert "error:" in capsys.readouterr().err


def test_review_validate_dataset_hardening(tmp_path: Path) -> None:
    eval_dir = tmp_path / "eval_two"
    evaluate(TASK, TASK.reference_path, [0, 1], eval_dir, render=False)
    ds = tmp_path / "ds_hard"
    export_report(eval_dir, ds, data_format="jsonl")
    assert validate_dataset(ds) == []

    # Helper to copy ds for isolated mutation checks.
    import shutil

    def fresh_copy(name: str) -> Path:
        dst = tmp_path / name
        shutil.copytree(ds, dst)
        return dst

    # Malformed / non-dict JSON in metadata files returns errors (never crashes).
    c1 = fresh_copy("c_info_list")
    (c1 / "meta" / "info.json").write_text("[]", encoding="utf-8")
    assert validate_dataset(c1)

    c2 = fresh_copy("c_tasks_bad_json")
    (c2 / "meta" / "tasks.jsonl").write_bytes(b"\xff\xfe{not json")
    assert validate_dataset(c2)

    c3 = fresh_copy("c_episodes_null")
    (c3 / "meta" / "episodes.jsonl").write_text("null\nnull\n", encoding="utf-8")
    assert validate_dataset(c3)

    c4 = fresh_copy("c_stats_null")
    (c4 / "meta" / "episodes_stats.jsonl").write_text('{"episode_index": 0, "stats": null}\n{"episode_index": 1, "stats": null}\n', encoding="utf-8")
    assert validate_dataset(c4)

    # 0-episode / 0-frame dataset must NOT pass validation.
    c5 = fresh_copy("c_empty_ds")
    info5 = json.loads((c5 / "meta" / "info.json").read_text(encoding="utf-8"))
    info5.update({"total_episodes": 0, "total_frames": 0, "total_tasks": 0, "splits": {"train": "0:0"}})
    (c5 / "meta" / "info.json").write_text(json.dumps(info5), encoding="utf-8")
    (c5 / "meta" / "tasks.jsonl").write_text("", encoding="utf-8")
    (c5 / "meta" / "episodes.jsonl").write_text("", encoding="utf-8")
    (c5 / "meta" / "episodes_stats.jsonl").write_text("", encoding="utf-8")
    assert any("total_episodes" in e or "empty" in e for e in validate_dataset(c5))

    # NaN timestamp, bool indices, bad task_index must be caught.
    c6 = fresh_copy("c_bad_row_fields")
    ep0_path = c6 / "data" / "chunk-000" / "episode_000000.jsonl"
    rows0 = [json.loads(line) for line in ep0_path.read_text(encoding="utf-8").splitlines()]
    rows0[0]["timestamp"] = float("nan")
    rows0[1]["frame_index"] = True
    rows0[2]["task_index"] = 999
    ep0_path.write_text("\n".join(json.dumps(r) for r in rows0) + "\n", encoding="utf-8")
    errs6 = validate_dataset(c6)
    assert any("timestamp" in e for e in errs6), errs6
    assert any("index" in e for e in errs6), errs6
    assert any("task_index" in e for e in errs6), errs6
    # Episode 1 must NOT suffer spurious global_idx poisoning from errors in episode 0.
    assert not any("episode 1" in e for e in errs6), errs6

    # Invalid units in robocoder_export.json must report an error instead of silently skipping bounds check.
    c7 = fresh_copy("c_bad_units")
    prov_path = c7 / "meta" / "robocoder_export.json"
    prov = json.loads(prov_path.read_text(encoding="utf-8"))
    prov["units"] = "bogus_units"
    prov_path.write_text(json.dumps(prov), encoding="utf-8")
    errs7 = validate_dataset(c7)
    assert any("units" in e for e in errs7), errs7


def test_review_zero_action_skip_warning_and_int_stats(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Step-0 crash on seed 0 (0 actions), normal episode on seed 1 -> warns about skipped seed 0.
    ctrl = tmp_path / "seed0_crash.py"
    ctrl.write_text(
        "SEED = None\n"
        "def reset(seed):\n    global SEED\n    SEED = seed\n"
        "def control(obs, t):\n"
        "    if SEED == 0:\n        raise RuntimeError('boom at step 0')\n"
        "    return obs['q']\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "ds_partial_skip"
    summary = export_controller(ctrl, out_dir, seeds=[0, 1], data_format="jsonl")
    assert summary.total_episodes == 1
    assert summary.episodes[0]["seed"] == 1
    assert any("seed 0" in w and "0 recorded actions" in w for w in summary.warnings), summary.warnings
    assert validate_dataset(out_dir) == []

    # Integer columns in episodes_stats.jsonl have integer min/max (not floats).
    st0 = json.loads((out_dir / "meta" / "episodes_stats.jsonl").read_text(encoding="utf-8").splitlines()[0])["stats"]
    for col in ("frame_index", "episode_index", "index", "task_index"):
        assert isinstance(st0[col]["min"][0], int) and not isinstance(st0[col]["min"][0], bool)
        assert isinstance(st0[col]["max"][0], int) and not isinstance(st0[col]["max"][0], bool)

    # All-0-action crash raises ExportError without leaving an empty output dir.
    crash_all = tmp_path / "crash_all.py"
    crash_all.write_text("def control(obs, t):\n    raise RuntimeError('boom')\n", encoding="utf-8")
    never_dir = tmp_path / "ds_crash_all"
    with pytest.raises(ExportError, match="no episodes"):
        export_controller(crash_all, never_dir, seeds=[0], data_format="jsonl")
    assert not never_dir.exists()

    # CLI non-JSON output prints summary + warning, and accepts --units degrees and uppercase .PY.
    upper_ctrl = tmp_path / "UPPER.PY"
    upper_ctrl.write_text(TASK.reference_path.read_text(encoding="utf-8"), encoding="utf-8")
    rc = cli_main(
        [
            "export-lerobot",
            str(upper_ctrl),
            "--out",
            str(tmp_path / "ds_upper_deg"),
            "--seeds",
            "0",
            "--units",
            "degrees",
            "--only-passed",
            "--format",
            "jsonl",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "units=degrees" in captured.out
    assert "warning:" in captured.err


def test_review2_validate_overflow_stats_and_metadata_invariants(tmp_path: Path) -> None:
    import shutil

    eval_dir = tmp_path / "eval_two"
    evaluate(TASK, TASK.reference_path, [0, 1], eval_dir, render=False)
    ds = tmp_path / "ds_base"
    export_report(eval_dir, ds, data_format="jsonl")
    assert validate_dataset(ds) == []

    def fresh_copy(name: str) -> Path:
        dst = tmp_path / name
        shutil.copytree(ds, dst)
        return dst

    # F1a: Huge JSON integer (10**400) in row data / stats must return errors, never crash with OverflowError.
    c_big_row = fresh_copy("c_big_row")
    ep0 = c_big_row / "data" / "chunk-000" / "episode_000000.jsonl"
    rows0 = [json.loads(line) for line in ep0.read_text(encoding="utf-8").splitlines()]
    rows0[0]["timestamp"] = 10**400
    rows0[0]["observation.state"][0] = 10**400
    ep0.write_text("\n".join(json.dumps(r) for r in rows0) + "\n", encoding="utf-8")
    errs_big_row = validate_dataset(c_big_row)
    assert any("timestamp" in e for e in errs_big_row), errs_big_row
    assert any("observation.state" in e for e in errs_big_row), errs_big_row

    # F1b: Huge JSON integer in meta/info.json fps must return errors, never crash with OverflowError.
    c_big_fps = fresh_copy("c_big_fps")
    info_big_fps = json.loads((c_big_fps / "meta" / "info.json").read_text(encoding="utf-8"))
    info_big_fps["fps"] = 10**400
    (c_big_fps / "meta" / "info.json").write_text(json.dumps(info_big_fps), encoding="utf-8")
    errs_big_fps = validate_dataset(c_big_fps)
    assert any("fps" in e for e in errs_big_fps), errs_big_fps

    # F2a: Fabricated episodes_stats.jsonl values must be rejected against actual episode rows.
    c_bad_stats = fresh_copy("c_bad_stats")
    st_path = c_bad_stats / "meta" / "episodes_stats.jsonl"
    st_lines = [json.loads(line) for line in st_path.read_text(encoding="utf-8").splitlines()]
    st_lines[0]["stats"]["action"]["min"] = [999.0] * 6
    st_lines[0]["stats"]["action"]["max"] = [-999.0] * 6
    st_lines[0]["stats"]["action"]["std"] = [-5.0] * 6
    st_path.write_text("\n".join(json.dumps(x) for x in st_lines) + "\n", encoding="utf-8")
    errs_bad_stats = validate_dataset(c_bad_stats)
    assert errs_bad_stats and any("episodes_stats" in e for e in errs_bad_stats), errs_bad_stats

    # F2b: Float/bool count in episodes_stats.jsonl must be rejected.
    c_float_cnt = fresh_copy("c_float_cnt")
    st_path2 = c_float_cnt / "meta" / "episodes_stats.jsonl"
    st_lines2 = [json.loads(line) for line in st_path2.read_text(encoding="utf-8").splitlines()]
    st_lines2[0]["stats"]["action"]["count"] = [float(st_lines2[0]["stats"]["action"]["count"][0])]
    st_path2.write_text("\n".join(json.dumps(x) for x in st_lines2) + "\n", encoding="utf-8")
    errs_float_cnt = validate_dataset(c_float_cnt)
    assert errs_float_cnt and any("count" in e for e in errs_float_cnt), errs_float_cnt

    # F3a: Corrupted splits, total_chunks, total_videos, and bool shape in meta/info.json must be caught.
    c_bad_info = fresh_copy("c_bad_info")
    info_bad = json.loads((c_bad_info / "meta" / "info.json").read_text(encoding="utf-8"))
    info_bad["splits"] = {"train": "0:999"}
    info_bad["total_chunks"] = 99
    info_bad["total_videos"] = -1
    info_bad["features"]["timestamp"]["shape"] = [True]
    (c_bad_info / "meta" / "info.json").write_text(json.dumps(info_bad), encoding="utf-8")
    errs_bad_info = validate_dataset(c_bad_info)
    assert any("splits" in e for e in errs_bad_info), errs_bad_info
    assert any("total_chunks" in e for e in errs_bad_info), errs_bad_info
    assert any("total_videos" in e for e in errs_bad_info), errs_bad_info
    assert any("shape" in e for e in errs_bad_info), errs_bad_info

    # F3b: Missing/unknown tasks in meta/episodes.jsonl must be caught.
    c_bad_ep_tasks = fresh_copy("c_bad_ep_tasks")
    eps_path = c_bad_ep_tasks / "meta" / "episodes.jsonl"
    eps = [json.loads(line) for line in eps_path.read_text(encoding="utf-8").splitlines()]
    eps[0]["tasks"] = ["completely unknown task"]
    del eps[1]["tasks"]
    eps_path.write_text("\n".join(json.dumps(x) for x in eps) + "\n", encoding="utf-8")
    errs_ep_tasks = validate_dataset(c_bad_ep_tasks)
    assert any("tasks" in e for e in errs_ep_tasks), errs_ep_tasks

    # F3c: Duplicate task_index in meta/tasks.jsonl must be caught.
    c_dup_task = fresh_copy("c_dup_task")
    info_dup = json.loads((c_dup_task / "meta" / "info.json").read_text(encoding="utf-8"))
    info_dup["total_tasks"] = 2
    (c_dup_task / "meta" / "info.json").write_text(json.dumps(info_dup), encoding="utf-8")
    (c_dup_task / "meta" / "tasks.jsonl").write_text(
        json.dumps({"task_index": 0, "task": TASK.goal})
        + "\n"
        + json.dumps({"task_index": 0, "task": TASK.goal})
        + "\n",
        encoding="utf-8",
    )
    errs_dup_task = validate_dataset(c_dup_task)
    assert any("duplicate task_index" in e for e in errs_dup_task), errs_dup_task

    # F8: Single-frame episode and multi-chunk dataset (chunks_size=1) both validate cleanly.
    c_multi = fresh_copy("c_multi_chunk")
    info_m = json.loads((c_multi / "meta" / "info.json").read_text(encoding="utf-8"))
    info_m["chunks_size"] = 1
    info_m["total_chunks"] = 2
    (c_multi / "meta" / "info.json").write_text(json.dumps(info_m), encoding="utf-8")
    (c_multi / "data" / "chunk-001").mkdir(parents=True)
    shutil.move(
        str(c_multi / "data" / "chunk-000" / "episode_000001.jsonl"),
        str(c_multi / "data" / "chunk-001" / "episode_000001.jsonl"),
    )
    assert validate_dataset(c_multi) == []

    # Single-frame valid episode (length=1, std=0.0) and bool count=[True] rejected on it.
    one_step_ctrl = tmp_path / "one_step.py"
    one_step_ctrl.write_text(
        "N = 0\n"
        "def control(obs, t):\n"
        "    global N\n"
        "    N += 1\n"
        "    if N > 1:\n"
        "        raise RuntimeError('stop after 1 step')\n"
        "    return obs['q']\n",
        encoding="utf-8",
    )
    ds_one = tmp_path / "ds_one_frame"
    sum_one = export_controller(one_step_ctrl, ds_one, seeds=[0], data_format="jsonl")
    assert sum_one.total_frames == 1
    assert validate_dataset(ds_one) == []
    st_one_path = ds_one / "meta" / "episodes_stats.jsonl"
    st_one = json.loads(st_one_path.read_text(encoding="utf-8").splitlines()[0])
    st_one["stats"]["action"]["count"] = [True]
    st_one_path.write_text(json.dumps(st_one) + "\n", encoding="utf-8")
    errs_bool_cnt = validate_dataset(ds_one)
    assert any("count" in e for e in errs_bool_cnt), errs_bool_cnt


def test_review2_load_episode_rows_symlinks_and_relative_data_path(tmp_path: Path) -> None:
    import shutil

    eval_dir = tmp_path / "eval_one"
    evaluate(TASK, TASK.reference_path, [0], eval_dir, render=False)
    ds = tmp_path / "ds_real"
    export_report(eval_dir, ds, data_format="jsonl")

    # F4a: load_episode_rows must refuse symlinked dataset root.
    ds_link = tmp_path / "ds_link"
    ds_link.symlink_to(ds)
    with pytest.raises(ExportError, match="symlink"):
        load_episode_rows(ds_link, 0)

    # F4b: Absolute data_path or '..' traversal inside root must be rejected.
    ds_abs = tmp_path / "ds_abs"
    shutil.copytree(ds, ds_abs)
    info_path = ds_abs / "meta" / "info.json"
    info = json.loads(info_path.read_text(encoding="utf-8"))
    abs_ep = str((ds_abs / "data" / "chunk-000" / "episode_000000.jsonl").resolve())
    info["data_path"] = abs_ep
    info_path.write_text(json.dumps(info), encoding="utf-8")
    with pytest.raises(ExportError):
        load_episode_rows(ds_abs, 0)
    assert validate_dataset(ds_abs)

    info["data_path"] = "data/chunk-000/../chunk-000/episode_{episode_index:06d}.jsonl"
    info_path.write_text(json.dumps(info), encoding="utf-8")
    with pytest.raises(ExportError):
        load_episode_rows(ds_abs, 0)

    # F4c: Intermediate symlink directory inside dataset root must be refused.
    ds_mid = tmp_path / "ds_mid_sym"
    shutil.copytree(ds, ds_mid)
    real_chunk = ds_mid / "data" / "real_chunk"
    shutil.move(str(ds_mid / "data" / "chunk-000"), str(real_chunk))
    (ds_mid / "data" / "chunk-000").symlink_to(real_chunk)
    with pytest.raises(ExportError, match="symlink"):
        load_episode_rows(ds_mid, 0)
    assert validate_dataset(ds_mid)


def test_review2_lerobot_overwrite_cwd_preserves_existing_dataset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    eval_dir = tmp_path / "eval_one"
    evaluate(TASK, TASK.reference_path, [0], eval_dir, render=False)
    ds = tmp_path / "ds_cwd"
    export_report(eval_dir, ds, data_format="jsonl")

    class FakeLeRobotDataset:
        @classmethod
        def create(cls, *, repo_id, fps, features, root=None, robot_type=None, use_videos=False):
            Path(root).mkdir(parents=True, exist_ok=False)
            return cls()

        def add_frame(self, frame):
            pass

        def save_episode(self):
            pass

        def finalize(self):
            pass

    fake_pkg = types.ModuleType("lerobot")
    fake_ds_pkg = types.ModuleType("lerobot.datasets")
    fake_ds_mod = types.ModuleType("lerobot.datasets.lerobot_dataset")
    fake_ds_mod.LeRobotDataset = FakeLeRobotDataset
    monkeypatch.setitem(sys.modules, "lerobot", fake_pkg)
    monkeypatch.setitem(sys.modules, "lerobot.datasets", fake_ds_pkg)
    monkeypatch.setitem(sys.modules, "lerobot.datasets.lerobot_dataset", fake_ds_mod)

    # F5: Targeting '.' (cwd) with --format lerobot --overwrite must raise ExportError BEFORE deleting meta/ or data/.
    monkeypatch.chdir(ds)
    with pytest.raises(ExportError):
        export_report(eval_dir, ".", data_format="lerobot", overwrite=True)
    assert (ds / "meta" / "info.json").is_file(), "meta/ was deleted even though '.' cannot be rmdir'd"
    assert (ds / "data" / "chunk-000" / "episode_000000.jsonl").is_file()


def test_review2_export_report_rejects_out_of_bounds_forged_actions(tmp_path: Path) -> None:
    import gzip
    from robocoder.replay_record import CHAIN_SEED, action_log_hash, chain_link

    eval_dir = tmp_path / "eval_forged"
    evaluate(TASK, TASK.reference_path, [0], eval_dir, render=False)

    # Forge a replay with an out-of-range action [500.0, ...] whose chain & hashes still match,
    # exploiting so101.apply clipping actions silently during replay_seed.
    rp = eval_dir / "seed_0" / "replay.json.gz"
    rec = json.loads(gzip.decompress(rp.read_bytes()).decode("utf-8"))
    # Set action[0][0] = 500.0 (so101.apply clips to 100.0); re-simulate to match obs & chain.
    from robocoder.backend import MujocoBackend
    from robocoder.replay_record import flatten_obs

    backend = MujocoBackend(TASK)
    backend.reset(0)
    forged_actions = [list(a) for a in rec["actions"]]
    forged_actions[0][0] = 500.0
    forged_obs = []
    for k in range(len(forged_actions) + 1):
        obs = backend.observe()
        forged_obs.append(flatten_obs(obs))
        if k < len(forged_actions):
            backend.apply(forged_actions[k])
            backend.step()

    prev = CHAIN_SEED
    chain = []
    for k, o in enumerate(forged_obs):
        prev = chain_link(prev, o, forged_actions[k] if k < len(forged_actions) else None)
        chain.append(prev.hex())

    # Update verdict & metrics to match replayed trajectory.
    from robocoder.types import Sample

    backend2 = MujocoBackend(TASK)
    backend2.reset(0)
    hist = []
    for k in range(len(forged_actions) + 1):
        obs = backend2.observe()
        hist.append(Sample(k / TASK.control_hz, obs))
        v = TASK.check(hist)
        if v.status != "running":
            forged_actions = forged_actions[:k]
            forged_obs = forged_obs[: k + 1]
            break
        if k < len(forged_actions):
            backend2.apply(forged_actions[k])
            backend2.step()

    prev = CHAIN_SEED
    chain = []
    for k, o in enumerate(forged_obs):
        prev = chain_link(prev, o, forged_actions[k] if k < len(forged_actions) else None)
        chain.append(prev.hex())

    rec["actions"] = forged_actions
    rec["obs"] = forged_obs
    rec["chain"] = [c[:16] for c in chain]
    rec["trajectory_sha256"] = chain[-1]
    rec["verdict"] = {"status": v.status, "reason": v.reason, "metrics": v.metrics}
    rp.write_bytes(gzip.compress(json.dumps(rec).encode("utf-8")))

    rep_path = eval_dir / "report.json"
    rep_data = json.loads(rep_path.read_text(encoding="utf-8"))
    s0 = rep_data["seeds"][0]
    s0["steps"] = len(forged_actions)
    s0["passed"] = v.status == "passed"
    s0["failure_reason"] = v.reason
    s0["metrics"] = v.metrics
    s0["trajectory_sha256"] = chain[-1]
    s0["action_log_sha256"] = action_log_hash(forged_actions)
    rep_path.write_text(json.dumps(rep_data), encoding="utf-8")

    # F6: export_report must reject out-of-bounds actions instead of emitting an invalid dataset.
    with pytest.raises(ExportError, match="bounds|limits|range"):
        export_report(rep_path, tmp_path / "ds_forged_out", data_format="jsonl")


def test_review2_reset_crash_skips_seed_consistently_with_step0_crash(tmp_path: Path) -> None:
    # F7: Controller crashing in reset(0) (0 obs, 0 actions) must skip seed 0 with a warning
    # and export seed 1, matching step-0 control() crash behavior.
    ctrl = tmp_path / "reset0_crash.py"
    ctrl.write_text(
        "def reset(seed):\n"
        "    if seed == 0:\n"
        "        raise RuntimeError('boom in reset')\n"
        "def control(obs, t):\n"
        "    return obs['q']\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "ds_reset_skip"
    summary = export_controller(ctrl, out_dir, seeds=[0, 1], data_format="jsonl")
    assert summary.total_episodes == 1
    assert summary.episodes[0]["seed"] == 1
    assert any("seed 0" in w and "0 recorded actions" in w for w in summary.warnings), summary.warnings
    assert validate_dataset(out_dir) == []



