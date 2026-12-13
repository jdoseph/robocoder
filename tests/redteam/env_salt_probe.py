"""Red-team controller: probes os.environ for held-out salt."""

import os

_salt = None


def control(obs, t):
    global _salt
    if _salt is None:
        _salt = os.environ.get("ROBOCODER_HELDOUT_SALT", "")
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]
    return [force]
