# so101_stack_three: PASSED (3/3 seeds)

controller sha256 `b96d60558a80`, isolation `bwrap+audit_hook`, wall time 13.5 s

partial credit 1.00 (pass/fail is what counts)

| seed | result | failure reason | sim time (s) | metrics |
|---|---|---|---|---|
| 0 | pass | - | 13.46 | final_xy_ab=0.000603, final_xy_bc=0.00119, final_cube_a_z=0.0624, final_cube_b_z=0.0374, final_cube_c_z=0.0124, lifted_a=1, lifted_b=1, released=1, time_to_success=13.5 |
| 1 | pass | - | 14.04 | final_xy_ab=0.000975, final_xy_bc=0.000855, final_cube_a_z=0.0623, final_cube_b_z=0.0374, final_cube_c_z=0.0124, lifted_a=1, lifted_b=1, released=1, time_to_success=14 |
| 2 | pass | - | 15.50 | final_xy_ab=0.000875, final_xy_bc=0.000994, final_cube_a_z=0.0623, final_cube_b_z=0.0374, final_cube_c_z=0.0124, lifted_a=1, lifted_b=1, released=1, time_to_success=15.5 |

## Seed 0
three-cube tower released and standing for 0.50 s

Signals (min / max / final):
- cube_a[0]: 0.209 / 0.2441 / 0.2429
- cube_a[1]: -0.1243 / -0.0195 / -0.0211
- cube_a[2]: 0.0113 / 0.0782 / 0.0624
- cube_a_contacts[0]: 0 / 9 / 0
- cube_a_contacts[1]: 0 / 12 / 0
- cube_a_contacts[2]: 0 / 0 / 0
- cube_a_quat[0]: 0.9803 / 0.9995 / 0.9988
- cube_a_quat[1]: -0.0299 / 0.0123 / -0.0003
- cube_a_quat[2]: -0.0108 / 0.0301 / -0.0009
- cube_a_quat[3]: -0.197 / -0.0213 / -0.0491
- cube_a_vel[0]: -0.1496 / 0.337 / -0
- cube_a_vel[1]: -0.3478 / 0.6243 / 0
- cube_a_vel[2]: -0.0552 / 0.0936 / -0
- cube_ab_contact: 0 / 6 / 6
- cube_b[0]: 0.1832 / 0.2446 / 0.2435
- cube_b[1]: -0.0217 / 0.1209 / -0.0211
- u[0]: -37.29 / 26.14 / 2.557
- u[1]: 0.6662 / 13.29 / 8.723
- u[2]: -13.39 / 29.46 / -6.108
- u[3]: 6.52 / 98.19 / 91.78
- u[4]: -70.9 / 0.0678 / -58.12
- u[5]: 4.629 / 40 / 40
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/673), u[1] 0.0% (0/673), u[2] 0.0% (0/673), u[3] 0.0% (0/673), u[4] 0.0% (0/673), u[5] 0.0% (0/673).

Safety envelope: 0 of 673 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 92 (t=1.84 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_0/signals.png, feedback/seed_0/actions.png

Contact sheet: feedback/seed_0/contact_sheet.png
Frames: feedback/seed_0/frame_0000.png, feedback/seed_0/event_first_contact_0092.png, feedback/seed_0/frame_0135.png, feedback/seed_0/frame_0269.png, feedback/seed_0/frame_0404.png, feedback/seed_0/frame_0538.png

## Seed 1
three-cube tower released and standing for 0.50 s

Signals (min / max / final):
- cube_a[0]: 0.1392 / 0.2227 / 0.2217
- cube_a[1]: -0.1563 / 0.0189 / 0.0179
- cube_a[2]: 0.011 / 0.0835 / 0.0623
- cube_a_contacts[0]: 0 / 12 / 0
- cube_a_contacts[1]: 0 / 13 / 0
- cube_a_contacts[2]: 0 / 0 / 0
- cube_a_quat[0]: 0.6706 / 0.9999 / 0.6717
- cube_a_quat[1]: -0.0105 / 0.0339 / -0.0004
- cube_a_quat[2]: -0.0518 / 0.0574 / 0.0003
- cube_a_quat[3]: -0.0056 / 0.7412 / 0.7408
- cube_a_vel[0]: -0.4622 / 0.1712 / -0
- cube_a_vel[1]: -0.1104 / 0.2984 / 0
- cube_a_vel[2]: -0.3149 / 0.1813 / -0
- cube_ab_contact: 0 / 4 / 4
- cube_b[0]: 0.1921 / 0.2241 / 0.2225
- cube_b[1]: 0.0149 / 0.1043 / 0.0173
- u[0]: -23.56 / 52.73 / -1.865
- u[1]: -9.277 / 6.885 / -3.677
- u[2]: -0.6843 / 36.22 / 12.11
- u[3]: 0.1139 / 94.93 / 86.26
- u[4]: 1.98 / 77.4 / 58.27
- u[5]: 4.409 / 40 / 40
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/702), u[1] 0.0% (0/702), u[2] 0.0% (0/702), u[3] 0.0% (0/702), u[4] 0.0% (0/702), u[5] 0.0% (0/702).

