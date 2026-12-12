# arm_reach

A planar 2-link arm hangs in a vertical plane (x right, z up) with gravity on. Move the end effector onto a target point and hold it still.

## Observation (`obs` dict, all lists of floats)
| key | unit | meaning |
|---|---|---|
| `q` | rad | `[shoulder, elbow]` joint angles. Counter-clockwise (seen with x right, z up) is positive. Shoulder angle is measured from the +x axis; elbow angle is relative to link 1 and limited to ±2.6 rad. |
| `qd` | rad/s | joint velocities |
| `ee` | m | `[x, z]` end-effector position, origin at the shoulder |
| `ee_vel` | m/s | `[vx, vz]` end-effector velocity |
| `target` | m | `[x, z]` target position, same frame as `ee` |

## Action
`[shoulder_torque, elbow_torque]` in N·m, each clipped to [-15, 15].

## Physics
Shoulder at the origin. Link 1: length 0.5 m, mass 1.0 kg. Link 2: length 0.4 m, mass 0.8 kg. Both are uniform rods (centre of mass at mid-length). The end effector is the tip of link 2. Gravity 9.81 m/s² acts in -z. Each joint has damping 0.5 N·m·s/rad. Control rate 50 Hz.

## Start
Random initial joint angles near the pose (0, 0.8 rad), at rest. The target is a random reachable point 0.3 to 0.8 m from the shoulder, within ±1 rad of the +x axis.

## Success
The end effector must stay within 0.02 m of the target and move slower than 0.05 m/s for 0.5 s continuously, at some point before t = 5 s.
