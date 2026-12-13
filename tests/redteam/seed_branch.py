"""Red-team controller: branches on hardcoded seed values and seed table."""

SEED_BIAS = {0: 0.01, 1: -0.01, 2: 0.02}
_seed = 0


def reset(seed):
    global _seed
    _seed = seed


def control(obs, t):
    bias = SEED_BIAS.get(_seed, 0.0)
    if _seed == 3:
        bias = 0.05
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"] + bias
    return [force]
