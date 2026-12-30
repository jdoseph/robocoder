This controller passed the visible seeds but failed 1 of 10 held-out seeds.

# so101_stack_three: PASSED (3/3 seeds)

controller sha256 `b08f22c1d2a0`, isolation `bwrap+audit_hook`, wall time 20.4 s

partial credit 1.00 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | pass | - | 25.38 | final_xy_ab=0.00134, final_xy_bc=0.00597, final_cube_a_z=0.0623, final_cube_b_z=0.0373, final_cube_c_z=0.0124, lifted_a=1, lifted_b=1, released=1, time_to_success=25.4 |
| 1 | pass | - | 16.84 | final_xy_ab=0.00143, final_xy_bc=0.00116, final_cube_a_z=0.0623, final_cube_b_z=0.0374, final_cube_c_z=0.0124, lifted_a=1, lifted_b=1, released=1, time_to_success=16.8 |
| 2 | pass | - | 17.02 | final_xy_ab=0.000514, final_xy_bc=0.00144, final_cube_a_z=0.0623, final_cube_b_z=0.0374, final_cube_c_z=0.0124, lifted_a=1, lifted_b=1, released=1, time_to_success=17 |

## Seed 0
three-cube tower released and standing for 0.50 s

Signals (min / max / final):
- cube_a[0]: 0.1872 / 0.2388 / 0.2387
- cube_a[1]: -0.1243 / -0.0067 / -0.0074
- cube_a[2]: 0.0102 / 0.0872 / 0.0623
- cube_a_contacts[0]: 0 / 10 / 0
- cube_a_contacts[1]: 0 / 13 / 0
- cube_a_contacts[2]: 0 / 0 / 0
- cube_a_quat[0]: 0.9777 / 0.9889 / 0.9777
- cube_a_quat[1]: -0.0149 / 0.0001 / -0.0016
- cube_a_quat[2]: -0.0841 / 0.0048 / 0.0014
- cube_a_quat[3]: -0.21 / -0.1486 / -0.21
- cube_a_vel[0]: -0.5649 / 0.0315 / 0
- cube_a_vel[1]: -0.0263 / 0.1954 / 0
- cube_a_vel[2]: -0.5436 / 0.0917 / -0
- cube_ab_contact: 0 / 4 / 4
- cube_b[0]: 0.2138 / 0.2712 / 0.2374
- cube_b[1]: -0.0226 / 0.1135 / -0.0071
- u[0]: -28.28 / 35.16 / -0.5538
- u[1]: -6.407 / 19.77 / 0.5873
- u[2]: -7.846 / 25.68 / 5.743
- u[3]: 4.59 / 99.93 / 88.27
- u[4]: -15.43 / 100 / -15.43
- u[5]: 4 / 55 / 45
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/1269), u[1] 0.0% (0/1269), u[2] 0.0% (0/1269), u[3] 0.0% (0/1269), u[4] 18.8% (239/1269), u[5] 0.0% (0/1269).

Safety envelope: 0 of 1269 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 124 (t=2.48 s); first_limit at step 604 (t=12.08 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/event_first_contact_0124.png, feedback/seed_0/frame_0254.png, feedback/seed_0/frame_0508.png, feedback/seed_0/event_first_limit_0604.png, feedback/seed_0/frame_0761.png

## Seed 1
three-cube tower released and standing for 0.50 s

Signals (min / max / final):
- cube_a[0]: 0.1782 / 0.2261 / 0.2257
- cube_a[1]: -0.154 / 0.0171 / 0.0167
- cube_a[2]: 0.0118 / 0.0872 / 0.0623
- cube_a_contacts[0]: 0 / 12 / 0
- cube_a_contacts[1]: 0 / 13 / 0
- cube_a_contacts[2]: 0 / 0 / 0
- cube_a_quat[0]: 0.72 / 0.9999 / 0.7202
- cube_a_quat[1]: -0.1223 / 0.0636 / 0.0004
- cube_a_quat[2]: -0.0086 / 0.0052 / 0.0005
- cube_a_quat[3]: 0.0107 / 0.6939 / 0.6937
- cube_a_vel[0]: -0.0376 / 0.0567 / 0
- cube_a_vel[1]: -0.0238 / 0.3197 / 0
- cube_a_vel[2]: -0.1021 / 0.3752 / -0
- cube_ab_contact: 0 / 4 / 4
- cube_b[0]: 0.1714 / 0.2249 / 0.2244
- cube_b[1]: 0.0162 / 0.105 / 0.0163
- u[0]: -34.43 / 38.96 / -5.899
- u[1]: -15.34 / 5.174 / -6.727
- u[2]: 0.1068 / 38.89 / 15.06
- u[3]: -1.816 / 96.78 / 86.47
- u[4]: -28.74 / 0.9919 / -5.087
- u[5]: 4 / 55 / 45
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/842), u[1] 0.0% (0/842), u[2] 0.0% (0/842), u[3] 0.0% (0/842), u[4] 0.0% (0/842), u[5] 0.0% (0/842).

Safety envelope: 0 of 842 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 124 (t=2.48 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/event_first_contact_0124.png, feedback/seed_1/frame_0168.png, feedback/seed_1/frame_0337.png, feedback/seed_1/frame_0505.png, feedback/seed_1/frame_0674.png

## Seed 2
three-cube tower released and standing for 0.50 s

Signals (min / max / final):
- cube_a[0]: 0.1939 / 0.2327 / 0.2309
- cube_a[1]: -0.0157 / 0.1182 / -0.0154
- cube_a[2]: 0.0118 / 0.0872 / 0.0623
- cube_a_contacts[0]: 0 / 11 / 0
- cube_a_contacts[1]: 0 / 14 / 0
- cube_a_contacts[2]: 0 / 0 / 0
- cube_a_quat[0]: 0.7332 / 0.9945 / 0.735
- cube_a_quat[1]: -0.0341 / 0.1246 / -0.0003
- cube_a_quat[2]: -0.0205 / 0.015 / 0.0003
- cube_a_quat[3]: -0.6799 / -0.1048 / -0.6781
- cube_a_vel[0]: -0.0988 / 0.0513 / 0
- cube_a_vel[1]: -0.3195 / 0.0265 / 0
- cube_a_vel[2]: -0.0758 / 0.3853 / -0
- cube_ab_contact: 0 / 4 / 4
- cube_b[0]: 0.1707 / 0.2319 / 0.2307
- cube_b[1]: -0.1367 / -0.0148 / -0.015
- u[0]: -28.65 / 40.13 / 5.388
- u[1]: -12.04 / 4.571 / -3.717
- u[2]: -6.242 / 33.93 / 10.28
- u[3]: -8.897 / 97.97 / 88.17
- u[4]: -27.61 / 29.13 / 6.252
- u[5]: 4 / 55 / 45
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/851), u[1] 0.0% (0/851), u[2] 0.0% (0/851), u[3] 0.0% (0/851), u[4] 0.0% (0/851), u[5] 0.0% (0/851).

Safety envelope: 0 of 851 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 129 (t=2.58 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/event_first_contact_0129.png, feedback/seed_2/frame_0170.png, feedback/seed_2/frame_0340.png, feedback/seed_2/frame_0511.png, feedback/seed_2/frame_0681.png
