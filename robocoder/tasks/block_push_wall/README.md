# block_push_wall

A round pusher moves on a flat table seen from above (x right, y up). A square block slides on the table with friction. A fixed wall stands across the middle of the table, so the block cannot be pushed straight to the goal: it has to be pushed through the gap in the wall (or around a wall end). Push the block onto the goal square. Gravity is off in this plane, so only the pusher, the wall and the block's own friction matter. The pusher can push but cannot pull.

## Observation (`obs` dict)
| key | unit | meaning |
|---|---|---|
| `pusher` | m | `[x, y]` pusher centre |
| `pusher_vel` | m/s | `[vx, vy]` pusher velocity |
| `block` | m | `[x, y]` block centre |
| `block_yaw` | rad | block rotation, counter-clockwise positive |
| `block_vel` | m/s | `[vx, vy]` block velocity |
| `block_yaw_rate` | rad/s | block yaw rate |
| `goal` | m | `[x, y]` goal centre |
| `wall_upper` | m | `[cx, cy, half_x, half_y]` centre and half sizes of the upper wall segment (an axis-aligned rectangle) |
| `wall_lower` | m | `[cx, cy, half_x, half_y]` same for the lower wall segment |

`block_yaw` and `block_yaw_rate` are scalars; every other value is a list of floats. The wall never moves, so `wall_upper` and `wall_lower` are constant within an episode.

## Action
`[vx, vy]` desired pusher velocity in m/s, each clipped to [-0.5, 0.5]. A velocity servo (gain 30 N per m/s of velocity error, no separate force cap) tracks it, so the pusher follows the command within a few control steps.

## Physics
Pusher: sphere of radius 0.03 m, mass 1 kg. Block: 0.08 m by 0.08 m square, mass 0.5 kg, linear damping 3 N·s/m, yaw damping 0.02 N·m·s/rad. Contact friction coefficient 0.2 for pusher-block, block-wall and pusher-wall contacts, so an off-centre push rotates the block. Control rate 50 Hz.

Wall: two solid, immovable rectangles, both centred on x = 0 with `half_x` = 0.03 m and `half_y` = 0.25 m (each is 0.06 m wide in x and 0.50 m long in y). The pusher and the block both collide with them. They are separated by a gap along the line x = 0:
- the gap is centred at `gap_y = ((wall_upper.cy - wall_upper.half_y) + (wall_lower.cy + wall_lower.half_y)) / 2`,
- its width (clear opening in y) is `(wall_upper.cy - wall_upper.half_y) - (wall_lower.cy + wall_lower.half_y)`.

Beyond the wall's outer ends (|y| of about 0.5 m or more) there is open table, so the block can also be pushed around an end instead of through the gap. The table has no edges that stop the block or the pusher.

## Start
The block starts on one side of the wall and the goal on the other; which side is chosen at random with equal probability. The block centre starts at |x| uniform in [0.25, 0.50] (on the starting side) and y uniform in [-0.30, 0.30]. The goal centre has |x| uniform in [0.25, 0.50] on the opposite side and y uniform in [-0.30, 0.30]. The block starts with a random yaw within ±0.5 rad.

The gap centre `gap_y` is uniform in [-0.10, 0.10] m and the gap width is uniform in [0.15, 0.19] m. The pusher starts at |x| uniform in [0.12, 0.50] (either side of the wall) and y uniform in [-0.40, 0.40], at least 0.15 m from the block centre. The block and the pusher never start touching the wall.

## Success
The block centre is within 0.05 m of the goal centre at any time before t = 20 s. Block yaw does not matter. Failure: the time limit of 20 s passes without that happening (`timeout`). There are no other failure conditions and no other rules.

## Held-out evaluation
Held-out seeds randomize the pusher and block masses (±10 %), friction (±20 %), damping (±20 %), servo gain (±10 %), add sensor noise to the observation your controller receives (up to 0.001 m / rad on positions and angles, 0.01 m/s / rad/s on velocities) and delay the action by 0 or 1 control steps. The grader always uses the true, noise-free state.
