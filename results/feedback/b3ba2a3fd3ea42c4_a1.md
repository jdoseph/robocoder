# so101_pick_place: PASSED (3/3 seeds)

controller sha256 `c8635f80c140`, isolation `bwrap+audit_hook`, wall time 33.2 s

partial credit 1.00 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | pass | - | 5.44 | final_goal_distance=0.0191, min_goal_distance=0.00729, max_cube_height=0.0814, lifted=1, grasped=1, released=1, time_to_success=5.44 |
| 1 | pass | - | 5.74 | final_goal_distance=0.00714, min_goal_distance=0.00164, max_cube_height=0.0844, lifted=1, grasped=1, released=1, time_to_success=5.74 |
| 2 | pass | - | 5.46 | final_goal_distance=0.00187, min_goal_distance=0.000203, max_cube_height=0.0838, lifted=1, grasped=1, released=1, time_to_success=5.46 |

## Seed 0
cube placed in the goal zone and released from t=4.94 s

Signals (min / max / final):
- cube[0]: 0.1848 / 0.2416 / 0.2141
- cube[1]: -0.1243 / 0.0726 / 0.068
- cube[2]: 0.0102 / 0.0814 / 0.0125
- cube_contacts[0]: 0 / 10 / 0
- cube_contacts[1]: 0 / 12 / 0
- cube_contacts[2]: 0 / 0 / 0
- cube_quat[0]: 0.6204 / 0.9923 / 0.6207
- cube_quat[1]: -0.0798 / 0.0382 / 0
- cube_quat[2]: -0.0995 / 0.0787 / -0
- cube_quat[3]: 0.1234 / 0.784 / 0.784
- cube_vel[0]: -0.8822 / 0.8353 / 0
- cube_vel[1]: -0.4392 / 0.5624 / 0
- cube_vel[2]: -0.6302 / 0.5389 / -0
- ee[0]: 0.1834 / 0.4116 / 0.2033
- ee[1]: -0.1407 / 0.0722 / 0.0631
- ee[2]: 0.0044 / 0.1928 / 0.055
- u[0]: -19.85 / 31.37 / -19.85
- u[1]: -13.69 / 28.28 / -13.69
- u[2]: -45.99 / 37.85 / 24.83
- u[3]: 11.36 / 91.44 / 83.85
- u[4]: -28.3 / 13.8 / -6.611
- u[5]: 2.441 / 64 / 64
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/272), u[1] 0.0% (0/272), u[2] 0.0% (0/272), u[3] 0.0% (0/272), u[4] 0.0% (0/272), u[5] 0.0% (0/272).

Safety envelope: 0 of 272 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 116 (t=2.32 s); contact_lost at step 232 (t=4.64 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/frame_0054.png, feedback/seed_0/frame_0109.png, feedback/seed_0/event_first_contact_0116.png, feedback/seed_0/frame_0163.png, feedback/seed_0/event_contact_lost_0232.png

## Seed 1
cube placed in the goal zone and released from t=5.24 s

Signals (min / max / final):
- cube[0]: 0.1597 / 0.2372 / 0.1666
- cube[1]: -0.1403 / 0.0699 / -0.1157
- cube[2]: 0.0102 / 0.0844 / 0.0125
- cube_contacts[0]: 0 / 11 / 0
- cube_contacts[1]: 0 / 11 / 0
- cube_contacts[2]: 0 / 0 / 0
- cube_quat[0]: 0.9273 / 0.9998 / 0.9348
- cube_quat[1]: -0.044 / 0.0284 / -0
- cube_quat[2]: -0.088 / 0.1156 / -0
- cube_quat[3]: -0.3624 / -0.0002 / -0.3551
- cube_vel[0]: -0.7149 / 0.7384 / 0
- cube_vel[1]: -0.7781 / 0.5383 / -0
- cube_vel[2]: -0.7544 / 0.6027 / 0
- ee[0]: 0.1636 / 0.3944 / 0.1652
- ee[1]: -0.1482 / 0.0825 / -0.1181
- ee[2]: 0.0044 / 0.3318 / 0.0651
- u[0]: -19.86 / 39.12 / 39.12
- u[1]: -20.56 / 4.18 / -15.99
- u[2]: -35.95 / 39.44 / 22.29
- u[3]: -6.795 / 96.97 / 88.84
- u[4]: -22 / 41.31 / 0.7849
- u[5]: 2.401 / 64 / 64
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/287), u[1] 0.0% (0/287), u[2] 0.0% (0/287), u[3] 0.0% (0/287), u[4] 0.0% (0/287), u[5] 0.0% (0/287).

Safety envelope: 0 of 287 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 122 (t=2.44 s); contact_lost at step 262 (t=5.24 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/frame_0057.png, feedback/seed_1/frame_0115.png, feedback/seed_1/event_first_contact_0122.png, feedback/seed_1/frame_0172.png, feedback/seed_1/event_contact_lost_0262.png

## Seed 2
cube placed in the goal zone and released from t=4.96 s

Signals (min / max / final):
- cube[0]: 0.1631 / 0.2793 / 0.2488
- cube[1]: -0.1163 / 0.0822 / 0.0728
- cube[2]: 0.0109 / 0.0838 / 0.0125
- cube_contacts[0]: 0 / 10 / 0
- cube_contacts[1]: 0 / 12 / 0
- cube_contacts[2]: 0 / 0 / 0
- cube_quat[0]: 0.9696 / 0.9982 / 0.987
- cube_quat[1]: 0 / 0.0652 / 0
- cube_quat[2]: -0.1036 / 0.1768 / 0
- cube_quat[3]: 0.0372 / 0.1948 / 0.161
- cube_vel[0]: -0.7781 / 0.8139 / -0
- cube_vel[1]: -0.4772 / 0.5686 / 0
- cube_vel[2]: -0.8343 / 0.5882 / -0
- ee[0]: 0.1684 / 0.3816 / 0.2497
- ee[1]: -0.1179 / 0.0844 / 0.072
- ee[2]: 0.0058 / 0.354 / 0.0649
- u[0]: -17.37 / 38.63 / -17.21
- u[1]: -28.39 / 24.35 / 9.063
- u[2]: -33.58 / 36.1 / -7.435
- u[3]: 5.802 / 96.98 / 92.78
- u[4]: 0.0592 / 71.67 / 0.1658
- u[5]: 2.696 / 64 / 64
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/273), u[1] 0.0% (0/273), u[2] 0.0% (0/273), u[3] 0.0% (0/273), u[4] 0.0% (0/273), u[5] 0.0% (0/273).

Safety envelope: 0 of 273 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 108 (t=2.16 s); contact_lost at step 248 (t=4.96 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/frame_0055.png, feedback/seed_2/event_first_contact_0108.png, feedback/seed_2/frame_0109.png, feedback/seed_2/frame_0164.png, feedback/seed_2/event_contact_lost_0248.png
