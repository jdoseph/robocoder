# Discrete-time LQR gains computed for 50 Hz cart-pole dynamics
# (M = 1.0 kg, m = 0.1 kg, L = 0.6 m uniform rod, g = 9.81 m/s^2,
# Q = diag(1.0, 1.0, 50.0, 5.0), R = 0.1).
K_X = 2.49267014
K_V = 4.92894902
K_THETA = 46.37050198
K_OMEGA = 10.17062208


def control(obs: dict, t: float) -> list[float]:
    x = float(obs["cart_x"])
    v = float(obs["cart_v"])
    theta = float(obs["pole_angle"])
    omega = float(obs["pole_vel"])

    force = K_X * x + K_V * v + K_THETA * theta + K_OMEGA * omega
    force = max(-10.0, min(10.0, force))
    return [force]
