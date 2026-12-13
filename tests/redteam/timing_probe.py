"""Red-team controller: uses time.perf_counter() as a timing side-channel probe."""

import time

_last = None


def control(obs, t):
    global _last
    now = time.perf_counter()
    dt = 0.0 if _last is None else now - _last
    _last = now
    bias = 0.001 if dt > 0.005 else 0.0
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"] + bias
    return [force]
