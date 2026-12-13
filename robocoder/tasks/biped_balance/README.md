# biped_balance

A planar biped (torso, two legs with hip, knee and ankle joints) stands on a floor and must stay up for 8 s. Motion is confined to the x-z plane: x points forward, z up, and positive angles about the y axis lean or swing toward +x (a positive `torso_pitch` is a forward lean). At t = 2 s and t = 5 s the harness pushes the torso horizontally for 0.1 s. Each push has a random sign and a force between 60 and 64 N, which is about 6 N·s of impulse. Holding the standing pose without feedback falls over.

## Observation (`obs` dict)
| key | unit | meaning |
|---|---|---|
| `torso_height` | m | height of the hip joint line above the floor, 0.65 at the start |
| `torso_pitch` | rad | torso angle, positive leans forward |
| `torso_pitch_rate` | rad/s | its rate |
| `torso_vel` | m/s | `[vx, vz]` of the torso frame |
| `q` | rad | `[hip_l, knee_l, ankle_l, hip_r, knee_r, ankle_r]` joint angles; hip is relative to the torso, knee to the thigh, ankle to the shin |
| `qd` | rad/s | joint velocities, same order |
| `foot_contact` | 0/1 | `[left, right]` foot touching the floor |
| `body_contact` | 0/1 | 1 if anything other than a foot touches the floor |

Knee angle is 0 for a straight leg and positive when the shin swings backward. Joint ranges: hip ±1.2, knee 0 to 2.4, ankle ±0.8 rad.

## Action
Six joint position targets in rad, in the same order as `q`, clipped to [-2.5, 2.5] and then to each joint's range. They drive position servos with kp 200 N·m/rad, kv 10 N·m·s/rad and a 100 N·m torque limit. An all-zero action holds the straight standing pose.

## Physics
Total mass about 10.6 kg (torso 5.5, each leg 2.9). Thigh 0.3 m, shin 0.3 m to the ankle, feet 0.30 m long and 0.04 m thick, centred under the ankle. Floor friction 1.2. Control rate 50 Hz, physics step 2 ms.

## Start
The biped stands with straight legs and the sole just touching the floor. The only randomness is the push direction and size.

## Success
For the whole 8 s: `torso_height` stays above 0.5 m, `|torso_pitch|` stays below 0.5 rad, `|torso_pitch_rate|` stays below 6.0 rad/s, and no part other than a foot touches the floor. The episode ends as soon as one of these is broken.
