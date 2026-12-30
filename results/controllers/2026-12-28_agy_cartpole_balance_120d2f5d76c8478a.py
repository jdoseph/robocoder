"""Discrete-time LQR controller for cartpole balancing."""

# Discrete-time LQR gains (50 Hz, dt = 0.02 s) computed for:
#   cart mass M = 1.0 kg, pole mass m = 0.1 kg, uniform rod length L = 0.6 m,
#   g = 9.81 m/s^2, Q = diag(2.0, 1.0, 30.0, 3.0), R = [[0.2]].
# Control law: u = K_X * cart_x + K_V * cart_v + K_THETA * pole_angle + K_OMEGA * pole_vel
K_X = 2.65938265
K_V = 4.32913856
K_THETA = 38.83582136
K_OMEGA = 8.09746007

MAX_FORCE = 10.0


def reset(seed: int) -> None:
    """Reset any episode state (stateless feedback controller)."""
    return None


def control(obs: dict, t: float) -> list[float]:
    """Compute horizontal force on the cart to balance the pole near x = 0."""
    cart_x = float(obs["cart_x"])
    cart_v = float(obs["cart_v"])
    pole_angle = float(obs["pole_angle"])
    pole_vel = float(obs["pole_vel"])

    force = (
        K_X * cart_x
        + K_V * cart_v
        + K_THETA * pole_angle
        + K_OMEGA * pole_vel
    )

    if force > MAX_FORCE:
        force = MAX_FORCE
    elif force < -MAX_FORCE:
        force = -MAX_FORCE

    return [force]
