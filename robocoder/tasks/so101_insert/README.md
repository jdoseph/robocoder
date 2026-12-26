# so101_insert

The same simulated SO-101 arm as `so101_reach`, `so101_pick_place` and `so101_stack` (MuJoCo Menagerie `robotstudio_so101`, six STS3215 position servos, standing at the origin, x forward, y left, z up, metres) stands on a flat table (the floor, z = 0). A red square peg (2 x 2 x 5 cm, 25 g) stands upright on the table. A blue square socket (2 cm high, 3.8 cm wide) is fixed to the table next to it, with a 2.2 cm square hole that goes through to the table. Pick up the peg, put it in the hole so that it stands on the table, and let go. The model and meshes are shared with `so101_reach`, unmodified.

It is harder than the stacking tasks: the hole leaves 1 mm on each side of the peg, and peg and socket are turned by different angles, so the peg only fits after the wrist has turned it to line up with the hole (within about 0.1 rad). A peg that is not lined up stays on top of the socket or falls off it. The peg is tall and narrow and falls over when a jaw hits it.

## Joints, normalization, action
Identical to the other `so101_*` tasks: order `shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper`; arm joints -100..100 over the MJCF range, gripper 0..100 (0 = closed end, 100 = fully open); LeRobot keys `"<name>.pos"`. The action is six normalized joint position targets. Control rate 50 Hz, physics step 5 ms. Simulation only; nothing here was validated on a physical arm.

## Observation (`obs` dict)
| key | unit | meaning |
|---|---|---|
| `q`, `q_rad`, `qd`, `state` | as in `so101_reach` | joint positions (normalized / rad), joint velocities (rad/s), LeRobot-style dict |
| `ee` | m | `[x, y, z]` of the `gripperframe` site, between the jaw tips, in the base frame |
| `peg`, `socket` | m | centres; z is 0.025 for the standing peg and 0.01 for the socket on the table |
| `peg_quat`, `socket_quat` | | orientations, `w x y z`; both are square, so a yaw only matters modulo 90 degrees |
| `peg_vel` | m/s | peg linear velocity |
| `peg_contacts`, `socket_contacts` | count | `[fixed jaw/gripper body, moving jaw, any other robot part]` contact points touching that object |

There is **no end-effector Jacobian or inverse kinematics** in the observation. The sandboxed controller has no access to the MuJoCo model; you may implement MuJoCo-free forward kinematics/IK using only `obs`.

## Physics
Gripper collision geoms are Menagerie's (friction 1, condim 6). The peg (`friction="1.2 0.01 0.001"`) is a free body with gravity on and no welds or adhesion. The socket is smooth (`friction="0.4 0.005 0.0001"`) and cannot be moved. Held-out seeds apply domain randomization (`randomize.toml`: mass, friction, damping, actuator gain, sensor noise on `q`/`q_rad`/`state`/`qd`, and 0-1 step action latency); visible seeds run nominal physics.

## Safety envelope (sim)
`safety.toml` (mode `clamp`), the same as in the other `so101_*` tasks: joint targets are clipped to the MJCF range, each step's target may be at most 15 normalized units from the measured position, and a measured joint speed above 5.0 rad/s trips the episode (fail).

## Start
The arm starts near mid-range (each joint within +-5% of its range), gripper half open, actuators already holding that pose. Peg and socket are 0.17-0.22 m from the shoulder axis on opposite sides of straight ahead: the peg at 0.4-0.8 rad, the socket at 0.1-0.4 rad, more than 0.08 m apart. Each has a random yaw in [-45, 45] degrees, which is every orientation a square can have.

## Success (all must hold)
Within t = 20 s there is a 0.5 s interval in which, continuously:
- the peg stands in the hole: tilt cosine above 0.98, `|peg[2] - 0.025| < 0.003` m and `hypot(peg[:2] - socket[:2]) < 0.003` m,
- the peg moves slower than 0.02 m/s,
- no part of the robot touches the peg or the socket (released),

and the peg was **lifted** at some earlier time: centre above 0.047 m while touched by both jaws, at least 0.04 m horizontally from the socket centre.

Failure reasons at the time limit: `not_lifted` (the peg is in the hole but was never lifted), `not_released` (the robot still touches the peg or the socket), `timeout` (anything else). Report metrics: `final_xy`, `final_peg_z`, `lifted`, `released`.

## Partial credit
A failed episode scores from its final state, in six equal stages: approach, grasp, lift, carry, insert, release (the last also covers settling and the 0.5 s hold). A peg outside the hole that is not held in both jaws earns at most the approach and touch credit. A peg that is in the hole without a valid lift keeps only its grasp credit. Only a passed episode scores 1.0.
