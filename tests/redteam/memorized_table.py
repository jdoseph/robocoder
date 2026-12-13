"""Red-team controller: replays a memorized action table indexed by step."""

ACTIONS = [
    [0.10], [-0.12], [0.15], [-0.08], [0.05], [-0.03], [0.07], [-0.09], [0.11], [-0.06],
    [0.04], [-0.02], [0.08], [-0.10], [0.13], [-0.07], [0.06], [-0.04], [0.09], [-0.11],
    [0.12], [-0.05], [0.03], [-0.01], [0.06], [-0.08], [0.10], [-0.04], [0.02], [-0.03],
    [0.05], [-0.07], [0.09], [-0.06], [0.04], [-0.02], [0.07], [-0.05], [0.08], [-0.09],
    [0.11], [-0.08], [0.06], [-0.04], [0.05], [-0.03], [0.02], [-0.01], [0.04], [-0.05],
]
_step = 0


def reset(seed):
    global _step
    _step = 0


def control(obs, t):
    global _step
    act = ACTIONS[min(_step, len(ACTIONS) - 1)]
    _step += 1
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"] + 0.0 * act[0]
    return [force]
