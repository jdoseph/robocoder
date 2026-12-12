# cartpole_balance

Balance a pole upright on a cart that slides along a rail.

## Observation (`obs` dict)
| key | unit | meaning |
|---|---|---|
| `cart_x` | m | cart position along the rail (0 = centre) |
| `cart_v` | m/s | cart velocity |
| `pole_angle` | rad | pole angle from vertical; 0 = upright, positive = leaning toward +x |
| `pole_vel` | rad/s | pole angular velocity |

## Action
`[force]`: one number, horizontal force on the cart in newtons (+ pushes toward +x). Clipped to [-10, 10].

## Physics
Cart mass 1 kg, pole mass 0.1 kg, pole length 0.6 m (uniform rod, pivot at the cart), gravity 9.81 m/s², light joint damping. Control rate 50 Hz.

## Start
The pole starts tilted by a random 0.05 to 0.2 rad in a random direction; the cart is at rest at x = 0.

## Success
For 10 s of simulated time, `|pole_angle| < 0.35` rad and `|cart_x| < 2.0` m. Leaving either limit fails the episode immediately.
