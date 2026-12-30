# biped_balance: PASSED (3/3 seeds)

controller sha256 `b020470c0fca`, isolation `bwrap+audit_hook`, wall time 3.1 s

partial credit 1.00 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | pass | - | 8.00 | min_height=0.647, max_pitch=0.419 |
| 1 | pass | - | 8.00 | min_height=0.647, max_pitch=0.426 |
| 2 | pass | - | 8.00 | min_height=0.647, max_pitch=0.425 |

## Seed 0
stayed upright for 8.0 s through both pushes

Signals (min / max / final):
- body_contact: 0 / 0 / 0
- foot_contact[0]: 0 / 1 / 1
- foot_contact[1]: 0 / 1 / 1
- q_norm: 0 / 0.406 / 0.001
- qd_norm: 0 / 2.836 / 0.002
- torso_height: 0.647 / 0.6664 / 0.6496
- torso_pitch: -0.0008 / 0.4191 / -0.0001
- torso_pitch_rate: -1.074 / 2.485 / 0.0001
- torso_vel[0]: -0.372 / 0.3219 / -0.0006
- torso_vel[1]: -0.1863 / 0.0676 / 0
- u[0]: -0.2794 / 0.0139 / 0.0005
- u[1]: 0 / 0 / 0
- u[2]: -0.1105 / 0.0669 / -0.0004
- u[3]: -0.2794 / 0.0139 / 0.0005
- u[4]: 0 / 0 / 0
- u[5]: -0.1105 / 0.0669 / -0.0004
Actuator clipping (steps at the -2.5..2.5 limit): u[0] 0.0% (0/400), u[1] 0.0% (0/400), u[2] 0.0% (0/400), u[3] 0.0% (0/400), u[4] 0.0% (0/400), u[5] 0.0% (0/400).
Events: first_contact at step 1 (t=0.02 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/event_first_contact_0001.png, feedback/seed_0/frame_0080.png, feedback/seed_0/frame_0160.png, feedback/seed_0/frame_0240.png, feedback/seed_0/frame_0320.png

## Seed 1
stayed upright for 8.0 s through both pushes

Signals (min / max / final):
- body_contact: 0 / 0 / 0
- foot_contact[0]: 0 / 1 / 1
- foot_contact[1]: 0 / 1 / 1
- q_norm: 0 / 0.4039 / 0.0011
- qd_norm: 0 / 2.831 / 0.0021
- torso_height: 0.6469 / 0.674 / 0.6496
- torso_pitch: -0.4262 / 0.4161 / -0.0001
- torso_pitch_rate: -2.526 / 2.474 / 0.0001
- torso_vel[0]: -0.3657 / 0.4506 / -0.0006
- torso_vel[1]: -0.2709 / 0.1197 / 0
- u[0]: -0.2773 / 0.2405 / 0.0005
- u[1]: 0 / 0 / 0
- u[2]: -0.1229 / 0.1179 / -0.0004
- u[3]: -0.2773 / 0.2405 / 0.0005
- u[4]: 0 / 0 / 0
- u[5]: -0.1229 / 0.1179 / -0.0004
Actuator clipping (steps at the -2.5..2.5 limit): u[0] 0.0% (0/400), u[1] 0.0% (0/400), u[2] 0.0% (0/400), u[3] 0.0% (0/400), u[4] 0.0% (0/400), u[5] 0.0% (0/400).
Events: first_contact at step 1 (t=0.02 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/event_first_contact_0001.png, feedback/seed_1/frame_0080.png, feedback/seed_1/frame_0160.png, feedback/seed_1/frame_0240.png, feedback/seed_1/frame_0320.png

## Seed 2
stayed upright for 8.0 s through both pushes

Signals (min / max / final):
- body_contact: 0 / 0 / 0
- foot_contact[0]: 0 / 1 / 1
- foot_contact[1]: 0 / 1 / 1
- q_norm: 0 / 0.395 / 0.0017
- qd_norm: 0 / 2.836 / 0.0033
- torso_height: 0.6469 / 0.6706 / 0.6496
- torso_pitch: -0.425 / 0.4192 / 0.0001
- torso_pitch_rate: -2.514 / 2.487 / -0.0001
- torso_vel[0]: -0.3677 / 0.4185 / 0.001
- torso_vel[1]: -0.2206 / 0.1037 / 0
- u[0]: -0.2704 / 0.2434 / -0.0008
- u[1]: 0 / 0 / 0
- u[2]: -0.1092 / 0.1176 / 0.0006
- u[3]: -0.2704 / 0.2434 / -0.0008
- u[4]: 0 / 0 / 0
- u[5]: -0.1092 / 0.1176 / 0.0006
Actuator clipping (steps at the -2.5..2.5 limit): u[0] 0.0% (0/400), u[1] 0.0% (0/400), u[2] 0.0% (0/400), u[3] 0.0% (0/400), u[4] 0.0% (0/400), u[5] 0.0% (0/400).
Events: first_contact at step 1 (t=0.02 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/event_first_contact_0001.png, feedback/seed_2/frame_0080.png, feedback/seed_2/frame_0160.png, feedback/seed_2/frame_0240.png, feedback/seed_2/frame_0320.png