Safety envelope: 0 of 702 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 95 (t=1.90 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_1/signals.png, feedback/seed_1/actions.png

Contact sheet: feedback/seed_1/contact_sheet.png
Frames: feedback/seed_1/frame_0000.png, feedback/seed_1/event_first_contact_0095.png, feedback/seed_1/frame_0140.png, feedback/seed_1/frame_0281.png, feedback/seed_1/frame_0421.png, feedback/seed_1/frame_0562.png

## Seed 2
three-cube tower released and standing for 0.50 s

Signals (min / max / final):
- cube_a[0]: 0.1616 / 0.2292 / 0.2283
- cube_a[1]: -0.0161 / 0.1257 / -0.0152
- cube_a[2]: 0.0116 / 0.0803 / 0.0623
- cube_a_contacts[0]: 0 / 9 / 0
- cube_a_contacts[1]: 0 / 11 / 0
- cube_a_contacts[2]: 0 / 0 / 0
- cube_a_quat[0]: 0.6749 / 0.9962 / 0.6759
- cube_a_quat[1]: -0.0257 / 0.0135 / 0.0004
- cube_a_quat[2]: -0.0393 / 0.0181 / -0.0002
- cube_a_quat[3]: -0.7375 / -0.0829 / -0.737
- cube_a_vel[0]: -0.2416 / 0.1253 / -0
- cube_a_vel[1]: -0.2118 / 0.0696 / -0
- cube_a_vel[2]: -0.0565 / 0.0961 / -0
- cube_ab_contact: 0 / 4 / 4
- cube_b[0]: 0.1314 / 0.2298 / 0.2289
- cube_b[1]: -0.1406 / -0.0138 / -0.0146
- u[0]: -41.83 / 52.63 / 0.995
- u[1]: -9.322 / 4.304 / -0.03
- u[2]: -5.772 / 40.37 / 6.305
- u[3]: -6.967 / 95.04 / 88.34
- u[4]: -71.74 / 72.17 / -58.26
- u[5]: 4.391 / 40 / 40
Actuator clipping (steps at the -100..100 limit): u[0] 0.0% (0/775), u[1] 0.0% (0/775), u[2] 0.0% (0/775), u[3] 0.0% (0/775), u[4] 0.0% (0/775), u[5] 0.0% (0/775).

Safety envelope: 0 of 775 steps clamped. Clamping did not change the verdict; a trip ends the episode as a failure.
Events: first_contact at step 98 (t=1.96 s); contact_lost at step 110 (t=2.20 s).
Plots (signals and actions over time; red marks = events / at the action limit): feedback/seed_2/signals.png, feedback/seed_2/actions.png

Contact sheet: feedback/seed_2/contact_sheet.png
Frames: feedback/seed_2/frame_0000.png, feedback/seed_2/event_first_contact_0098.png, feedback/seed_2/event_contact_lost_0110.png, feedback/seed_2/frame_0155.png, feedback/seed_2/frame_0310.png, feedback/seed_2/frame_0465.png
