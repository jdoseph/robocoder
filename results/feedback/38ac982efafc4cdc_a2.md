# so101_stack_three: FAILED (2/3 seeds)

controller sha256 `6d29815cb81f`, isolation `bwrap+audit_hook`, wall time 23.6 s

partial credit 0.93 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | FAIL | not_released | 30.00 | final_xy_ab=0.123, final_xy_bc=0.00269, final_cube_a_z=0.0869, final_cube_b_z=0.0374, final_cube_c_z=0.0125, lifted_a=1, lifted_b=1, released=0 |
| 1 | pass | - | 17.00 | final_xy_ab=0.00145, final_xy_bc=0.00133, final_cube_a_z=0.0623, final_cube_b_z=0.0374, final_cube_c_z=0.0124, lifted_a=1, lifted_b=1, released=1, time_to_success=17 |
| 2 | pass | - | 17.12 | final_xy_ab=0.00115, final_xy_bc=0.00143, final_cube_a_z=0.0623, final_cube_b_z=0.0374, final_cube_c_z=0.0124, lifted_a=1, lifted_b=1, released=1, time_to_success=17.1 |

## Seed 0
robot still in contact with a cube at the end (not released)

First failure: step 1500, t=30.00 s, not_released. State then: cube_a[0]=0.1888, cube_a[1]=-0.1162, cube_a[2]=0.0869, cube_a_contacts[0]=9, cube_a_contacts[1]=11, cube_a_contacts[2]=0, cube_a_quat[0]=0.9888, cube_a_quat[1]=-0.0009, cube_a_quat[2]=-0.0024, cube_a_quat[3]=-0.1492, cube_a_vel[0]=-0.0027, cube_a_vel[1]=-0.0036, cube_a_vel[2]=-0.0001, cube_ab_contact=0, cube_b[0]=0.2632, cube_b[1]=-0.0187; last command [34.46, -3.381, 0.4025, 97.89, 13.1, 4].
Signals (min / max / final):
- cube_a[0]: 0.1872 / 0.209 / 0.1888
- cube_a[1]: -0.1243 / -0.1162 / -0.1162
- cube_a[2]: 0.0102 / 0.0872 / 0.0869
- cube_a_contacts[0]: 0 / 10 / 9
- cube_a_contacts[1]: 0 / 13 / 11
- cube_a_contacts[2]: 0 / 0 / 0
- cube_a_quat[0]: 0.9846 / 0.9889 / 0.9888
- cube_a_quat[1]: -0.0149 / 0.0001 / -0.0009
- cube_a_quat[2]: -0.0841 / 0 / -0.0024
- cube_a_quat[3]: -0.1664 / -0.1486 / -0.1492
- cube_a_vel[0]: -0.5648 / 0.0315 / -0.0027
- cube_a_vel[1]: -0.0242 / 0.1954 / -0.0036
- cube_a_vel[2]: -0.5436 / 0.0917 / -0.0001
- cube_ab_contact: 0 / 0 / 0
- cube_b[0]: 0.2138 / 0.3495 / 0.2632
- cube_b[1]: -0.0269 / 0.1135 / -0.0187
- u[0]: -28.28 / 35.16 / 34.46
- u[1]: -3.611 / 71.6 / -3.381
- u[2]: -89.01 / 25.68 / 0.4025
- u[3]: 4.59 / 100 / 97.89
- u[4]: -3.47 / 63.77 / 13.1
- u[5]: 4 / 55 / 4
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/1500), u[1] 0.0% (0/1500), u[2] 0.0% (0/1500), u[3] 13.4% (201/1500), u[4] 0.0% (0/1500), u[5] 0.0% (0/1500).

