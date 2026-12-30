# so101_stack_three: FAILED (2/3 seeds)

controller sha256 `eb73c1a8a589`, isolation `bwrap+audit_hook`, wall time 24.8 s

partial credit 0.89 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | FAIL | not_released | 30.00 | final_xy_ab=0.117, final_xy_bc=0.0011, final_cube_a_z=0.0143, final_cube_b_z=0.0374, final_cube_c_z=0.0125, lifted_a=0, lifted_b=1, released=0 |
| 1 | pass | - | 23.44 | final_xy_ab=0.00146, final_xy_bc=0.00131, final_cube_a_z=0.0623, final_cube_b_z=0.0374, final_cube_c_z=0.0124, lifted_a=1, lifted_b=1, released=1, time_to_success=23.4 |
| 2 | pass | - | 23.50 | final_xy_ab=0.00145, final_xy_bc=0.00118, final_cube_a_z=0.0623, final_cube_b_z=0.0374, final_cube_c_z=0.0124, lifted_a=1, lifted_b=1, released=1, time_to_success=23.5 |

## Seed 0
robot still in contact with a cube at the end (not released)

First failure: step 1500, t=30.00 s, not_released. State then: cube_a[0]=0.188, cube_a[1]=-0.1185, cube_a[2]=0.0143, cube_a_contacts[0]=9, cube_a_contacts[1]=9, cube_a_contacts[2]=0, cube_a_quat[0]=0.9882, cube_a_quat[1]=-0.0057, cube_a_quat[2]=-0.0197, cube_a_quat[3]=-0.1517, cube_a_vel[0]=0.0003, cube_a_vel[1]=-0.0002, cube_a_vel[2]=0, cube_ab_contact=0, cube_b[0]=0.2529, cube_b[1]=-0.0208; last command [35.09, 3.942, 25.59, 64.5, 13.44, 4].
Signals (min / max / final):
- cube_a[0]: 0.1879 / 0.209 / 0.188
- cube_a[1]: -0.1243 / -0.1185 / -0.1185
- cube_a[2]: 0.0115 / 0.0146 / 0.0143
- cube_a_contacts[0]: 0 / 11 / 9
- cube_a_contacts[1]: 0 / 10 / 9
- cube_a_contacts[2]: 0 / 0 / 0
- cube_a_quat[0]: 0.9818 / 0.9889 / 0.9882
- cube_a_quat[1]: -0.0191 / 0 / -0.0057
- cube_a_quat[2]: -0.1119 / 0 / -0.0197
- cube_a_quat[3]: -0.1625 / -0.1486 / -0.1517
- cube_a_vel[0]: -0.2992 / 0.0005 / 0.0003
- cube_a_vel[1]: -0.0077 / 0.1321 / -0.0002
- cube_a_vel[2]: -0.0871 / 0.3587 / 0
- cube_ab_contact: 0 / 0 / 0
- cube_b[0]: 0.2132 / 0.3133 / 0.2529
- cube_b[1]: -0.028 / 0.1135 / -0.0208
- u[0]: -28.28 / 35.09 / 35.09
- u[1]: -3.348 / 34.77 / 3.942
- u[2]: -46.44 / 25.68 / 25.59
- u[3]: 4.59 / 100 / 64.5
- u[4]: -3.488 / 29.18 / 13.44
- u[5]: 4 / 55 / 4
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/1500), u[1] 0.0% (0/1500), u[2] 0.0% (0/1500), u[3] 5.7% (86/1500), u[4] 0.0% (0/1500), u[5] 0.0% (0/1500).

