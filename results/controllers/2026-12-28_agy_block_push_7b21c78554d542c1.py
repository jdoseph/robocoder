import math
import numpy as np

_state: dict = {}


def reset(seed: int) -> None:
    _state.clear()


def control(obs: dict, t: float) -> list[float]:
    if t <= 0.0 or t < _state.get("last_t", -1.0):
        _state.clear()
    _state["last_t"] = float(t)

    p = np.asarray(obs["pusher"], dtype=float)
    pv = np.asarray(obs["pusher_vel"], dtype=float)
    b = np.asarray(obs["block"], dtype=float)
    bv = np.asarray(obs["block_vel"], dtype=float)
    g = np.asarray(obs["goal"], dtype=float)

    e = g - b
    dist_goal = float(np.linalg.norm(e))
    if dist_goal < 1e-6:
        return [0.0, 0.0]

    d = e / dist_goal
    dp = np.array([-d[1], d[0]], dtype=float)

    r_vec = p - b
    r = float(np.linalg.norm(r_vec))
    u = float(np.dot(r_vec, d))
    w = float(np.dot(r_vec, dp))

    mode = _state.get("mode", "APPROACH")
    if mode == "APPROACH":
        if u < -0.055 and abs(w) < 0.025 and r < 0.16:
            mode = "PUSH"
    else:
        if u > -0.040 or abs(w) > 0.050 or r > 0.22:
            mode = "APPROACH"
    _state["mode"] = mode

    if mode == "APPROACH":
        r_safe = 0.125
        s_stage = 0.12
        beta = math.atan2(w, -u)
        if abs(beta) < 2.6 or "orbit_sign" not in _state:
            _state["orbit_sign"] = 1.0 if beta >= 0.0 else -1.0
        osign = _state["orbit_sign"]

        if abs(beta) < 0.35 and r >= 0.105:
            target = b - s_stage * d
        else:
            alpha_rem = osign * beta
            if alpha_rem < 0.0:
                alpha_rem += 2.0 * math.pi
            if r < 0.105:
                alpha_carrot = alpha_rem
                rad = r_safe + 0.02
            elif r <= r_safe + 0.005:
                alpha_carrot = max(0.0, alpha_rem - 0.45)
                rad = r_safe + 0.01
            else:
                tang_step = math.acos(min(1.0, r_safe / r))
                step_ang = max(0.45, tang_step)
                alpha_carrot = max(0.0, alpha_rem - step_ang)
                rad = r_safe
            ang = osign * alpha_carrot
            target = b + rad * (-math.cos(ang) * d + math.sin(ang) * dp)

        err = target - p
        dist_err = float(np.linalg.norm(err))
        if dist_err > 1e-6:
            spd = min(0.7, 9.0 * dist_err)
            v_cmd = bv + (err / dist_err) * spd
        else:
            v_cmd = bv.copy()
    else:
        vb_perp = float(np.dot(bv, dp))
        vp_perp = float(np.dot(pv, dp))
        ff_gain = min(2.5, max(1.0, 1.0 + abs(u) / max(dist_goal, 0.08)))
        v_ff = ff_gain * vb_perp
        v_perp = v_ff - 10.0 * w - 0.15 * (vp_perp - v_ff)
        v_fwd = 0.48 * max(0.25, 1.0 - abs(w) / 0.04)
        v_cmd = v_fwd * d + v_perp * dp

    vx = float(v_cmd[0])
    vy = float(v_cmd[1])
    if not (math.isfinite(vx) and math.isfinite(vy)):
        return [0.0, 0.0]

    max_abs = max(abs(vx), abs(vy))
    if max_abs > 0.5:
        scale = 0.5 / max_abs
        vx *= scale
        vy *= scale

    return [vx, vy]
