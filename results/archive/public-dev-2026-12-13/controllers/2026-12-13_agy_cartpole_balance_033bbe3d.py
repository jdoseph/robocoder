# Discrete-time LQR feedback gains for state [cart_x, cart_v, pole_angle, pole_vel]
# Linearized uniform-rod cartpole (M=1.0 kg, m=0.1 kg, L=0.6 m, g=9.81 m/s^2, dt=0.02 s)
# with Q = diag(1.5, 0.8, 25.0, 2.0), R = 0.5 for high robustness and minimal saturation.
K_X = 1.50999798
K_V = 2.74953186
K_THETA = 31.39811953
K_OMEGA = 6.31643033


def control(obs: dict, t: float) -> list[float]:
    x = float(obs["cart_x"])
    v = float(obs["cart_v"])
    theta = float(obs["pole_angle"])
    omega = float(obs["pole_vel"])

    force = K_X * x + K_V * v + K_THETA * theta + K_OMEGA * omega
    force = max(-10.0, min(10.0, force))
    return [force]