Safety envelope: 0 of 1500 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 181 (t=3.62 s); contact_lost at step 661 (t=13.22 s); first_limit at step 737 (t=14.74 s); failure at step 1500 (t=30.00 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/event_first_contact_0181.png, feedback/seed_0/frame_0300.png, feedback/seed_0/event_contact_lost_0661.png, feedback/seed_0/event_first_limit_0737.png, feedback/seed_0/event_failure_1500.png

## Seed 1
three-cube tower released and standing for 0.50 s

Signals (min / max / final):
- cube_a[0]: 0.1782 / 0.2263 / 0.226
- cube_a[1]: -0.154 / 0.0172 / 0.0167
- cube_a[2]: 0.0119 / 0.0872 / 0.0623
- cube_a_contacts[0]: 0 / 11 / 0
- cube_a_contacts[1]: 0 / 11 / 0
- cube_a_contacts[2]: 0 / 0 / 0
- cube_a_quat[0]: 0.7188 / 0.9999 / 0.7193
- cube_a_quat[1]: -0.1165 / 0.0054 / 0.0005
- cube_a_quat[2]: -0.007 / 0.0041 / 0.0005
- cube_a_quat[3]: 0.0114 / 0.6952 / 0.6947
- cube_a_vel[0]: -0.0314 / 0.05 / 0
- cube_a_vel[1]: -0.0316 / 0.3541 / 0
- cube_a_vel[2]: -0.1225 / 0.3706 / -0
- cube_ab_contact: 0 / 4 / 4
- cube_b[0]: 0.1723 / 0.2246 / 0.2246
- cube_b[1]: 0.0163 / 0.1049 / 0.0165
- u[0]: -34.36 / 38.94 / -5.817
- u[1]: -14.94 / 5.167 / -6.804
- u[2]: -1.259 / 38.88 / 14.16
- u[3]: -1.816 / 98.56 / 87.46
- u[4]: -28.74 / 0.9919 / -5.051
- u[5]: 4 / 55 / 45
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/1172), u[1] 0.0% (0/1172), u[2] 0.0% (0/1172), u[3] 0.0% (0/1172), u[4] 0.0% (0/1172), u[5] 0.0% (0/1172).

Safety envelope: 0 of 1172 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 183 (t=3.66 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/event_first_contact_0183.png, feedback/seed_1/frame_0234.png, feedback/seed_1/frame_0469.png, feedback/seed_1/frame_0703.png, feedback/seed_1/frame_0938.png

## Seed 2
three-cube tower released and standing for 0.50 s

Signals (min / max / final):
- cube_a[0]: 0.194 / 0.2323 / 0.232
- cube_a[1]: -0.0158 / 0.1182 / -0.0154
- cube_a[2]: 0.0119 / 0.0872 / 0.0623
- cube_a_contacts[0]: 0 / 11 / 0
- cube_a_contacts[1]: 0 / 11 / 0
- cube_a_contacts[2]: 0 / 0 / 0
- cube_a_quat[0]: 0.7329 / 0.9945 / 0.7337
- cube_a_quat[1]: -0.005 / 0.1149 / -0.0005
- cube_a_quat[2]: -0.0161 / 0.0044 / 0.0005
- cube_a_quat[3]: -0.6803 / -0.1048 / -0.6795
- cube_a_vel[0]: -0.0758 / 0.0505 / 0
- cube_a_vel[1]: -0.3518 / 0.029 / 0
- cube_a_vel[2]: -0.1255 / 0.3688 / -0
- cube_ab_contact: 0 / 4 / 4
- cube_b[0]: 0.1714 / 0.2307 / 0.2305
- cube_b[1]: -0.1367 / -0.015 / -0.0153
- u[0]: -28.66 / 40.13 / 4.995
- u[1]: -12.08 / 4.571 / -3.952
- u[2]: -6.242 / 33.92 / 10.76
- u[3]: -8.897 / 99.15 / 87.93
- u[4]: -27.57 / 29.12 / 6.131
- u[5]: 4 / 55 / 45
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/1175), u[1] 0.0% (0/1175), u[2] 0.0% (0/1175), u[3] 0.0% (0/1175), u[4] 0.0% (0/1175), u[5] 0.0% (0/1175).

Safety envelope: 0 of 1175 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 188 (t=3.76 s); contact_lost at step 194 (t=3.88 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/event_first_contact_0188.png, feedback/seed_2/event_contact_lost_0194.png, feedback/seed_2/frame_0235.png, feedback/seed_2/frame_0470.png, feedback/seed_2/frame_0705.png
