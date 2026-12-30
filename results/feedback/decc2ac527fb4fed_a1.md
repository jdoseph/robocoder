# arm_reach: FAILED (2/3 seeds)

controller sha256 `f7e1dd1c98c7`, isolation `bwrap+audit_hook`, wall time 1.9 s

partial credit 0.67 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | FAIL | safety_workspace | 0.14 | final_distance=0.799, min_distance=0.799, final_speed=2.21 |
| 1 | pass | - | 1.26 | final_distance=0.00686, min_distance=0.00042, final_speed=0.00328, time_to_success=1.26 |
| 2 | pass | - | 1.40 | final_distance=0.00977, min_distance=0.00117, final_speed=0.00415, time_to_success=1.4 |

## Seed 0
ee measured pose at (0.888, 0.000, 0.109) m left the workspace box at t=0.14 s (at t=0.14 s)

First failure: step 7, t=0.14 s, safety_workspace. State then: ee[0]=0.8881, ee[1]=0.1091, ee_vel[0]=0.4866, ee_vel[1]=-2.157, q[0]=0.0257, q[1]=0.2172, qd[0]=-0.4307, qd[1]=-4.57, target[0]=0.182, target[1]=-0.2638; last command [7.582, -0.7773].
Signals (min / max / final):
- ee[0]: 0.7926 / 0.8881 / 0.8881
- ee[1]: 0.1091 / 0.312 / 0.1091
- ee_vel[0]: 0 / 0.8848 / 0.4866
- ee_vel[1]: -2.157 / 0 / -2.157
- q[0]: 0.0257 / 0.0822 / 0.0257
- q[1]: 0.2172 / 0.6619 / 0.2172
- qd[0]: -0.4974 / 0 / -0.4307
- qd[1]: -4.57 / 0 / -4.57
- target[0]: 0.182 / 0.182 / 0.182
- target[1]: -0.2638 / -0.2638 / -0.2638
- u[0]: -7.008 / 7.582 / 7.582
- u[1]: -3.935 / -0.7773 / -0.7773
Actuator clipping (steps at the -15..15 limit): u[0] 0.0% (0/8), u[1] 0.0% (0/8).

Safety envelope: 0 of 7 steps clamped; TRIPPED: safety_workspace. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: failure at step 7 (t=0.14 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/frame_0001.png, feedback/seed_0/frame_0003.png, feedback/seed_0/frame_0004.png, feedback/seed_0/frame_0006.png, feedback/seed_0/event_failure_0007.png

## Seed 1
end effector held on target from t=0.76 s to t=1.26 s

Signals (min / max / final):
- ee[0]: 0.2271 / 0.6894 / 0.2273
- ee[1]: 0.2857 / 0.4033 / 0.2859
- ee_vel[0]: -1.622 / 0.0023 / 0.0023
- ee_vel[1]: -0.3735 / 0.5186 / 0.0023
- q[0]: -0.0136 / 0.0094 / -0.0136
- q[1]: 1.07 / 2.335 / 2.334
- qd[0]: -0.098 / 0.0515 / 0.0003
- qd[1]: -0.0082 / 4.133 / -0.0082
- target[0]: 0.2321 / 0.2321 / 0.2321
- target[1]: 0.2908 / 0.2908 / 0.2908
- u[0]: 4.485 / 14.14 / 5.307
- u[1]: -1.075 / 4.647 / -1.075
Actuator clipping (steps at the -15..15 limit): u[0] 0.0% (0/63), u[1] 0.0% (0/63).

Safety envelope: 0 of 63 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/frame_0013.png, feedback/seed_1/frame_0025.png, feedback/seed_1/frame_0038.png, feedback/seed_1/frame_0050.png, feedback/seed_1/frame_0063.png

## Seed 2
end effector held on target from t=0.90 s to t=1.40 s

Signals (min / max / final):
- ee[0]: 0.4754 / 0.8445 / 0.4758
- ee[1]: -0.5198 / 0.133 / -0.5197
- ee_vel[0]: -1.055 / 0.1862 / 0.0039
- ee_vel[1]: -2.296 / 0.0015 / 0.0015
- q[0]: -1.418 / -0.143 / -1.417
- q[1]: 0.6754 / 1.354 / 1.353
- qd[0]: -3.761 / 0.0077 / 0.0077
- qd[1]: -0.367 / 2 / -0.0053
- target[0]: 0.4844 / 0.4844 / 0.4844
- target[1]: -0.5152 / -0.5152 / -0.5152
- u[0]: -15 / 9.498 / 2.558
- u[1]: -4.285 / 4.07 / 1.565
Actuator clipping (steps at the -15..15 limit): u[0] 1.4% (1/70), u[1] 0.0% (0/70).

Safety envelope: 0 of 70 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_limit at step 0 (t=0.00 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/event_first_limit_0000.png, feedback/seed_2/frame_0014.png, feedback/seed_2/frame_0028.png, feedback/seed_2/frame_0042.png, feedback/seed_2/frame_0056.png, feedback/seed_2/frame_0070.png