Safety envelope: 0 of 1500 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 132 (t=2.64 s); contact_lost at step 813 (t=16.26 s); first_limit at step 893 (t=17.86 s); failure at step 1500 (t=30.00 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/event_first_contact_0132.png, feedback/seed_0/frame_0300.png, feedback/seed_0/event_contact_lost_0813.png, feedback/seed_0/event_first_limit_0893.png, feedback/seed_0/event_failure_1500.png

## Seed 1
three-cube tower released and standing for 0.50 s

Signals (min / max / final):
- cube_a[0]: 0.1782 / 0.2262 / 0.2259
- cube_a[1]: -0.154 / 0.0171 / 0.0168
- cube_a[2]: 0.0118 / 0.0872 / 0.0623
- cube_a_contacts[0]: 0 / 12 / 0
- cube_a_contacts[1]: 0 / 14 / 0
- cube_a_contacts[2]: 0 / 0 / 0
- cube_a_quat[0]: 0.7195 / 0.9999 / 0.7199
- cube_a_quat[1]: -0.1234 / 0.0623 / 0.0005
- cube_a_quat[2]: -0.009 / 0.0051 / 0.0005
- cube_a_quat[3]: 0.0107 / 0.6944 / 0.6941
- cube_a_vel[0]: -0.0294 / 0.0566 / 0
- cube_a_vel[1]: -0.0826 / 0.3246 / 0
- cube_a_vel[2]: -0.0825 / 0.3778 / -0
- cube_ab_contact: 0 / 4 / 4
- cube_b[0]: 0.1712 / 0.225 / 0.2245
- cube_b[1]: 0.0162 / 0.105 / 0.0163
- u[0]: -34.44 / 38.96 / -5.848
- u[1]: -15.28 / 5.161 / -6.652
- u[2]: 0.1439 / 38.89 / 14.99
- u[3]: -1.816 / 96.78 / 86.46
- u[4]: -28.74 / 0.9919 / -5.001
- u[5]: 4 / 55 / 45
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/850), u[1] 0.0% (0/850), u[2] 0.0% (0/850), u[3] 0.0% (0/850), u[4] 0.0% (0/850), u[5] 0.0% (0/850).

Safety envelope: 0 of 850 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 134 (t=2.68 s); contact_lost at step 138 (t=2.76 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/event_first_contact_0134.png, feedback/seed_1/event_contact_lost_0138.png, feedback/seed_1/frame_0170.png, feedback/seed_1/frame_0340.png, feedback/seed_1/frame_0510.png

## Seed 2
three-cube tower released and standing for 0.50 s

Signals (min / max / final):
- cube_a[0]: 0.1939 / 0.2324 / 0.2317
- cube_a[1]: -0.0157 / 0.1182 / -0.0153
- cube_a[2]: 0.0118 / 0.0872 / 0.0623
- cube_a_contacts[0]: 0 / 11 / 0
- cube_a_contacts[1]: 0 / 14 / 0
- cube_a_contacts[2]: 0 / 0 / 0
- cube_a_quat[0]: 0.7333 / 0.9945 / 0.7341
- cube_a_quat[1]: -0.034 / 0.1246 / -0.0005
- cube_a_quat[2]: -0.0205 / 0.0059 / 0.0004
- cube_a_quat[3]: -0.6799 / -0.1048 / -0.6791
- cube_a_vel[0]: -0.0988 / 0.0299 / 0
- cube_a_vel[1]: -0.3195 / 0.0265 / 0
- cube_a_vel[2]: -0.0758 / 0.3854 / -0
- cube_ab_contact: 0 / 4 / 4
- cube_b[0]: 0.1707 / 0.231 / 0.2307
- cube_b[1]: -0.1367 / -0.0148 / -0.0149
- u[0]: -28.65 / 40.13 / 5.38
- u[1]: -12.01 / 4.571 / -3.599
- u[2]: -6.242 / 33.93 / 11.4
- u[3]: -8.897 / 97.93 / 86.9
- u[4]: -27.61 / 29.12 / 6.242
- u[5]: 4 / 55 / 45
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/856), u[1] 0.0% (0/856), u[2] 0.0% (0/856), u[3] 0.0% (0/856), u[4] 0.0% (0/856), u[5] 0.0% (0/856).

Safety envelope: 0 of 856 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 138 (t=2.76 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/event_first_contact_0138.png, feedback/seed_2/frame_0171.png, feedback/seed_2/frame_0342.png, feedback/seed_2/frame_0514.png, feedback/seed_2/frame_0685.png
