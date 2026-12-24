# so101_stack_three

The same simulated SO-101 arm as `so101_reach`, `so101_pick_place` and `so101_stack` (MuJoCo Menagerie `robotstudio_so101`, six STS3215 position servos, standing at the origin, x forward, y left, z up, metres) stands on a flat table (the floor, z = 0). Three 2.5 cm cubes rest freely on the table: red `cube_a` (20 g), green `cube_b` (25 g) and blue `cube_c` (35 g). Build a tower: `cube_b` on `cube_c`, then `cube_a` on `cube_b`, and let go. The model and meshes are shared with `so101_reach`, unmodified.

It is harder than `so101_stack`: two picks and two places in one episode, the second place is on a loose two-cube tower, and at the third level the arm is near the top of its reach. With the gripper pointing straight down, the tip only gets to about 8-9 cm above the table (lower when stretched out).

## Joints, normalization, action
Identical to the other `so101_*` tasks: order `shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper`; arm joints -100..100 over the MJCF range, gripper 0..100 (0 = closed end, 100 = fully open); LeRobot keys `"<name>.pos"`. The action is six normalized joint position targets. Control rate 50 Hz, physics step 5 ms. Simulation only; nothing here was validated on a physical arm.

## Observation (`obs` dict)
| key | unit | meaning |
|---|---|---|
| `q`, `q_rad`, `qd`, `state` | as in `so101_reach` | joint positions (normalized / rad), joint velocities (rad/s), LeRobot-style dict |
| `ee` | m | `[x, y, z]` of the `gripperframe` site, the tip of the fixed jaw, in the base frame |
| `cube_a`, `cube_b`, `cube_c` | m | cube centres; z is 0.0125 on the table, ~0.0375 on the second level, ~0.0625 on the third |
| `cube_a_quat`, `cube_b_quat`, `cube_c_quat` | | cube orientations, `w x y z` |
| `cube_a_vel`, `cube_b_vel`, `cube_c_vel` | m/s | cube linear velocities |
| `cube_a_contacts`, `cube_b_contacts`, `cube_c_contacts` | count | `[fixed jaw/gripper body, moving jaw, any other robot part]` contact points touching that cube |
| `cube_ab_contact`, `cube_bc_contact` | count | contact points between `cube_a` and `cube_b`, and between `cube_b` and `cube_c` |

There is **no end-effector Jacobian or inverse kinematics** in the observation. The sandboxed controller has no access to the MuJoCo model; you may implement MuJoCo-free forward kinematics/IK using only `obs`.

## Physics
Gripper collision geoms are Menagerie's (friction 1, condim 6). The cubes are free bodies (`friction="1.2 0.01 0.001"`, `condim="4"`) with gravity on and no welds or adhesion, so a bump or a snappy release knocks the tower over. Held-out seeds apply domain randomization (`randomize.toml`: mass, friction, damping, actuator gain, sensor noise on `q`/`q_rad`/`state`/`qd`, and 0-1 step action latency); visible seeds run nominal physics.

## Safety envelope (sim)
Same `safety.toml` limits as `so101_stack`: targets clamped to the joint ranges (`[-100..100]` arm, `[0..100]` gripper), at most 15 normalized units from the measured position per step, measured joint speed above 5.0 rad/s trips, 50 consecutive clamped steps trips, 0.5 s step watchdog.

## Start
Arm joints start near the range centre (+/-5% of range), at rest, gripper half open, actuators already holding that pose. The cubes are 0.17-0.22 m from the shoulder axis: `cube_c` roughly straight ahead (within 0.1 rad), `cube_a` and `cube_b` on opposite sides at 0.55-0.85 rad, all centres more than 0.07 m apart, each with random yaw in [-0.3, 0.3] rad.

## Success (all must hold)
Within t = 30 s there is a 0.5 s interval in which, continuously:
- `cube_c` rests flat on the table (`|cube_c[2] - 0.0125| < 0.004` m),
- `cube_b` rests on `cube_c`: `|cube_b[2] - (cube_c[2] + 0.025)| < 0.004` m, `hypot(cube_b[:2] - cube_c[:2]) < 0.012` m and `cube_bc_contact > 0`,
- `cube_a` rests on `cube_b`: `|cube_a[2] - (cube_b[2] + 0.025)| < 0.004` m, `hypot(cube_a[:2] - cube_b[:2]) < 0.012` m and `cube_ab_contact > 0`,
- every cube moves slower than 0.02 m/s,
- no part of the robot touches any cube (released),

and `cube_a` and `cube_b` were each **lifted** at some earlier time: centre above 0.045 m while touched by both jaws, at least 0.03 m horizontally from the cube it goes on (`cube_b` for `cube_a`, `cube_c` for `cube_b`).

Failure reasons at the time limit: `not_lifted` (the tower stands but a cube was never lifted), `not_released` (the robot still touches a cube), `timeout` (anything else). Report metrics: `final_xy_ab`, `final_xy_bc`, `final_cube_a_z`, `final_cube_b_z`, `final_cube_c_z`, `lifted_a`, `lifted_b`, `released`.

## Partial credit
A failed episode scores from its final state: up to 0.5 for bringing `cube_b` onto `cube_c`, then up to 0.5 for bringing `cube_a` onto `cube_b`, each through approach, grasp, lift, carry, place, release (for `cube_a` the release step also covers settling and the 0.5 s hold). The second half only counts while a validly lifted `cube_b` stands on `cube_c`, so knocking the tower over loses the credit. A cube put in place without a valid lift keeps only its grasp credit. Only a passed episode scores 1.0.
