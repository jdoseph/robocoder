# acrobot_swingup: FAILED (0/3 seeds)

controller sha256 `781b4e828bef`, isolation `bwrap+audit_hook`, wall time 4.9 s

partial credit 0.11 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | FAIL | timeout | 40.00 | max_tip_height=-1.99, final_tip_height=-2, longest_hold=0 |
| 1 | FAIL | timeout | 40.00 | max_tip_height=-1.88, final_tip_height=-1.99, longest_hold=0 |
| 2 | FAIL | timeout | 40.00 | max_tip_height=0.171, final_tip_height=-0.647, longest_hold=0 |

## Seed 0
tip never stayed above 1.6 m for 1 s before t=40.00 s (highest -1.99 m, longest hold 0.00 s)

First failure: step 2000, t=40.00 s, timeout. State then: q[0]=-0.0537, q[1]=-0.01, qd[0]=0.0711, qd[1]=0.2568, tip[0]=-0.1173, tip[1]=-1.996, tip_vel[0]=0.3982, tip_vel[1]=-0.0247; last command [0.0352].
Signals (min / max / final):
- q[0]: -0.06 / 0.0555 / -0.0537
- q[1]: -0.0948 / 0.1798 / -0.01
- qd[0]: -0.8546 / 0.141 / 0.0711
- qd[1]: -0.3929 / 2.708 / 0.2568
- tip[0]: -0.1894 / 0.1754 / -0.1173
- tip[1]: -2 / -1.989 / -1.996
- tip_vel[0]: -0.4807 / 0.9934 / 0.3982
- tip_vel[1]: -0.0372 / 0.1613 / -0.0247
- u[0]: -3.57 / 2 / 0.0352
Actuator clipping (steps at the -8..8 limit): u[0] 0.0% (0/2000).
Events: failure at step 2000 (t=40.00 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/frame_0400.png, feedback/seed_0/frame_0800.png, feedback/seed_0/frame_1200.png, feedback/seed_0/frame_1600.png, feedback/seed_0/event_failure_2000.png

## Seed 1
tip never stayed above 1.6 m for 1 s before t=40.00 s (highest -1.88 m, longest hold 0.00 s)

First failure: step 2000, t=40.00 s, timeout. State then: q[0]=-0.1325, q[1]=0.1025, qd[0]=0.4293, qd[1]=0.8199, tip[0]=-0.1622, tip[1]=-1.991, tip_vel[0]=1.674, tip_vel[1]=-0.0942; last command [0.4715].
Signals (min / max / final):
- q[0]: -0.2075 / 0.1903 / -0.1325
- q[1]: -0.3082 / 0.2855 / 0.1025
- qd[0]: -0.6511 / 0.4874 / 0.4293
- qd[1]: -0.793 / 2.04 / 0.8199
- tip[0]: -0.6262 / 0.5785 / -0.1622
- tip[1]: -2 / -1.88 / -1.991
- tip_vel[0]: -1.611 / 1.674 / 1.674
- tip_vel[1]: -0.3033 / 0.2935 / -0.0942
- u[0]: -2.939 / 2 / 0.4715
Actuator clipping (steps at the -8..8 limit): u[0] 0.0% (0/2000).
Events: failure at step 2000 (t=40.00 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/frame_0400.png, feedback/seed_1/frame_0800.png, feedback/seed_1/frame_1200.png, feedback/seed_1/frame_1600.png, feedback/seed_1/event_failure_2000.png

## Seed 2
tip never stayed above 1.6 m for 1 s before t=40.00 s (highest 0.17 m, longest hold 0.00 s)

First failure: step 2000, t=40.00 s, timeout. State then: q[0]=1.234, q[1]=0.0134, qd[0]=-1.156, qd[1]=-2.77, tip[0]=1.892, tip[1]=-0.6474, tip_vel[0]=-1.628, tip_vel[1]=-4.814; last command [-1.014].
Signals (min / max / final):
- q[0]: -1.146 / 1.345 / 1.234
- q[1]: -0.8126 / 0.8407 / 0.0134
- qd[0]: -2.993 / 3.441 / -1.156
- qd[1]: -2.775 / 2.678 / -2.77
- tip[0]: -1.91 / 1.968 / 1.892
- tip[1]: -2 / 0.1706 / -0.6474
- tip_vel[0]: -6.518 / 7.249 / -1.628
- tip_vel[1]: -4.814 / 4.923 / -4.814
- u[0]: -5.208 / 6.444 / -1.014
Actuator clipping (steps at the -8..8 limit): u[0] 0.0% (0/2000).
Events: failure at step 2000 (t=40.00 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/frame_0400.png, feedback/seed_2/frame_0800.png, feedback/seed_2/frame_1200.png, feedback/seed_2/frame_1600.png, feedback/seed_2/event_failure_2000.png
