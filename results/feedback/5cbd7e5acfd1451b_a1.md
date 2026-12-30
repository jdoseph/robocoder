# pick_place: PASSED (3/3 seeds)

controller sha256 `1e463d95af3a`, isolation `bwrap+audit_hook`, wall time 3.7 s

partial credit 1.00 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | pass | - | 8.00 | max_box_height=0.248, final_pad_error=2.6e-05, box_travel=0.89, time_to_success=8 |
| 1 | pass | - | 8.68 | max_box_height=0.248, final_pad_error=2.36e-05, box_travel=1.13, time_to_success=8.68 |
| 2 | pass | - | 8.86 | max_box_height=0.248, final_pad_error=2.6e-05, box_travel=1.01, time_to_success=8.86 |

## Seed 0
box rested on the pad with the gripper open from t=7.50 s to t=8.00 s

Signals (min / max / final):
- box[0]: -0.4589 / 0.431 / 0.431
- box[1]: 0.0296 / 0.2781 / 0.0297
- box_vel[0]: -0.0034 / 0.5111 / -0
- box_vel[1]: -0.2869 / 0.3222 / 0
- finger_close: -0.0006 / 0.0358 / -0
- gap: 0.0585 / 0.1313 / 0.13
- gripper[0]: -0.4589 / 0.431 / 0.431
- gripper[1]: 0.0448 / 0.3 / 0.0643
- gripper_vel[0]: -0.6367 / 0.4885 / -0
- gripper_vel[1]: -0.3497 / 0.3259 / 0.0005
- pad_x: 0.4309 / 0.4309 / 0.4309
- u[0]: -0.4589 / 0.431 / 0.431
- u[1]: 0.0447 / 0.3 / 0.0643
- u[2]: 0 / 0.04 / 0
Actuator clipping (steps at the -1..1 limit): u[0] 0.0% (0/400), u[1] 0.0% (0/400), u[2] 0.0% (0/400).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/frame_0080.png, feedback/seed_0/frame_0160.png, feedback/seed_0/frame_0240.png, feedback/seed_0/frame_0320.png, feedback/seed_0/frame_0400.png

## Seed 1
box rested on the pad with the gripper open from t=8.18 s to t=8.68 s

Signals (min / max / final):
- box[0]: -0.4965 / 0.6352 / 0.6352
- box[1]: 0.0296 / 0.2781 / 0.0297
- box_vel[0]: -0.0034 / 0.5111 / 0
- box_vel[1]: -0.2869 / 0.3222 / 0
- finger_close: -0.0006 / 0.0358 / -0
- gap: 0.0585 / 0.1313 / 0.13
- gripper[0]: -0.4965 / 0.6352 / 0.6352
- gripper[1]: 0.0448 / 0.3 / 0.0663
- gripper_vel[0]: -0.7158 / 0.4885 / -0
- gripper_vel[1]: -0.3497 / 0.3259 / 0.0004
- pad_x: 0.6351 / 0.6351 / 0.6351
- u[0]: -0.4965 / 0.6352 / 0.6352
- u[1]: 0.0447 / 0.3 / 0.0663
- u[2]: 0 / 0.04 / 0
Actuator clipping (steps at the -1..1 limit): u[0] 0.0% (0/434), u[1] 0.0% (0/434), u[2] 0.0% (0/434).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/frame_0087.png, feedback/seed_1/frame_0174.png, feedback/seed_1/frame_0260.png, feedback/seed_1/frame_0347.png, feedback/seed_1/frame_0434.png

## Seed 2
box rested on the pad with the gripper open from t=8.36 s to t=8.86 s

Signals (min / max / final):
- box[0]: -0.5715 / 0.4396 / 0.4396
- box[1]: 0.0296 / 0.2781 / 0.0297
- box_vel[0]: -0.0032 / 0.5111 / 0
- box_vel[1]: -0.2869 / 0.3222 / 0
- finger_close: -0.0006 / 0.0358 / -0
- gap: 0.0585 / 0.1313 / 0.13
- gripper[0]: -0.5715 / 0.4396 / 0.4396
- gripper[1]: 0.0448 / 0.3 / 0.0653
- gripper_vel[0]: -0.7765 / 0.4885 / -0
- gripper_vel[1]: -0.3497 / 0.3259 / 0.0005
- pad_x: 0.4395 / 0.4395 / 0.4395
- u[0]: -0.5715 / 0.4396 / 0.4396
- u[1]: 0.0447 / 0.3 / 0.0653
- u[2]: 0 / 0.04 / 0
Actuator clipping (steps at the -1..1 limit): u[0] 0.0% (0/443), u[1] 0.0% (0/443), u[2] 0.0% (0/443).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/frame_0089.png, feedback/seed_2/frame_0177.png, feedback/seed_2/frame_0266.png, feedback/seed_2/frame_0354.png, feedback/seed_2/frame_0443.png
