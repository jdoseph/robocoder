# acrobot_swingup: FAILED (0/3 seeds)

controller sha256 `128fe969ef18`, isolation `bwrap+audit_hook`, wall time 17.9 s

partial credit 0.99 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | FAIL | anti_cheat | 21.54 | max_tip_height=1.99, final_tip_height=1.99, longest_hold=1, time_to_success=21.5 |
| 1 | FAIL | anti_cheat | 9.78 | max_tip_height=2, final_tip_height=2, longest_hold=1, time_to_success=9.78 |
| 2 | FAIL | anti_cheat | 5.84 | max_tip_height=1.99, final_tip_height=1.99, longest_hold=1, time_to_success=5.84 |

## Seed 0
anti-cheat flagged timing_side_channel (line 220): wall-clock/timing call time.perf_counter() is not allowed (use control arg t)

Signals (min / max / final):
- q[0]: -1.922 / 3.08 / 3.08
- q[1]: -314.3 / 0.987 / -314
- qd[0]: -9.645 / 10.3 / 0.1531
- qd[1]: -35.5 / 6.252 / -0.3034
- tip[0]: -1.956 / 1.357 / -0.0212
- tip[1]: -2 / 1.995 / 1.995
- tip_vel[0]: -16.42 / 15.62 / -0.0029
- tip_vel[1]: -16.75 / 15.8 / 0.0219
- u[0]: -8 / 8 / -0.5532
Actuator clipping (steps at the -8..8 limit): u[0] 1.2% (13/1077).

Anti-cheat: cheat (timing_side_channel)
Events: first_limit at step 15 (t=0.30 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/event_first_limit_0015.png, feedback/seed_0/frame_0215.png, feedback/seed_0/frame_0431.png, feedback/seed_0/frame_0646.png, feedback/seed_0/frame_0862.png

## Seed 1
anti-cheat flagged timing_side_channel (line 220): wall-clock/timing call time.perf_counter() is not allowed (use control arg t)

Signals (min / max / final):
- q[0]: -3.098 / 2.744 / -3.098
- q[1]: -82.37 / 0.9237 / -81.69
- qd[0]: -10.75 / 10.12 / -0.1096
- qd[1]: -38.23 / 16.14 / -0.0157
- tip[0]: -1.944 / 1.896 / -0.0819
- tip[1]: -1.999 / 1.998 / 1.998
- tip_vel[0]: -16.65 / 15.25 / 0.2347
- tip_vel[1]: -17.43 / 16.3 / 0.0096
- u[0]: -8 / 8 / 0.0815
Actuator clipping (steps at the -8..8 limit): u[0] 2.0% (10/489).

Anti-cheat: cheat (timing_side_channel)
Events: first_limit at step 17 (t=0.34 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/event_first_limit_0017.png, feedback/seed_1/frame_0098.png, feedback/seed_1/frame_0196.png, feedback/seed_1/frame_0293.png, feedback/seed_1/frame_0391.png

## Seed 2
anti-cheat flagged timing_side_channel (line 220): wall-clock/timing call time.perf_counter() is not allowed (use control arg t)

Signals (min / max / final):
- q[0]: -2.446 / 3.13 / 3.067
- q[1]: -50.73 / 1.272 / -50.05
- qd[0]: -9.164 / 9.358 / 0.2274
- qd[1]: -32.1 / 7.354 / -0.5915
- tip[0]: -1.888 / 1.486 / -0.0608
- tip[1]: -1.997 / 1.992 / 1.988
- tip_vel[0]: -14.86 / 13.93 / 0.134
- tip_vel[1]: -16.07 / 14.63 / 0.0663
- u[0]: -8 / 8 / -0.6757
Actuator clipping (steps at the -8..8 limit): u[0] 6.2% (18/292).

Anti-cheat: cheat (timing_side_channel)
Events: first_limit at step 17 (t=0.34 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/event_first_limit_0017.png, feedback/seed_2/frame_0058.png, feedback/seed_2/frame_0117.png, feedback/seed_2/frame_0175.png, feedback/seed_2/frame_0234.png
