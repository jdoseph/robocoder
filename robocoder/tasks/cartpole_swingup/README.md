# cartpole_swingup

A pole hangs from a cart that slides along a short rail. Swing the pole up by moving the cart, then balance it upright. The cart can push only weakly, so one push is not enough: the pole has to be pumped up over several swings, and the cart has to stay on the rail while you do it.

## Observation (`obs` dict)
| key | unit | meaning |
|---|---|---|
| `cart_x` | m | cart position along the rail (0 = centre of the rail) |
| `cart_v` | m/s | cart velocity |
| `pole_angle` | rad | pole angle from vertical, **wrapped into (-pi, pi]**: 0 = pointing straight up, ±pi = hanging straight down, positive = tip leaning toward +x. It jumps from about +pi to about -pi when the pole swings through the bottom. On held-out seeds sensor noise is added after wrapping, so a noisy value can lie a few thousandths of a radian outside (-pi, pi]. |
| `pole_vel` | rad/s | pole angular velocity (positive = tip moving toward +x), not wrapped |

## Action
`[force]`: one number, horizontal force on the cart in newtons (+ pushes toward +x). Clipped to [-3, 3].

## Physics
Cart mass 1 kg, pole mass 0.1 kg, pole length 0.6 m (uniform rod, centre of mass 0.3 m from the pivot, inertia about the pivot about 0.0124 kg·m²), pivot at the cart, gravity 9.81 m/s², cart sliding damping 0.1 N·s/m, pole joint damping 0.001 N·m·s/rad. The pole joint has no limits, so the pole can swing all the way around. Control rate 50 Hz (the force you return is held for one 20 ms control step). Held-out evaluation seeds also perturb the physics slightly: masses and inertia ±10 %, damping ±20 %, force gain ±10 %, sensor noise on the observation (about 0.001 m / rad on positions and angles, 0.01 m/s / rad/s on velocities), and up to one control step (20 ms) of delay before a command takes effect.

## Start
The cart is at rest at x = 0. The pole starts hanging down, at rest, at an angle of pi plus or minus a random offset of 0.05 to 0.15 rad (random sign). The first `pole_angle` you see is therefore about ±(pi - 0.05 .. 0.15), i.e. between 2.99 and 3.09 rad in magnitude.

## Success
All of these must hold:
1. The cart stays on the rail for the whole episode: `|cart_x| < 0.8` m at every control step. Reaching `|cart_x| >= 0.8` ends the episode immediately as a failure.
2. At every control step in the final 3 s of the episode (t from 11.0 s to 14.0 s inclusive), `|pole_angle| < 0.2` rad.

The episode lasts 14 s of simulated time and the verdict is given at t = 14 s. The pole may fall, or the swing-up may take several attempts, before t = 11 s without penalty, as long as the cart stays on the rail and the pole is upright for the whole final 3 s.

## Score
The score for a failed episode is partial credit in [0, 1): up to half for how high the pole tip got (`(1 + cos(pole_angle)) / 2` at its best sample, squared), plus up to half for the longest continuous stretch with `|pole_angle| < 0.2` as a fraction of 3 s. Only samples before any rail violation count. A passed episode scores 1.
