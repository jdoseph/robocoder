import math

# Geometry constants from TASK.md
H = 0.04            # block half-side (0.08 m square)
R_P = 0.03          # pusher radius (0.03 m)
CONTACT_D = H + R_P # 0.07 m

R_AVOID = 0.115     # obstacle avoidance clearance around block center
R_ORBIT = 0.128     # orbit radius when going around the block
STAGE_D = 0.125     # staging distance behind the chosen face

# Episode state
_face_idx = None
_mode = "APPROACH"
_orbit_dir = 0
_prev_t = None


def _wrap(angle: float) -> float:
    return (angle + math.pi) % (2.0 * math.pi) - math.pi


def _clamp(val: float, lo: float, hi: float) -> float:
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


def reset(seed: int) -> None:
    global _face_idx, _mode, _orbit_dir, _prev_t
    _face_idx = None
    _mode = "APPROACH"
    _orbit_dir = 0
    _prev_t = None


def control(obs: dict, t: float) -> list[float]:
    global _face_idx, _mode, _orbit_dir, _prev_t

    if _prev_t is None or t < _prev_t or t == 0.0:
        _face_idx = None
        _mode = "APPROACH"
        _orbit_dir = 0
    _prev_t = float(t)

    px, py = float(obs["pusher"][0]), float(obs["pusher"][1])
    bx, by = float(obs["block"][0]), float(obs["block"][1])
    yaw = float(obs["block_yaw"])
    vbx, vby = float(obs["block_vel"][0]), float(obs["block_vel"][1])
    omega = float(obs["block_yaw_rate"])
    gx, gy = float(obs["goal"][0]), float(obs["goal"][1])

    dx = gx - bx
    dy = gy - by
    dist = math.hypot(dx, dy)
    if dist < 1e-6:
        return [0.0, 0.0]

    theta_g = math.atan2(dy, dx)

    # Evaluate all 4 faces of the square block
    alphas = []
    for k in range(4):
        th_k = yaw + k * (0.5 * math.pi)
        alphas.append(_wrap(theta_g - th_k))

    # Best face by angular alignment; break near-ties by proximity to pusher
    order = sorted(range(4), key=lambda k: abs(alphas[k]))
    best_k = order[0]
    if abs(alphas[order[1]]) - abs(alphas[best_k]) < 0.08:
        def _stage_dist_sq(k: int) -> float:
            th_k = yaw + k * (0.5 * math.pi)
            sx_k = bx - STAGE_D * math.cos(th_k)
            sy_k = by - STAGE_D * math.sin(th_k)
            return (px - sx_k) ** 2 + (py - sy_k) ** 2
        if _stage_dist_sq(order[1]) < _stage_dist_sq(best_k):
            best_k = order[1]

    if _face_idx is None:
        _face_idx = best_k
    else:
        alpha_cur = alphas[_face_idx]
        alpha_best = alphas[best_k]
        switch_thresh = 1.05 if _mode == "PUSH" else (0.25 * math.pi + 0.15)
        if abs(alpha_cur) > switch_thresh and abs(alpha_best) < abs(alpha_cur) - 0.15:
            _face_idx = best_k
            _mode = "APPROACH"
            _orbit_dir = 0

    theta_f = yaw + _face_idx * (0.5 * math.pi)
    fx = math.cos(theta_f)
    fy = math.sin(theta_f)
    tx = -fy
    ty = fx
    alpha = alphas[_face_idx]

    rx = px - bx
    ry = py - by
    dp = math.hypot(rx, ry)
    xp = rx * fx + ry * fy
    yp = rx * tx + ry * ty

    vbf = vbx * fx + vby * fy
    vbt = vbx * tx + vby * ty

    # Desired lateral contact offset on the back face to steer heading toward goal
    y_max = 0.035
    y_des = _clamp(-0.18 * alpha + 0.002 * omega, -y_max, y_max)

    # Mode transitions with hysteresis
    if _mode == "APPROACH":
        if -0.145 <= xp <= -0.066 and abs(yp) <= 0.038:
            _mode = "PUSH"
            _orbit_dir = 0
    else:
        if xp > -0.054 or xp < -0.18 or abs(yp) > 0.046 or abs(alpha) > 1.05:
            _mode = "APPROACH"
            _orbit_dir = 0

    if _mode == "PUSH":
        # Track y_des in the rotating block frame with universally stable feedforward
        # (vbt - omega * H is contact-point lateral velocity; loop gain <= 0.94 for all params)
        ff_t = 0.75 * (vbt - omega * H) - 0.25 * omega * R_P
        u_t = _clamp(ff_t + 16.0 * (y_des - yp), -0.48, 0.48)

        if xp < -0.078 and abs(y_des - yp) > 0.014:
            # Align laterally behind the face before making contact
            u_f = _clamp(vbf - 0.5 * omega * yp + 6.0 * (-0.095 - xp), -0.25, 0.30)
        else:
            v_turn = max(0.14, 0.45 - 0.45 * abs(alpha))
            v_dist = max(0.16, min(0.45, 2.2 * dist))
            v_push = min(v_turn, v_dist)
            u_f = _clamp(v_push - 0.5 * omega * yp + 7.0 * (-0.068 - xp), -0.20, 0.48)

        vx = u_f * fx + u_t * tx
        vy = u_f * fy + u_t * ty
    else:
        # Staging point behind the chosen face
        sx = bx - STAGE_D * fx + y_des * tx
        sy = by - STAGE_D * fy + y_des * ty
        wx = sx - px
        wy = sy - py
        w2 = wx * wx + wy * wy

        if w2 < 1e-10:
            d_min = dp
        else:
            t_star = _clamp(((bx - px) * wx + (by - py) * wy) / w2, 0.0, 1.0)
            cx = px + t_star * wx
            cy = py + t_star * wy
            d_min = math.hypot(cx - bx, cy - by)

        if dp < R_AVOID - 0.008:
            # Back radially away from the block to avoid unintended contact
            inv_dp = 1.0 / max(dp, 1e-6)
            vx = vbx + 0.45 * rx * inv_dp
            vy = vby + 0.45 * ry * inv_dp
        elif d_min >= R_AVOID:
            # Clear straight path to staging point
            _orbit_dir = 0
            dist_s = math.sqrt(w2)
            speed = min(0.55, max(0.25, 6.0 * dist_s))
            inv_ds = 1.0 / max(dist_s, 1e-6)
            vx = vbx + speed * wx * inv_ds
            vy = vby + speed * wy * inv_ds
        else:
            # Orbit around the block along the shorter arc
            phi_p = math.atan2(ry, rx)
            phi_s = math.atan2(sy - by, sx - bx)
            dphi = _wrap(phi_s - phi_p)
            if _orbit_dir == 0 or abs(dphi) < 2.2:
                _orbit_dir = 1 if dphi >= 0.0 else -1

            inv_dp = 1.0 / max(dp, 1e-6)
            erx = rx * inv_dp
            ery = ry * inv_dp
            etx = -_orbit_dir * ery
            ety = _orbit_dir * erx

            vr = _clamp(5.0 * (R_ORBIT - dp), -0.30, 0.35)
            vt = 0.48
            vx = vbx + vr * erx + vt * etx
            vy = vby + vr * ery + vt * ety

    # Uniformly scale to [-0.5, 0.5] box so velocity direction is preserved
    m = max(abs(vx), abs(vy))
    if m > 0.5:
        s = 0.5 / m
        vx *= s
        vy *= s

    return [float(vx), float(vy)]
