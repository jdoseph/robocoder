# biped_balance: FAILED (2/3 seeds)

controller sha256 `c3065718035b`, isolation `bwrap+audit_hook`, wall time 2.9 s

partial credit 0.82 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | pass | - | 8.00 | min_height=0.647, max_pitch=0.388 |
| 1 | FAIL | torso_pitch | 3.74 | min_height=0.616, max_pitch=0.501 |
| 2 | pass | - | 8.00 | min_height=0.647, max_pitch=0.427 |

## Seed 0
stayed upright for 8.0 s through both pushes

Signals (min / max / final):
- body_contact: 0 / 0 / 0
- foot_contact[0]: 0 / 1 / 1
- foot_contact[1]: 0 / 1 / 1
- q_norm: 0 / 0.3501 / 0.0033
- qd_norm: 0 / 2.244 / 0.0051
- torso_height: 0.6466 / 0.6643 / 0.6496
- torso_pitch: -0.0012 / 0.3884 / -0.0002
- torso_pitch_rate: -1.382 / 2.017 / 0.0001
- torso_vel[0]: -0.3082 / 0.4305 / -0.0015
- torso_vel[1]: -0.1623 / 0.0726 / 0
- u[0]: -0.2444 / 0.0212 / 0.0016
- u[1]: 0 / 0 / 0
- u[2]: -0.1118 / 0.0412 / -0.0013
- u[3]: -0.2444 / 0.0212 / 0.0016
- u[4]: 0 / 0 / 0
- u[5]: -0.1118 / 0.0412 / -0.0013
Actuator clipping (steps at the -2.5..2.5 limit): u[0] 0.0% (0/400), u[1] 0.0% (0/400), u[2] 0.0% (0/400), u[3] 0.0% (0/400), u[4] 0.0% (0/400), u[5] 0.0% (0/400).
Events: first_contact at step 1 (t=0.02 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/event_first_contact_0001.png, feedback/seed_0/frame_0080.png, feedback/seed_0/frame_0160.png, feedback/seed_0/frame_0240.png, feedback/seed_0/frame_0320.png

## Seed 1
torso pitch reached 0.50 rad at t=3.74 s (limit 0.5 rad)

First failure: step 187, t=3.74 s, torso_pitch. State then: body_contact=0, foot_contact[0]=1, foot_contact[1]=1, q_norm=0.2497, qd_norm=1.446, torso_height=0.6164, torso_pitch=-0.5014, torso_pitch_rate=-0.4291, torso_vel[0]=-0.9364, torso_vel[1]=-0.3839; last command [-0.1989, 0, -0.1312, -0.1989, 0, -0.1312].
Signals (min / max / final):
- body_contact: 0 / 0 / 0
- foot_contact[0]: 0 / 1 / 1
- foot_contact[1]: 0 / 1 / 1
- q_norm: 0 / 0.3128 / 0.2497
- qd_norm: 0 / 2.034 / 1.446
- torso_height: 0.6164 / 0.6673 / 0.6164
- torso_pitch: -0.5014 / 0 / -0.5014
- torso_pitch_rate: -2.011 / 0 / -0.4291
- torso_vel[0]: -0.9364 / 0 / -0.9364
- torso_vel[1]: -0.3839 / 0.0724 / -0.3839
- u[0]: -0.1989 / 0.2138 / -0.1989
- u[1]: 0 / 0 / 0
- u[2]: -0.1312 / 0 / -0.1312
- u[3]: -0.1989 / 0.2138 / -0.1989
- u[4]: 0 / 0 / 0
- u[5]: -0.1312 / 0 / -0.1312
Actuator clipping (steps at the -2.5..2.5 limit): u[0] 0.0% (0/187), u[1] 0.0% (0/187), u[2] 0.0% (0/187), u[3] 0.0% (0/187), u[4] 0.0% (0/187), u[5] 0.0% (0/187).
Events: first_contact at step 1 (t=0.02 s); failure at step 187 (t=3.74 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/event_first_contact_0001.png, feedback/seed_1/frame_0037.png, feedback/seed_1/frame_0075.png, feedback/seed_1/frame_0112.png, feedback/seed_1/event_failure_0187.png

## Seed 2
stayed upright for 8.0 s through both pushes

Signals (min / max / final):
- body_contact: 0 / 0 / 0
- foot_contact[0]: 0 / 1 / 1
- foot_contact[1]: 0 / 1 / 1
- q_norm: 0 / 0.3511 / 0.0058
- qd_norm: 0 / 2.213 / 0.0091
- torso_height: 0.6466 / 0.6675 / 0.6496
- torso_pitch: -0.427 / 0.391 / 0.0003
- torso_pitch_rate: -1.999 / 2.019 / -0.0002
- torso_vel[0]: -0.4513 / 0.4311 / 0.0027
- torso_vel[1]: -0.1997 / 0.0728 / 0
- u[0]: -0.245 / 0.219 / -0.0029
- u[1]: 0 / 0 / 0
- u[2]: -0.1082 / 0.1071 / 0.0022
- u[3]: -0.245 / 0.219 / -0.0029
- u[4]: 0 / 0 / 0
- u[5]: -0.1082 / 0.1071 / 0.0022
Actuator clipping (steps at the -2.5..2.5 limit): u[0] 0.0% (0/400), u[1] 0.0% (0/400), u[2] 0.0% (0/400), u[3] 0.0% (0/400), u[4] 0.0% (0/400), u[5] 0.0% (0/400).
Events: first_contact at step 1 (t=0.02 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/event_first_contact_0001.png, feedback/seed_2/frame_0080.png, feedback/seed_2/frame_0160.png, feedback/seed_2/frame_0240.png, feedback/seed_2/frame_0320.png
