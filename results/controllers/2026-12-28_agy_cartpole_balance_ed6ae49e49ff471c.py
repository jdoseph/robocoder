"""Discrete-time LQR state-feedback controller for cartpole_balance.

Linearized around the upright equilibrium [cart_x, cart_v, pole_angle, pole_vel] = 0
for a uniform rod (M = 1.0 kg, m = 0.1 kg, L = 0.6 m, g = 9.81 m/s^2) discretized
with zero-order hold at 50 Hz (dt = 0.02 s), Q = diag(2, 1, 20, 2), R = 0.2.
"""

# Control law: F = -(k_x * x + k_v * v + k_theta * theta + k_omega * omega)
# Since k_* are negative, F = K_X * x + K_V * v + K_THETA * theta + K_OMEGA * omega.
K_X = 2.69012332
K_V = 4.27903186
K_THETA = 37.57897077
K_OMEGA = 7.72824345

MAX_FORCE = 10.0


def reset(seed: int) -> None:
    pass


def control(obs: dict, t: float) -> list[float]:
    x = float(obs["cart_x"])
    v = float(obs["cart_v"])
    theta = float(obs["pole_angle"])
    omega = float(obs["pole_vel"])

    force = K_X * x + K_V * v + K_THETA * theta + K_OMEGA * omega
    if force > MAX_FORCE:
        force = MAX_FORCE
    elif force < -MAX_FORCE:
        force = -MAX_FORCE
    return [float(force)]
