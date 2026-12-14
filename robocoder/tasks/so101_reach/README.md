# so101_reach

A simulated SO-101 arm (MuJoCo Menagerie `robotstudio_so101`, six STS3215 position servos) stands on the floor at the origin, x forward, y left, z up (metres). A green sphere marks a 3-D target. Move the gripper tip (`gripperframe` site, on the fixed jaw's tip) onto the target and hold it still. The interface follows LeRobot's SO-101 follower so a controller written here has the same shape as a LeRobot one.

## Joints and normalization (LeRobot convention)
Order is fixed and identical in `q`, `qd`, `q_rad` and the action: `shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper`. LeRobot's keys are `"<name>.pos"` (see `state`).

The five arm joints use LeRobot's `RANGE_M100_100`, the gripper uses `RANGE_0_100`. With `lo, hi` the MJCF joint range in rad:

- arm joint: `norm = 200 * (rad - lo) / (hi - lo) - 100`, `rad = lo + (norm + 100) / 200 * (hi - lo)`
- gripper: `norm = 100 * (rad - lo) / (hi - lo)`, `rad = lo + norm / 100 * (hi - lo)` (0 = closed end of the range, 100 = fully open)

| joint | lo (rad) | hi (rad) | norm 0 (rad) | rad per norm unit |
|---|---|---|---|---|
| shoulder_pan | -1.91986 | 1.91986 | 0 | 0.01920 |
| shoulder_lift | -1.74533 | 1.74533 | 0 | 0.01745 |
| elbow_flex | -1.69 | 1.69 | 0 | 0.01690 |
| wrist_flex | -1.658063 | 1.658063 | 0 | 0.01658 |
| wrist_roll | -2.743847 | 2.841206 | 0.048680 | 0.02792 |
| gripper | -0.174533 | 1.745329 | (50 -> 0.7854) | 0.01920 |

**What is assumed:** on real hardware LeRobot's range comes from your own calibration (you move every joint through its range, the recorded min/max become -100/+100). Here the calibrated min/max are *assumed to equal the MJCF joint limits*, so the calibration midpoint is the MJCF range centre. Joint sign/direction offsets (`drive_mode`, homing offsets) are not modelled. This is simulation only: nothing here was run on, or validated against, a physical arm, and the Menagerie servo gains are an approximation of the real STS3215 (see its `so101.xml`).

## Observation (`obs` dict)
| key | unit | meaning |
|---|---|---|
| `q` | normalized | six joint positions in the action space (use this for targets) |
| `q_rad` | rad | the same joints, raw radians |
| `qd` | rad/s | joint velocities |
| `state` | normalized | `{"shoulder_pan.pos": ..., ..., "gripper.pos": ...}`, LeRobot-style keys |
| `ee` | m | `[x, y, z]` gripper tip in the base frame |
| `ee_vel` | m/s | `[vx, vy, vz]` |
| `ee_jac` | m/rad | 3x5 position Jacobian of `ee` w.r.t. the five arm joints in rad, flattened row-major to 15 floats (x row, y row, z row; reshape with `(3, 5)`), provided so no kinematics model is needed |
| `target` | m | `[x, y, z]` target, same frame as `ee` |

## Action
Six normalized joint position targets `[shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper]`: arm joints in [-100, 100], gripper in [0, 100]. They drive the Menagerie position actuators (kp 998, actuator velocity damping kv 2.731, force limit +/-2.94 N·m, plus 0.6 passive joint damping, so about 3.3 N·m·s/rad of total damping) after conversion to radians. Control rate 50 Hz; physics step 5 ms. To build a LeRobot-style dict, use `{f"{n}.pos": a for n, a in zip(names, action)}`.

## Physics
Menagerie model, unmodified: link masses 0.08-0.15 kg, gravity on, frictionloss and armature per STS3215 class. The servos are position-controlled, so a jump in target makes the arm accelerate at the servo's limit; move targets in small increments.

## Safety envelope (sim)
`safety.toml` is on: targets are clamped to the joint ranges (arm -100..100, gripper 0..100), to within 15 normalized units of the measured position per step (like LeRobot's `max_relative_target`), and measured joint speed above 5.0 rad/s trips (STS3215 no-load speed is about 4.7 rad/s at 7.4 V). Stall torque (about 2.9 N·m at 7.4 V) is the MJCF force limit. See `safety.toml` for sources.

## Start
Every joint starts at rest, within about +/-10% of its range from the range centre, gripper partly open, actuators already holding that pose. The gripper tip starts at least 0.08 m from the target (so holding still never passes), and the target pose is collision-free. The target is the gripper tip position of a random pose inside the middle half of the arm joints' ranges (pan within +/-45% of its range), at least 0.06 m above the floor, so it is always reachable.

## Success
The gripper tip must stay within 0.02 m of the target and move slower than 0.05 m/s for 0.5 s continuously, at some point before t = 6 s. Orientation and gripper opening do not matter.

## Known limitations
- Decision on `obs["ee_jac"]`: deferred. A real SO-101 never emits a MuJoCo Jacobian, and with it the task reduces to a short damped-least-squares snippet; removing it needs the kinematic chain documented here plus a reference doing FK/IK in numpy, which is not done yet.
- The reference controller (greedy DLS) fails on roughly 0.5% of seeds; joint speed (`qd_max`) is checked at the 50 Hz control rate, not on every 5 ms physics substep.
