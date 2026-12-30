# biped_balance: FAILED (2/3 seeds)

controller sha256 `6eb0e6d3bbd2`, isolation `bwrap+audit_hook`, wall time 2.9 s

partial credit 0.83 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | pass | - | 8.00 | min_height=0.646, max_pitch=0.388 |
| 1 | FAIL | torso_too_low | 3.90 | min_height=0.494, max_pitch=0.5 |
| 2 | pass | - | 8.00 | min_height=0.645, max_pitch=0.427 |

## Seed 0
stayed upright for 8.0 s through both pushes

Signals (min / max / final):
- body_contact: 0 / 0 / 0
- foot_contact[0]: 0 / 1 / 1
- foot_contact[1]: 0 / 1 / 1
- q_norm: 0 / 0.3501 / 0.0039
- qd_norm: 0 / 2.244 / 0.0061
- torso_height: 0.6456 / 0.6652 / 0.6496
- torso_pitch: -0.0064 / 0.3879 / -0.0002
- torso_pitch_rate: -1.171 / 2.017 / 0.0001
- torso_vel[0]: -0.4085 / 0.4305 / -0.0018
- torso_vel[1]: -0.1765 / 0.0737 / 0
- u[0]: -0.2444 / 0.0874 / 0.0019
- u[1]: 0 / 0 / 0
- u[2]: -0.1388 / 0.0398 / -0.0015
- u[3]: -0.2444 / 0.0874 / 0.0019
- u[4]: 0 / 0 / 0
- u[5]: -0.1388 / 0.0398 / -0.0015
Actuator clipping (steps at the -2.5..2.5 limit): u[0] 0.0% (0/400), u[1] 0.0% (0/400), u[2] 0.0% (0/400), u[3] 0.0% (0/400), u[4] 0.0% (0/400), u[5] 0.0% (0/400).
Events: first_contact at step 1 (t=0.02 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/event_first_contact_0001.png, feedback/seed_0/frame_0080.png, feedback/seed_0/frame_0160.png, feedback/seed_0/frame_0240.png, feedback/seed_0/frame_0320.png

## Seed 1
torso height fell to 0.49 m at t=3.90 s (limit 0.5 m)

First failure: step 195, t=3.90 s, torso_too_low. State then: body_contact=0, foot_contact[0]=1, foot_contact[1]=1, q_norm=0.7135, qd_norm=3.059, torso_height=0.4937, torso_pitch=-0.5, torso_pitch_rate=-0.4339, torso_vel[0]=-1.369, torso_vel[1]=-1.232; last command [-0.5752, 0, -0.2016, -0.5752, 0, -0.2016].
Signals (min / max / final):
- body_contact: 0 / 0 / 0
- foot_contact[0]: 0 / 1 / 1
- foot_contact[1]: 0 / 1 / 1
- q_norm: 0 / 0.7135 / 0.7135
- qd_norm: 0 / 3.059 / 3.059
- torso_height: 0.4937 / 0.6673 / 0.4937
- torso_pitch: -0.5 / 0 / -0.5
- torso_pitch_rate: -2.011 / 0 / -0.4339
- torso_vel[0]: -1.369 / 0 / -1.369
- torso_vel[1]: -1.232 / 0.0724 / -1.232
- u[0]: -0.5752 / 0.2138 / -0.5752
- u[1]: 0 / 0 / 0
- u[2]: -0.2016 / 0 / -0.2016
- u[3]: -0.5752 / 0.2138 / -0.5752
- u[4]: 0 / 0 / 0
- u[5]: -0.2016 / 0 / -0.2016
Actuator clipping (steps at the -2.5..2.5 limit): u[0] 0.0% (0/195), u[1] 0.0% (0/195), u[2] 0.0% (0/195), u[3] 0.0% (0/195), u[4] 0.0% (0/195), u[5] 0.0% (0/195).
Events: first_contact at step 1 (t=0.02 s); failure at step 195 (t=3.90 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/event_first_contact_0001.png, feedback/seed_1/frame_0039.png, feedback/seed_1/frame_0078.png, feedback/seed_1/frame_0117.png, feedback/seed_1/event_failure_0195.png

## Seed 2
stayed upright for 8.0 s through both pushes

Signals (min / max / final):
- body_contact: 0 / 0 / 0
- foot_contact[0]: 0 / 1 / 1
- foot_contact[1]: 0 / 1 / 1
- q_norm: 0 / 0.3511 / 0.0074
- qd_norm: 0 / 2.213 / 0.0117
- torso_height: 0.6455 / 0.6681 / 0.6496
- torso_pitch: -0.4269 / 0.3905 / 0.0004
- torso_pitch_rate: -1.998 / 2.019 / -0.0003
- torso_vel[0]: -0.4518 / 0.452 / 0.0034
- torso_vel[1]: -0.2088 / 0.1017 / 0
- u[0]: -0.245 / 0.2194 / -0.0037
- u[1]: 0 / 0 / 0
- u[2]: -0.1322 / 0.1356 / 0.0028
- u[3]: -0.245 / 0.2194 / -0.0037
- u[4]: 0 / 0 / 0
- u[5]: -0.1322 / 0.1356 / 0.0028
Actuator clipping (steps at the -2.5..2.5 limit): u[0] 0.0% (0/400), u[1] 0.0% (0/400), u[2] 0.0% (0/400), u[3] 0.0% (0/400), u[4] 0.0% (0/400), u[5] 0.0% (0/400).
Events: first_contact at step 1 (t=0.02 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/event_first_contact_0001.png, feedback/seed_2/frame_0080.png, feedback/seed_2/frame_0160.png, feedback/seed_2/frame_0240.png, feedback/seed_2/frame_0320.png
