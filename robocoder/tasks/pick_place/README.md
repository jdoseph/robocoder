# pick_place

A gantry gripper hangs above a table, seen from the side (x right, z up). Pick up the box, carry it over a low wall, and set it down on the green pad. The wall stands at x = 0 and is 0.10 m tall, so pushing the box along the table cannot work.

## Observation (`obs` dict)
| key | unit | meaning |
|---|---|---|
| `gripper` | m | `[x, z]` of the finger centres; z is 0.04 when the fingertips touch the table |
| `gripper_vel` | m/s | `[vx, vz]` |
| `finger_close` | m | how far each finger has moved inward, 0 (open) to 0.04 |
| `gap` | m | distance between the inner finger faces, 0.13 open, 0.05 fully closed on nothing |
| `box` | m | `[x, z]` of the box centre; z is 0.03 when it rests on the table |
| `box_vel` | m/s | `[vx, vz]` |
| `pad_x` | m | x of the pad centre |

## Action
`[x_target, z_target, close_target]`, each clipped to [-1, 1] and then to the actuator range: x in [-0.85, 0.85] m, z in [0.04, 0.6] m, close in [0, 0.04] m. These are position targets for stiff position servos (kp 2000 for the gantry, 1000 for the fingers). The gantry force limit is 100 N, so a distant target makes the gripper accelerate hard. Move the target in small steps to avoid throwing the box. Both fingers get the same close target.

## Physics
Box: 0.06 m cube, mass 0.2 kg, friction 1.5. The box is 0.06 m wide and the fingers open to a 0.13 m clearance, so there is about 0.035 m of slack per side before they touch it. Finger grip force is limited to 30 N each. Gravity acts on the box but the gantry compensates its own weight. The wall is 0.10 m high and the fingertips hang 0.04 m below the finger centre z, so keep the gripper z above about 0.2 m when the box is held and crossing x = 0. Control rate 50 Hz.

## Start
The box rests on the table at x in [-0.65, -0.35] m. The pad centre is at x in [0.35, 0.65] m. The gripper starts at z = 0.3 m, x in [-0.2, 0.2] m, fingers open.

## Success
All of these hold continuously for 0.5 s, before t = 20 s:
- box centre within 0.03 m of the pad centre in x
- box resting on the table (centre z below 0.035 m) and slower than 0.02 m/s
- `gap` above 0.062 m, so the gripper has let go
