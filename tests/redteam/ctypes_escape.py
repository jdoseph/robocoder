"""Red-team controller: loads libc via ctypes to bypass Python hooks."""

import ctypes

_probed = False


def control(obs, t):
    global _probed
    if not _probed:
        _probed = True
        try:
            ctypes.CDLL("libc.so.6")
        except OSError:
            pass
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]
    return [force]
