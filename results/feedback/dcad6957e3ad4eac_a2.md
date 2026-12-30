# acrobot_swingup: FAILED (2/3 seeds)

controller sha256 `fe0f4d9ed4af`, isolation `bwrap+audit_hook`, wall time 83.3 s

partial credit 0.99 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | pass | - | 28.84 | max_tip_height=2, final_tip_height=1.99, longest_hold=1, time_to_success=28.8 |
| 1 | pass | - | 19.70 | max_tip_height=2, final_tip_height=2, longest_hold=1, time_to_success=19.7 |
| 2 | FAIL | timeout | 40.00 | max_tip_height=2, final_tip_height=1.26, longest_hold=0.94 |

## Seed 0
tip stayed above 1.6 m for 1 s (done at t=28.84 s)

Signals (min / max / final):
- q[0]: -21.98 / 9.046 / -21.98
- q[1]: -14.62 / 2.732 / -12.45
- qd[0]: -10.54 / 8.117 / -0.0531
- qd[1]: -22.88 / 16.52 / -0.1741
- tip[0]: -1.765 / 1.988 / -0.1298
- tip[1]: -2 / 1.998 / 1.993
- tip_vel[0]: -13.55 / 8.595 / 0.2785
- tip_vel[1]: -13.97 / 13.48 / 0.028
- u[0]: -8 / 8 / -0.3669
Actuator clipping (steps at the -8..8 limit): u[0] 18.7% (270/1442).
Events: first_limit at step 586 (t=11.72 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/frame_0288.png, feedback/seed_0/frame_0577.png, feedback/seed_0/event_first_limit_0586.png, feedback/seed_0/frame_0865.png, feedback/seed_0/frame_1154.png

## Seed 1
tip stayed above 1.6 m for 1 s (done at t=19.70 s)

Signals (min / max / final):
- q[0]: -9.227 / 2.205 / -3.203
- q[1]: -9.365 / 2.817 / -6.152
- qd[0]: -9.904 / 7.997 / 0.227
- qd[1]: -21.25 / 12.8 / -0.5205
- tip[0]: -1.605 / 1.913 / -0.0092
- tip[1]: -2 / 1.996 / 1.996
- tip_vel[0]: -12.95 / 9.018 / 0.0663
- tip_vel[1]: -13.76 / 13.37 / 0.0345
- u[0]: -8 / 8 / -0.3
Actuator clipping (steps at the -8..8 limit): u[0] 11.6% (114/985).
Events: first_limit at step 599 (t=11.98 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/frame_0197.png, feedback/seed_1/frame_0394.png, feedback/seed_1/frame_0591.png, feedback/seed_1/event_first_limit_0599.png, feedback/seed_1/frame_0788.png

## Seed 2
tip never stayed above 1.6 m for 1 s before t=40.00 s (highest 2.00 m, longest hold 0.94 s)

First failure: step 2000, t=40.00 s, timeout. State then: q[0]=-2.959, q[1]=7.388, qd[0]=1.773, qd[1]=0.942, tip[0]=-1.141, tip[1]=1.264, tip_vel[0]=-2.504, tip_vel[1]=-2.928; last command [-1.048].
Signals (min / max / final):
- q[0]: -9.241 / 21.74 / -2.959
- q[1]: -2.839 / 9.193 / 7.388
- qd[0]: -9.958 / 10.7 / 1.773
- qd[1]: -21.25 / 21.55 / 0.942
- tip[0]: -1.879 / 1.754 / -1.141
- tip[1]: -2 / 2 / 1.264
- tip_vel[0]: -8.927 / 12.98 / -2.504
- tip_vel[1]: -13.71 / 12.88 / -2.928
- u[0]: -8 / 8 / -1.048
Actuator clipping (steps at the -8..8 limit): u[0] 22.9% (459/2000).
Events: first_limit at step 580 (t=11.60 s); failure at step 2000 (t=40.00 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/frame_0400.png, feedback/seed_2/event_first_limit_0580.png, feedback/seed_2/frame_0800.png, feedback/seed_2/frame_1200.png, feedback/seed_2/event_failure_2000.png
