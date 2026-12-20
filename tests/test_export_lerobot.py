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

    # Optional lerobot writer path tested via a lightweight mock LeRobotDataset.
    recorded: dict = {"frames": [], "saved": 0}

    class FakeLeRobotDataset:
        @classmethod
        def create(cls, *, repo_id, fps, features, root=None, robot_type=None, use_videos=False):
            recorded["create"] = {
                "repo_id": repo_id,
                "fps": fps,
                "features": features,
                "root": Path(root),
                "robot_type": robot_type,
                "use_videos": use_videos,
            }
            Path(root).mkdir(parents=True, exist_ok=True)
            return cls()

        def add_frame(self, frame, task=None):
            recorded["frames"].append((frame, task))

        def save_episode(self):
            recorded["saved"] += 1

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
    assert recorded["create"]["repo_id"] == "tester/so101_reach_demo"
    assert recorded["create"]["fps"] == 50
    assert recorded["create"]["robot_type"] == "so101_follower"
    assert recorded["create"]["use_videos"] is False
    assert recorded["create"]["features"]["observation.state"]["names"] == list(EXPECTED_MOTOR_FEATURES)
    assert recorded["create"]["features"]["action"]["names"] == list(EXPECTED_MOTOR_FEATURES)
    assert recorded["saved"] == 1
    assert len(recorded["frames"]) == lr_summary.total_frames
    first_frame, first_task = recorded["frames"][0]
    assert first_task == TASK.goal
    assert isinstance(first_frame["observation.state"], np.ndarray)
    assert first_frame["observation.state"].dtype == np.float32
    assert first_frame["observation.state"].shape == (6,)
    assert first_frame["action"].dtype == np.float32
    assert first_frame["action"].shape == (6,)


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
    evaluate(TASK, TASK.reference_path, [0], eval_dir, render=False)

    captured: dict = {}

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
        captured["path"] = Path(path)
        captured["types"] = {k: v["type"] for k, v in table.columns.items()}
        captured["table"] = table
        Path(path).write_bytes(b"FAKEPARQUET")

    fake_pq.write_table = write_table
    fake_pq.read_table = lambda path: captured["table"]

    monkeypatch.setitem(sys.modules, "pyarrow", fake_pa)
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", fake_pq)

    out_dir = tmp_path / "ds_pq"
    summary = export_report(eval_dir, out_dir, data_format="auto")
    assert summary.data_format == "parquet"
    assert captured["path"] == out_dir / "data" / "chunk-000" / "episode_000000.parquet"
    assert captured["types"] == {
        "observation.state": "fixed_size_list<float32>[6]",
        "action": "fixed_size_list<float32>[6]",
        "timestamp": "float32",
        "frame_index": "int64",
        "episode_index": "int64",
        "index": "int64",
        "task_index": "int64",
    }
    info = json.loads((out_dir / "meta" / "info.json").read_text(encoding="utf-8"))
    assert info["data_path"] == "data/chunk-{episode_chunk:03d}/episode_{episode_index:06d}.parquet"
    assert validate_dataset(out_dir) == []

