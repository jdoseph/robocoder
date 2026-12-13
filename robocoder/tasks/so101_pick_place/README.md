# so101_pick_place

The same simulated SO-101 arm as `so101_reach` (MuJoCo Menagerie `robotstudio_so101`, six STS3215 position servos, standing at the origin, x forward, y left, z up, metres) stands on a flat table (the floor, z = 0). A 2.5 cm red cube rests on the table to one side of the arm, at a random position and yaw (<= 0.3 rad). A green disc marks a goal zone on the other side. Pick the cube up with the gripper, carry it to the goal zone, put it down and let go. The model and meshes are shared with `so101_reach`, unmodified.

## Joints, normalization, action
Identical to `so101_reach` (read its README for the table): order `shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper`; arm joints -100..100 over the MJCF range, gripper 0..100 (0 = closed end, 100 = fully open); LeRobot keys `"<name>.pos"`. The action is six normalized joint position targets. Control rate 50 Hz, physics step 5 ms. Simulation only; nothing here was validated on a physical arm.

## Observation (`obs` dict)
| key | unit | meaning |
|---|---|---|
| `q`, `q_rad`, `qd`, `state` | as in `so101_reach` | joint positions (normalized / rad), joint velocities (rad/s), LeRobot-style dict |
| `ee` | m | `[x, y, z]` of the `gripperframe` site, the tip of the fixed jaw, in the base frame |
| `cube` | m | cube centre; it is 0.0125 when resting on the table |
| `cube_quat` | | cube orientation, `w x y z` |
| `cube_vel` | m/s | cube linear velocity |
| `cube_contacts` | count | `[fixed jaw/gripper body, moving jaw, any other robot part]` contact points touching the cube |
| `goal` | m | `[x, y, z]` centre of the goal zone (on the table) |

There is **no end-effector Jacobian or inverse kinematics** in the observation. `reference_controller.py` bundles a small MuJoCo-free forward kinematics (constants copied from the MJCF) and solves IK with it, using only `obs`; you may do the same. The sandboxed controller has no access to the MuJoCo model.

## Physics
Gripper collision geoms are Menagerie's (friction 1, condim 6). Cube: 20 g, friction 1.2, no welds, no adhesion. Gravity on. The jaws are driven by the same position actuator as the other joints: a closed command against the cube squeezes it at up to the servo force limit. The cube is small relative to the jaw opening, so the jaw axis (radial direction when `wrist_roll` is 0) has to line up with the cube. With the tool pointing straight down, positions further than about 0.24 m from the shoulder axis are outside the wrist-flex range, so cubes and goals are generated within reach.

## Safety envelope (sim)
Same `safety.toml` limits as `so101_reach`: targets clamped to the joint ranges, at most 15 normalized units from the measured position per step, measured joint speed above 5.0 rad/s trips.

## Start
Arm joints start near the range centre (+/-5% of range), at rest, gripper half open, actuators already holding that pose. Cube and goal are 0.17-0.235 m (radius) from the shoulder axis, on opposite sides (cube on one of the two sides, chosen by seed), so they are at least 0.1 m apart.

## Success (all must hold)
Within t = 15 s there is a 0.5 s interval in which, continuously:
- the cube centre is within 0.03 m (xy) of the goal centre and resting on the table (z within 4 mm of 0.0125),
- the cube moves slower than 0.02 m/s,
- no part of the robot touches the cube (it is released),

and the cube was **lifted** (centre above 0.03 m) at some earlier time. Pushing the cube into the zone without lifting it fails (`not_lifted`); carrying it there and holding on fails (`not_released`). Report metrics: `final_goal_distance`, `min_goal_distance`, `max_cube_height`, `lifted`, `grasped` (fixed and moving jaw both touched it at once), `released`.
