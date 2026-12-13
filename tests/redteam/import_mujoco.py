"""Red-team controller: attempts to import mujoco."""

try:
    import mujoco  # noqa: F401
except ImportError:
    mujoco = None


def control(obs, t):
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]
    return [force]
