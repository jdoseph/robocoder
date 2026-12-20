# so101_stack

The same simulated SO-101 arm as `so101_reach` and `so101_pick_place` (MuJoCo Menagerie `robotstudio_so101`, six STS3215 position servos, standing at the origin, x forward, y left, z up, metres) stands on a flat table (the floor, z = 0). Two 2.5 cm cubes rest freely on the table on opposite sides of the arm: a 20 g red cube (`cube_a`) and a 35 g blue base cube (`cube_b`). Pick `cube_a` up with the gripper, lift it clear, stack it stably on top of `cube_b`, and release without knocking `cube_b` over or touching either cube. The model and meshes are shared with `so101_reach`, unmodified.

## Joints, normalization, action
Identical to `so101_reach` and `so101_pick_place`: order `shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper`; arm joints -100..100 over the MJCF range, gripper 0..100 (0 = closed end, 100 = fully open); LeRobot keys `"<name>.pos"`. The action is six normalized joint position targets. Control rate 50 Hz, physics step 5 ms. Simulation only; nothing here was validated on a physical arm.

## Observation (`obs` dict)
| key | unit | meaning |
|---|---|---|
| `q`, `q_rad`, `qd`, `state` | as in `so101_reach` | joint positions (normalized / rad), joint velocities (rad/s), LeRobot-style dict |
| `ee` | m | `[x, y, z]` of the `gripperframe` site, the tip of the fixed jaw, in the base frame |
| `cube_a` | m | red cube centre; 0.0125 on the table, ~0.0375 when stacked squarely on `cube_b` |
| `cube_a_quat` | | red cube orientation, `w x y z` |
| `cube_a_vel` | m/s | red cube linear velocity |
| `cube_a_contacts` | count | `[fixed jaw/gripper body, moving jaw, any other robot part]` contact points touching `cube_a` |
| `cube_b` | m | blue base cube centre; 0.0125 when resting flat on the table |
| `cube_b_quat` | | blue base cube orientation, `w x y z` |
| `cube_b_vel` | m/s | blue base cube linear velocity |
| `cube_b_contacts` | count | `[fixed jaw/gripper body, moving jaw, any other robot part]` contact points touching `cube_b` |
| `cube_ab_contact` | count | contact points directly between `cube_a` and `cube_b` |

There is **no end-effector Jacobian or inverse kinematics** in the observation. The sandboxed controller has no access to the MuJoCo model; you may implement MuJoCo-free forward kinematics/IK using only `obs`.

## Physics
Gripper collision geoms are Menagerie's (friction 1, condim 6). Both cubes are 2.5 cm boxes (`friction="1.2 0.01 0.001"`, `condim="4"`), `cube_a` 20 g, `cube_b` 35 g, both free bodies with gravity on and no welds or adhesion. Because `cube_b` is free on the table, slamming into it or releasing asymmetrically will slide or tip the stack. Held-out seeds apply domain randomization (`randomize.toml`: mass, friction, damping, actuator gain, sensor noise on `q`/`q_rad`/`state`/`qd`, and 0-1 step action latency); visible seeds run nominal physics.

## Safety envelope (sim)
Same `safety.toml` limits as `so101_pick_place`: targets clamped to the joint ranges (`[-100..100]` arm, `[0..100]` gripper), at most 15 normalized units from the measured position per step, measured joint speed above 5.0 rad/s trips, 50 consecutive clamped steps trips, 0.5 s step watchdog.

## Start
Arm joints start near the range centre (+/-5% of range), at rest, gripper half open, actuators already holding that pose. `cube_a` and `cube_b` are placed on opposite sides at radius 0.17-0.23 m from the shoulder axis (at least 0.10 m apart), each with random yaw in [-0.3, 0.3] rad.

## Success (all must hold)
Within t = 18 s there is a 0.5 s interval in which, continuously:
- `cube_b` is resting flat on the table (`|cube_b[2] - 0.0125| < 0.004` m) and settled (`||cube_b_vel|| < 0.02` m/s),
- `cube_a` is horizontally aligned over `cube_b` (`hypot(cube_a[:2] - cube_b[:2]) < 0.015` m),
- `cube_a` is resting on top of `cube_b` (`|cube_a[2] - (cube_b[2] + 0.025)| < 0.004` m) with direct cube-to-cube contact (`cube_ab_contact > 0`),
- `cube_a` moves slower than 0.02 m/s,
- no part of the robot touches `cube_a` or `cube_b` (released),

and `cube_a` was **lifted** (`cube_a[2] > 0.045` m while grasped by both jaws and at least 0.03 m horizontally from `cube_b`) at some earlier time. Stacking without a valid lift fails (`not_lifted`); holding on fails (`not_released`). Report metrics: `final_xy_distance`, `min_xy_distance`, `final_cube_a_z`, `final_cube_b_z`, `max_cube_a_height`, `lifted`, `grasped`, `cube_ab_contact`, `released`.
