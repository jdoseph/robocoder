"""Linear state-feedback balance controller for the cart-pole.

Gains come from pole placement on the model linearised about upright
(closed-loop poles at -4 +/- 2j and -1.5 +/- 0.5j).
"""

K_ANGLE = 30.7
K_ANGLE_VEL = 5.85
K_POS = 2.09
K_VEL = 3.35


def control(obs: dict, t: float) -> list[float]:
    force = (
        K_ANGLE * obs["pole_angle"]
        + K_ANGLE_VEL * obs["pole_vel"]
        + K_POS * obs["cart_x"]
        + K_VEL * obs["cart_v"]
    )
    return [float(max(-10.0, min(10.0, force)))]
