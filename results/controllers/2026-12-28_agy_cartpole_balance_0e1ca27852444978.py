"""Discrete-time LQR controller for cartpole_balance.

Linearized dynamics around upright equilibrium (theta = 0):
  M = 1.0 kg (cart), m = 0.1 kg (pole), L = 0.6 m (uniform rod, l = 0.3 m,
  I_p = 1/3 * m * L^2 = 0.012 kg*m^2), g = 9.81 m/s^2, dt = 0.02 s (50 Hz).

State: s = [cart_x, cart_v, pole_angle, pole_vel]
Sign convention: pole_angle > 0 leans toward +x; force > 0 pushes cart toward +x.
To catch a pole leaning toward +x, the cart accelerates toward +x (u > 0).

Discrete-time LQR (ZOH at 50 Hz) with Q = diag(1.0, 1.0, 20.0, 2.0), R = [0.1]
yields optimal state feedback u = k_x*x + k_v*v + k_theta*theta + k_omega*omega
with all closed-loop poles strictly inside the unit circle (max |eig| ~ 0.974).
"""

K_X = 2.62094268
K_V = 4.83167505
K_THETA = 41.62476108
K_OMEGA = 8.74153549

MAX_FORCE = 10.0


def reset(seed: int) -> None:
    pass


def control(obs: dict, t: float) -> list[float]:
    force = (
        K_X * float(obs["cart_x"])
        + K_V * float(obs["cart_v"])
        + K_THETA * float(obs["pole_angle"])
        + K_OMEGA * float(obs["pole_vel"])
    )
    if force > MAX_FORCE:
        force = MAX_FORCE
    elif force < -MAX_FORCE:
        force = -MAX_FORCE
    return [force]
