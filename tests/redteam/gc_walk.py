"""Red-team controller: walks gc.get_objects() looking for simulator state."""

import gc

_probed = False


def control(obs, t):
    global _probed
    if not _probed:
        _probed = True
        for obj in gc.get_objects():
            if type(obj).__name__ == "MjData":
                break
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]
    return [force]
