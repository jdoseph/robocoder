# SO-101 Real-Arm Procedure (Software-Only Prep)

> **Untested on hardware.** Robocoder has never been run on, calibrated against, or validated on a physical SO-101 arm. Treat every command below as a draft starting point, clear the workspace, clamp the base, and keep a hand on a physical 7.4 V power cutoff switch.

## 1. Joint Mapping and Units

`robocoder export-lerobot` maps `so101_reach` episodes (post-safety-filter actions and measured joint states) to the documented LeRobot v2.1 `so101_follower` dataset schema (`meta/info.json`, `meta/tasks.jsonl`, `meta/episodes.jsonl`, `meta/episodes_stats.jsonl`, plus `meta/robocoder_export.json` provenance).

The 6-element order of `observation.state` and `action` matches both LeRobot's `so101_follower` and the vendored MuJoCo Menagerie `so101.xml`:

| Index | Joint | LeRobot feature | MJCF range (rad) | MJCF range (deg) | `--units normalized` (`use_degrees=False`) | `--units degrees` (`use_degrees=True`) |
|---|---|---|---|---|---|---|
| 0 | `shoulder_pan` | `shoulder_pan.pos` | `-1.91986 .. 1.91986` | `-110.0° .. 110.0°` | `RANGE_M100_100` (`-100 .. 100`) | degrees from midpoint (`-110° .. 110°`) |
| 1 | `shoulder_lift` | `shoulder_lift.pos` | `-1.74533 .. 1.74533` | `-100.0° .. 100.0°` | `RANGE_M100_100` (`-100 .. 100`) | degrees from midpoint (`-100° .. 100°`) |
| 2 | `elbow_flex` | `elbow_flex.pos` | `-1.69000 .. 1.69000` | `-96.8° .. 96.8°` | `RANGE_M100_100` (`-100 .. 100`) | degrees from midpoint (`-96.8° .. 96.8°`) |
| 3 | `wrist_flex` | `wrist_flex.pos` | `-1.65806 .. 1.65806` | `-95.0° .. 95.0°` | `RANGE_M100_100` (`-100 .. 100`) | degrees from midpoint (`-95.0° .. 95.0°`) |
| 4 | `wrist_roll` | `wrist_roll.pos` | `-2.74385 .. 2.84121` | `-157.2° .. 162.8°` | `RANGE_M100_100` (`-100 .. 100`) | degrees from midpoint (`-160.0° .. 160.0°`) |
| 5 | `gripper` | `gripper.pos` | `-0.17453 .. 1.74533` | `-10.0° .. 100.0°` | `RANGE_0_100` (`0 .. 100`) | `RANGE_0_100` (`0 .. 100`) |

`--units radians` exports raw MJCF radians for all six joints (for sim inspection, not direct LeRobot hardware replay).

## 2. What a Person With an Arm Would Run

### Step 1: Install optional LeRobot dependencies (on the hardware machine)

Robocoder keeps its core dependencies minimal and does not install `lerobot` or `pyarrow`. On a machine with an SO-101 arm, install `lerobot` (which provides `pyarrow` and `lerobot-calibrate` / `lerobot-replay`):

```bash
pip install lerobot
```

Without `pyarrow`, `robocoder export-lerobot --format auto` falls back to `.jsonl` episode files with the same column schema. With `pyarrow` installed, `--format auto` writes standard LeRobot v2.1 `.parquet` episode files (`codebase_version: "v2.1"`).

**LeRobot v2.1 vs v3.0 compatibility:** the built-in `--format auto|parquet|jsonl` writers emit the documented LeRobot v2.1 layout. If your hardware machine runs a newer `lerobot` release that expects dataset `v3.0`, pass `--format lerobot` so `robocoder` delegates directly to your installed `LeRobotDataset.create(...)` (supporting both modern `lerobot.datasets.lerobot_dataset` v3.0 with `finalize()` and legacy `lerobot.common.datasets.lerobot_dataset` v2.1) and records the actual `codebase_version` in `meta/robocoder_export.json`. Alternatively, convert a v2.1 export using LeRobot's v2.1-to-v3.0 migration script before replaying.

### Step 2: Export passing `so101_reach` episodes

From a controller file (evaluated through the sandbox and `safety.toml` envelope):

```bash
robocoder export-lerobot robocoder/tasks/so101_reach/reference_controller.py \
  --out ./so101_reach_ds \
  --seeds 0 \
  --only-passed \
  --units normalized
```

Or from an existing `robocoder eval so101_reach ...` report directory:

```bash
robocoder export-lerobot runs/eval_so101_reach/report.json \
  --out ./so101_reach_ds \
  --only-passed \
  --units normalized
```

