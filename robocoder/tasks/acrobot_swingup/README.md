# acrobot_swingup

An acrobot: two rigid links hang from a fixed pivot in a vertical plane (x right, z up, pivot at the origin, gravity in -z). The **shoulder** joint (pivot to link 1) has no motor. Only the **elbow** joint (link 1 to link 2) is driven. Swing the free end of link 2 (the tip) up above a height line and keep it there. The links do not collide with anything, including each other.

## Observation (`obs` dict, all lists of floats)
| key | unit | meaning |
|---|---|---|
| `q` | rad | `[q1, q2]`. `q1` is the shoulder angle of link 1 measured from straight down; `q2` is the elbow angle of link 2 relative to link 1. Both are positive toward +x (so the absolute angle of link 2 from straight down is `q1 + q2`). `q = [0, 0]` is hanging straight down; `q1 = pi, q2 = 0` is balanced straight up. Angles are raw joint angles: they are not wrapped, and `q1` can exceed ±pi if the arm swings over the top. |
| `qd` | rad/s | `[q1_dot, q2_dot]` joint velocities |
| `tip` | m | `[x, z]` of the tip, origin at the pivot: `x = sin(q1) + sin(q1+q2)`, `z = -cos(q1) - cos(q1+q2)`. Hanging down is `z = -2`, straight up is `z = +2`. |
| `tip_vel` | m/s | `[vx, vz]` tip velocity |

## Action
`[elbow_torque]`: one number, the torque in N·m applied by link 1 on link 2 at the elbow (positive pushes link 2 toward +x relative to link 1). Clipped to [-8, 8]. The shoulder has no actuator.

## Physics
Both links are uniform rods of length 1.0 m and mass 1.0 kg (centre of mass at mid-length, moment of inertia 1/12 kg·m² about it), gravity 9.81 m/s². Each joint has viscous damping 0.01 N·m·s/rad and no joint limits. Simulation timestep 5 ms (RK4); control rate 50 Hz, torque held constant between control steps. The shoulder is passive and the elbow torque is limited, so the arm cannot be lifted to the top directly; it has to gather energy over several swings.

## Start
At t = 0 the arm hangs near straight down: `q1` and `q2` are each drawn uniformly from [-0.1, 0.1] rad, and both joint velocities are zero.

## Success
The tip height `z` (obs `tip[1]`) must be **at least 1.6 m** for **1.0 s continuously**, at some time before the time limit of **40 s**. In terms of the 50 Hz samples: a run of consecutive samples, all with `z >= 1.6`, whose first and last sample times are at least 1.0 s apart (51 samples). Any sample with `z < 1.6` restarts the run. The episode ends as soon as the hold is complete.

The sample at t = 40 s itself still counts. If no such hold is completed by then the episode fails (reason `timeout`). There are no other failure conditions: the arm may swing, spin or fall freely, and there is no limit on speed or joint angle.

## Held-out evaluation
Held-out seeds randomize link masses (±5 %), friction (±20 %), joint damping (±20 %), motor gain (±5 %), add sensor noise to the observation your controller receives (standard deviation up to 0.001 rad / 0.001 m on `q` and `tip`, and up to 0.01 rad/s / 0.01 m/s on `qd` and `tip_vel`), and delay the action by 0 or 1 control steps. The grader always uses the true, noise-free state.

Wall-clock budget: each episode has a real-time limit of max(30 s, 1.5 x the task time limit), i.e. 60 s here (2000 steps), so a controller may average roughly 30 ms of wall time per 20 ms control step.
