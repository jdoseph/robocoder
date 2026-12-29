# so101_drawer

The same simulated SO-101 arm as in the other `so101_*` tasks (MuJoCo Menagerie `robotstudio_so101`, six STS3215 position servos, standing at the origin, x forward, y left, z up, metres) stands on a flat table (the floor, z = 0). A brown cabinet with one drawer is fixed to the table. A red 2.5 cm cube (20 g) lies on the table on the other side. Pull the drawer open by its blue handle, pick up the cube, put it in the drawer, push the drawer shut and let go of everything. The model and meshes are shared with `so101_reach`, unmodified; only the solver may take up to 100 iterations instead of 10.

It is harder than the stacking tasks: four different jobs must work one after the other, and an error in one ruins the next. The handle is held by friction and must be pulled along the line the drawer moves on, which is turned by a random angle. The cabinet has a roof, so the cube only gets in through an open drawer. The jaws must open between the drawer's walls without pushing them.

## Joints, normalization, action
Identical to the other `so101_*` tasks: order `shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper`; arm joints -100..100 over the MJCF range, gripper 0..100 (0 = closed end, 100 = fully open); LeRobot keys `"<name>.pos"`. The action is six normalized joint position targets. Control rate 50 Hz, physics step 5 ms. Simulation only; nothing here was validated on a physical arm.

## Observation (`obs` dict)
| key | unit | meaning |
|---|---|---|
| `q`, `q_rad`, `qd`, `state` | as in `so101_reach` | joint positions (normalized / rad), joint velocities (rad/s), LeRobot-style dict |
| `ee` | m | `[x, y, z]` of the `gripperframe` site, between the jaw tips, in the base frame |
| `cube`, `cube_quat`, `cube_vel` | m, `w x y z`, m/s | centre (z = 0.0125 on the table), orientation, linear velocity |
| `cabinet`, `cabinet_quat` | m, `w x y z` | the cabinet's reference point on the table (the middle of the shut drawer), orientation (a yaw only); the drawer opens along the cabinet's +x |
| `drawer_open`, `drawer_vel` | m, m/s | how far the drawer is out (0 = shut, stops at 0.07) and its speed along +x |
| `handle` | m | centre of the handle; it moves with the drawer |
| `cube_contacts`, `drawer_contacts`, `cabinet_contacts` | count | `[fixed jaw/gripper body, moving jaw, any other robot part]` contact points touching that object (the handle belongs to the drawer) |

There is **no end-effector Jacobian or inverse kinematics** in the observation. The sandboxed controller has no access to the MuJoCo model; you may implement MuJoCo-free forward kinematics/IK using only `obs`.

## Sizes (cabinet frame: x = the way the drawer opens, y across, z up from the table)
- Cabinet: x from -0.042 to 0.032, y within 0.044, top at z = 0.038. The roof leaves 3 mm above a cube in the drawer.
- Drawer: its middle is at x = `drawer_open`. Inside it is 6.4 cm along x and 6.2 cm across, walls up to z = 0.024, floor at z = 0.004. The front is 8.8 cm wide and as high as the cabinet.
- Handle: an upright fin on the front, 2 cm long in x (0.042 to 0.062 when shut), 1 cm thick in y, z from 0.004 to 0.036. Pinch it across y.

## Physics
Gripper collision geoms are Menagerie's (friction 1, condim 6). The cube is a free body with gravity on and no welds or adhesion. The drawer weighs 90 g and slides with 0.3 N of dry friction, so it stays where it is left. The cabinet cannot be moved. Held-out seeds apply domain randomization (`randomize.toml`: mass, friction, damping, actuator gain, sensor noise on `q`/`q_rad`/`state`/`qd`, and 0-1 step action latency); visible seeds run nominal physics.

## Safety envelope (sim)
`safety.toml` (mode `clamp`), the same as in the other `so101_*` tasks: joint targets are clipped to the MJCF range, each step's target may be at most 15 normalized units from the measured position, and a measured joint speed above 5.0 rad/s trips the episode (fail).

## Start
The arm starts near mid-range (each joint within +-5% of its range), gripper half open, actuators already holding that pose. The drawer is shut. Seen from the shoulder axis (x = 0.0388, y = 0), the cabinet is 0.255-0.275 m away at 0.25-0.5 rad to one side, and its drawer opens towards the shoulder axis, turned up to 0.3 rad off. The cube is 0.17-0.22 m away at 0.35-0.75 rad to the other side, with a random yaw in [-45, 45] degrees.

## Success (all must hold)
Within t = 30 s there is a 0.5 s interval in which, continuously:
- the cube lies flat in the drawer: any of its faces up, tilt cosine above 0.98, `|cube[2] - 0.0165| < 0.0025` m and its centre is less than 0.02 m from the drawer's middle along x and along y,
- the drawer is shut: `|drawer_open| < 0.004` m,
- cube and drawer move slower than 0.02 m/s,
- no part of the robot touches the cube, the drawer or the cabinet (released),

and the cube was **lifted** at some earlier time: centre above 0.045 m while touched by both jaws, at least 0.06 m horizontally from the drawer's middle.

Failure reasons at the time limit: `not_lifted` (the cube is shut in the drawer but was never lifted), `not_closed` (the cube is in the drawer, the drawer is open), `not_released` (the robot still touches something), `timeout` (anything else). Report metrics: `drawer_open`, `in_drawer`, `lifted`, `released`.

## Partial credit
A failed episode scores from its final state, in seven equal stages: open, approach, grasp, lift, carry, close, release (the last also covers settling and the 0.5 s hold). While the cube is outside the drawer, the open stage counts only as far as the drawer is open at the end. A cube in the drawer without a valid lift earns at most two stages. Only a passed episode scores 1.0.
