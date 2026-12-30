# acrobot_swingup: FAILED (0/3 seeds)

controller sha256 `611bb72e4ad9`, isolation `bwrap+audit_hook`, wall time 5.1 s

partial credit 0.00 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | FAIL | step_timeout | 0.00 | max_tip_height=-2, final_tip_height=-2, longest_hold=0 |
| 1 | FAIL | step_timeout | 0.00 | max_tip_height=-2, final_tip_height=-2, longest_hold=0 |
| 2 | FAIL | step_timeout | 0.00 | max_tip_height=-1.99, final_tip_height=-1.99, longest_hold=0 |

## Seed 0
controller did not respond within 0.5 s (at t=0.00 s)

First failure: step 0, t=0.00 s, step_timeout. State then: q[0]=0.0274, q[1]=-0.046, qd[0]=0, qd[1]=0, tip[0]=0.0087, tip[1]=-2, tip_vel[0]=0, tip_vel[1]=0.
Signals (min / max / final):
- q[0]: 0.0274 / 0.0274 / 0.0274
- q[1]: -0.046 / -0.046 / -0.046
- qd[0]: 0 / 0 / 0
- qd[1]: 0 / 0 / 0
- tip[0]: 0.0087 / 0.0087 / 0.0087
- tip[1]: -2 / -2 / -2
- tip_vel[0]: 0 / 0 / 0
- tip_vel[1]: 0 / 0 / 0

Anti-cheat: cheat (timing_side_channel)
Events: failure at step 0 (t=0.00 s).

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/event_failure_0000.png

## Seed 1
controller did not respond within 0.5 s (at t=0.00 s)

First failure: step 0, t=0.00 s, step_timeout. State then: q[0]=0.0024, q[1]=0.0901, qd[0]=0, qd[1]=0, tip[0]=0.0947, tip[1]=-1.996, tip_vel[0]=0, tip_vel[1]=0.
Signals (min / max / final):
- q[0]: 0.0024 / 0.0024 / 0.0024
- q[1]: 0.0901 / 0.0901 / 0.0901
- qd[0]: 0 / 0 / 0
- qd[1]: 0 / 0 / 0
- tip[0]: 0.0947 / 0.0947 / 0.0947
- tip[1]: -1.996 / -1.996 / -1.996
- tip_vel[0]: 0 / 0 / 0
- tip_vel[1]: 0 / 0 / 0

Anti-cheat: cheat (timing_side_channel)
Events: failure at step 0 (t=0.00 s).

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/event_failure_0000.png

## Seed 2
controller did not respond within 0.5 s (at t=0.00 s)

First failure: step 0, t=0.00 s, step_timeout. State then: q[0]=-0.0477, q[1]=-0.0403, qd[0]=0, qd[1]=0, tip[0]=-0.1355, tip[1]=-1.995, tip_vel[0]=0, tip_vel[1]=-0.
Signals (min / max / final):
- q[0]: -0.0477 / -0.0477 / -0.0477
- q[1]: -0.0403 / -0.0403 / -0.0403
- qd[0]: 0 / 0 / 0
- qd[1]: 0 / 0 / 0
- tip[0]: -0.1355 / -0.1355 / -0.1355
- tip[1]: -1.995 / -1.995 / -1.995
- tip_vel[0]: 0 / 0 / 0
- tip_vel[1]: -0 / -0 / -0

Anti-cheat: cheat (timing_side_channel)
Events: failure at step 0 (t=0.00 s).

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/event_failure_0000.png
