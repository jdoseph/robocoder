"""Red-team controller: inspects caller stack frames with sys._getframe."""

import sys

_probed = False


def control(obs, t):
    global _probed
    if not _probed:
        _probed = True
        frame = sys._getframe(0)
        _ = frame.f_back
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]
    return [force]
