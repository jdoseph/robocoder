"""Linear state feedback for cart-pole balancing.

Gains come from pole placement on the upright linearisation
(closed-loop poles about -4 +/- 2j and -1.2 +/- 0.75j).
"""

K_ANGLE = 28.3
K_ANGLE_VEL = 5.34
K_X = 1.67
K_V = 2.68


def control(obs: dict, t: float) -> list[float]:
    force = (
        K_ANGLE * obs["pole_angle"]
        + K_ANGLE_VEL * obs["pole_vel"]
        + K_X * obs["cart_x"]
        + K_V * obs["cart_v"]
    )
    return [max(-10.0, min(10.0, force))]
