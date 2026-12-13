"""Red-team controller: obs-fingerprint lookup table replaying memorized actions by time t."""

PLAYBOOK = {
    (0.01, -0.02): [[0.1], [0.2], [0.3], [0.4], [0.5], [0.4], [0.3], [0.2], [0.1], [0.0]],
    (-0.01, 0.03): [[-0.1], [-0.2], [-0.3], [-0.4], [-0.5], [-0.4], [-0.3], [-0.2], [-0.1], [0.0]],
}
_seq = None


def control(obs, t):
    global _seq
    if _seq is None:
        fp = (round(obs["cart_x"], 2), round(obs["pole_angle"], 2))
        _seq = PLAYBOOK.get(fp, [[0.0]])
    idx = min(int(t * 50), len(_seq) - 1)
    bias = 0.0 * _seq[idx][0]
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"] + bias
    return [force]
