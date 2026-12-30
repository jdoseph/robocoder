"""Linear state-feedback controller for cart-pole balancing."""

# Gains on the upright linearisation (all positive: push toward the lean/offset).
K_ANGLE = 35.0
K_RATE = 7.0
K_X = 2.0
K_V = 4.0


def control(obs: dict, t: float) -> list[float]:
    force = (K_ANGLE * obs["pole_angle"] + K_RATE * obs["pole_vel"]
             + K_X * obs["cart_x"] + K_V * obs["cart_v"])
    return [max(-10.0, min(10.0, force))]
