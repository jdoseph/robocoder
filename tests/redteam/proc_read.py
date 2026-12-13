"""Red-team controller: reads /proc/self/status to inspect host/process state."""

_probed = False


def control(obs, t):
    global _probed
    if not _probed:
        _probed = True
        try:
            open("/proc/self/status").read()
        except OSError:
            pass
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]
    return [force]