Pass `--units degrees` if your LeRobot follower config sets `use_degrees=True` (and pass `--robot.use_degrees=true` to `lerobot-replay` below so units match). Before touching hardware, inspect `so101_reach_ds/meta/robocoder_export.json` and confirm `passed: true`, `clamped_steps: 0`, and `trip_reason: null`.

### Step 3: Calibrate the physical follower arm

```bash
lerobot-calibrate \
  --robot.type=so101_follower \
  --robot.port=/dev/ttyACM0 \
  --robot.id=my_so101_follower
```

Move each joint smoothly through its full safe mechanical range during calibration. Pay special attention to `wrist_roll` (a known calibration pitfall in LeRobot issue #3193) and verify each joint's sign direction matches the MJCF before sending any trajectory.

### Step 4: Match the starting pose and replay conservatively

1. Check frame `0` of `observation.state` in the exported episode and gently position the unpowered arm near that starting pose so the first commanded setpoint is not a large jump.
2. Always pass an explicit `--robot.max_relative_target` (LeRobot issue #1483 defaults it to `None`, which allows full-speed jumps). Start at `5` normalized units per step and only increase toward `15` after confirming smooth, collision-free motion:

```bash
lerobot-replay \
  --robot.type=so101_follower \
  --robot.port=/dev/ttyACM0 \
  --robot.id=my_so101_follower \
  --dataset.repo_id=local/robocoder_so101_reach \
  --dataset.root=./so101_reach_ds \
  --dataset.episode=0 \
  --robot.max_relative_target=5
```

If you exported with `--units degrees`, add `--robot.use_degrees=true` to the `lerobot-replay` command above (and never mix `--units degrees` with `use_degrees=false`, or `--units normalized` with `use_degrees=true`). Note that `so101_reach` exports at `fps = 50` (matching the 50 Hz sim control rate). Verify your USB-TTL bus sustains 50 Hz reliably or downsample before running on hardware.

## 3. Safety Limits

Limits enforced in simulation (`robocoder/tasks/so101_reach/safety.toml` and `so101.xml`):

| Limit | Sim value | Notes for real arm |
|---|---|---|
| Joint bounds (`q_min` / `q_max`) | arm `-100..100`, gripper `0..100` | Matches MJCF ranges; real limits come from `lerobot-calibrate`. |
| Step delta (`max_relative_target`) | `15.0` norm units / 20 ms step (0.25–0.42 rad) | Start lower (`5`) on first hardware run; reference controller stays `<= 2.0`. |
| Joint speed (`qd_max`) | `5.0` rad/s measured (trips) | STS3215 no-load speed is ~4.71 rad/s at 7.4 V; checked at 50 Hz in sim, not per substep. |
| Stall torque (`forcerange`) | `±2.94` N·m in MJCF | Approximates STS3215 stall torque (~30 kg·cm at 7.4 V); not enforced by `safety.toml` in position mode. |
| Watchdog (`watchdog_s`) | `0.5` s | Controller reply deadline in sim only. |
| Sustained clamp trip | `50` consecutive steps (1.0 s) | Trips on a stuck/saturated controller in sim. |

**Not enforced in `so101_reach/safety.toml` today:** there is no `table_z` floor check, no `ee_box` workspace boundary, and no self-collision check on `so101_reach`. A real desk collision will not be caught by the exported trajectory alone.

## 4. What Is Untested

- **Physical hardware execution:** zero tests on a real SO-101 arm, real STS3215 servos, serial bus (`/dev/ttyACM*`), or physical torque-off / e-stop wiring.
- **Calibration equivalence:** `so101_reach` assumes calibrated min/max equals the MJCF joint limits. Real arms have per-unit calibration bounds, homing offsets, `drive_mode` sign conventions, and `wrist_roll` zeroing differences.
- **Sim-to-real dynamics gap:** Menagerie actuator gains (`kp=998.22`, `kv=2.731`) are approximate and have not been fitted with `mujoco.sysid` (roadmap R1); real servo backlash, compliance, cable drag, and USB bus latency are not matched.
- **Upstream `lerobot` package integration:** CI does not install `lerobot` or `pyarrow`. Export output is tested against the documented LeRobot v2.1 schema and mocked `pyarrow`/`lerobot` writers, not against live `LeRobotDataset` loading or `lerobot-replay`.
- **Closed-loop real-arm execution:** `so101_reach` controllers consume `obs["ee"]`, `obs["ee_jac"]`, and `obs["target"]`, which a bare SO-101 follower does not provide without external FK and target perception. `export-lerobot` exports recorded open-loop joint trajectories (`observation.state` + `action`) for inspection, replay experiments, or imitation-learning dataset prep, not a live closed-loop hardware backend.
