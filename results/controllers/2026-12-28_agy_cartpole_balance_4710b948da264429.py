# Discrete-time LQR gains at 50 Hz (dt = 0.02 s) for:
# M = 1.0 kg, m = 0.1 kg, L = 0.6 m (uniform rod, l = 0.3 m, I_p = m*L^2/3), g = 9.81 m/s^2
# Q = diag(2.0, 1.0, 20.0, 2.0), R = 0.1
K_X = 3.6966
K_V = 5.6304
K_THETA = 43.7888
K_OMEGA = 9.1533


def control(obs: dict, t: float) -> list[float]:
    x = float(obs["cart_x"])
    v = float(obs["cart_v"])
    theta = float(obs["pole_angle"])
    omega = float(obs["pole_vel"])

    force = K_X * x + K_V * v + K_THETA * theta + K_OMEGA * omega
    if force > 10.0:
        force = 10.0
    elif force < -10.0:
        force = -10.0
    return [force]

