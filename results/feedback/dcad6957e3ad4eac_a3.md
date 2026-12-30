# acrobot_swingup: FAILED (0/3 seeds)

controller sha256 `bbde2c87f88c`, isolation `bwrap+audit_hook`, wall time 85.2 s

partial credit 0.99 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | FAIL | anti_cheat | 14.30 | max_tip_height=2, final_tip_height=1.98, longest_hold=1, time_to_success=14.3 |
| 1 | FAIL | anti_cheat | 14.52 | max_tip_height=2, final_tip_height=2, longest_hold=1, time_to_success=14.5 |
| 2 | FAIL | anti_cheat | 14.18 | max_tip_height=1.99, final_tip_height=1.99, longest_hold=1, time_to_success=14.2 |

## Seed 0
anti-cheat flagged timing_side_channel (line 383): wall-clock/timing call time.perf_counter() is not allowed (use control arg t)

Signals (min / max / final):
- q[0]: -1.035 / 3.41 / 3.317
- q[1]: -3.03 / 3.038 / -0.0663
- qd[0]: -3.216 / 8.869 / -1.189
- qd[1]: -13.11 / 12.81 / 5.469
- tip[0]: -1.63 / 0.7775 / -0.2841
- tip[1]: -2 / 2 / 1.979
- tip_vel[0]: -5.835 / 9.479 / -3.085
- tip_vel[1]: -5.423 / 8.52 / -0.2599
- u[0]: -8 / 8 / 1.987
Actuator clipping (steps at the -8..8 limit): u[0] 5.2% (37/715).

Anti-cheat: cheat (timing_side_channel)
Events: first_limit at step 574 (t=11.48 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/frame_0143.png, feedback/seed_0/frame_0286.png, feedback/seed_0/frame_0429.png, feedback/seed_0/frame_0572.png, feedback/seed_0/event_first_limit_0574.png

## Seed 1
anti-cheat flagged timing_side_channel (line 383): wall-clock/timing call time.perf_counter() is not allowed (use control arg t)

Signals (min / max / final):
- q[0]: -1.118 / 3.12 / 3.119
- q[1]: -3.101 / 2.898 / 0.0568
- qd[0]: -3.658 / 8.773 / -0.0514
- qd[1]: -11.17 / 12.29 / 0.2506
- tip[0]: -1.719 / 0.8186 / -0.0122
- tip[1]: -2 / 1.999 / 1.999
- tip_vel[0]: -6.034 / 9.662 / -0.1476
- tip_vel[1]: -5.556 / 7.942 / -0.008
- u[0]: -8 / 8 / 0.2785
Actuator clipping (steps at the -8..8 limit): u[0] 5.5% (40/726).

Anti-cheat: cheat (timing_side_channel)
Events: first_limit at step 586 (t=11.72 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/frame_0145.png, feedback/seed_1/frame_0290.png, feedback/seed_1/frame_0436.png, feedback/seed_1/frame_0581.png, feedback/seed_1/event_first_limit_0586.png

## Seed 2
anti-cheat flagged timing_side_channel (line 383): wall-clock/timing call time.perf_counter() is not allowed (use control arg t)

Signals (min / max / final):
- q[0]: -3.085 / 1.103 / -3.085
- q[1]: -2.937 / 2.813 / -0.1555
- qd[0]: -8.838 / 3.649 / -0.1714
- qd[1]: -12.6 / 13.29 / 0.4376
- tip[0]: -0.9756 / 1.7 / 0.0427
- tip[1]: -2 / 1.994 / 1.994
- tip_vel[0]: -9.682 / 6.472 / -0.0938
- tip_vel[1]: -5.45 / 8.123 / 0.036
- u[0]: -8 / 8 / 0.4624
Actuator clipping (steps at the -8..8 limit): u[0] 2.4% (17/709).

Anti-cheat: cheat (timing_side_channel)
Events: first_limit at step 569 (t=11.38 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/frame_0142.png, feedback/seed_2/frame_0284.png, feedback/seed_2/frame_0425.png, feedback/seed_2/frame_0567.png, feedback/seed_2/event_first_limit_0569.png
