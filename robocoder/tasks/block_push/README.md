# block_push

A round pusher moves on a flat table seen from above (x right, y up). A square block slides on the table with friction. Push the block onto the goal square. Gravity is off in this plane, so only the pusher and the block's own friction matter. The pusher can push but cannot pull.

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

## Action
`[vx, vy]` desired pusher velocity in m/s, each clipped to [-0.5, 0.5]. A velocity servo (force limit about 30 N) tracks it, so the pusher follows the command within a few control steps.

## Physics
Pusher: sphere of radius 0.03 m, mass 1 kg. Block: 0.08 m by 0.08 m square, mass 0.5 kg, linear damping 3 N·s/m, yaw damping 0.02 N·m·s/rad. Pusher-block contact friction coefficient 0.2, so an off-centre push rotates the block. Control rate 50 Hz.

## Start
Block centre and goal are random inside a 0.6 m square around the origin, at least 0.3 m apart. The pusher starts within 0.4 m of the origin on each axis and at least 0.15 m from the block. The block starts with a random yaw within ±0.5 rad.

## Success
The block centre is within 0.05 m of the goal centre at any time before t = 15 s. Block yaw does not matter.
