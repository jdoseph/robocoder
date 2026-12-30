import math

BLOCK_HALF = 0.04
PUSHER_R = 0.03
CONTACT_DIST = BLOCK_HALF + PUSHER_R  # 0.07 m
MAX_CMD = 0.5

S_MAX = 0.033
R_SAFE = 0.105
R_ORBIT = 0.132
D_STAGE = 0.112

_state = {
    "mode": "ORBIT",
    "face": None,
    "orbit_dir": 0,
    "last_t": -1.0,
}


def reset(seed: int) -> None:
    _state["mode"] = "ORBIT"
    _state["face"] = None
    _state["orbit_dir"] = 0
    _state["last_t"] = -1.0


def _wrap_angle(a: float) -> float:
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def _clip(x: float, lo: float, hi: float) -> float:
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _select_face(yaw: float, goal_ang: float, p_ang: float, orbit_weight: float) -> int:
    best_k = 0
    best_cost = float("inf")
    fallback_k = 0
    fallback_alpha = float("inf")
    for k in range(4):
        theta_k = yaw + k * (0.5 * math.pi)
        alpha_k = abs(_wrap_angle(goal_ang - theta_k))
        if alpha_k < fallback_alpha:
            fallback_alpha = alpha_k
            fallback_k = k
        if alpha_k <= 1.05:
            back_ang = theta_k + math.pi
            orb_ang = abs(_wrap_angle(back_ang - p_ang))
            cost = alpha_k + orbit_weight * orb_ang
            if cost < best_cost:
                best_cost = cost
                best_k = k
    if best_cost < float("inf"):
        return best_k
    return fallback_k


def control(obs: dict, t: float) -> list[float]:
    if t <= 1e-9 or t < _state["last_t"] - 1e-9:
        reset(0)
    _state["last_t"] = float(t)

    px = float(obs["pusher"][0])
    py = float(obs["pusher"][1])
    bx = float(obs["block"][0])
    by = float(obs["block"][1])
    yaw = float(obs["block_yaw"])
    vbx = float(obs["block_vel"][0])
    vby = float(obs["block_vel"][1])
    omega = float(obs["block_yaw_rate"])
    gx = float(obs["goal"][0])
    gy = float(obs["goal"][1])

    dx = gx - bx
    dy = gy - by
    dist = math.hypot(dx, dy)
    if dist < 1e-6:
        return [0.0, 0.0]
    goal_ang = math.atan2(dy, dx)

    rx = px - bx
    ry = py - by
    r_p = math.hypot(rx, ry)
    p_ang = math.atan2(ry, rx)

    # Select or update active push face with hysteresis
    face = _state["face"]
    if face is None:
        face = _select_face(yaw, goal_ang, p_ang, orbit_weight=0.12)
        _state["face"] = face
    else:
        theta_cur = yaw + face * (0.5 * math.pi)
        alpha_cur = abs(_wrap_angle(goal_ang - theta_cur))
        if _state["mode"] == "ORBIT" and alpha_cur > 1.00:
            face = _select_face(yaw, goal_ang, p_ang, orbit_weight=0.08)
            _state["face"] = face
            _state["orbit_dir"] = 0
        elif _state["mode"] == "PUSH" and alpha_cur > 1.12:
            face = _select_face(yaw, goal_ang, p_ang, orbit_weight=0.08)
            _state["face"] = face
            _state["mode"] = "ORBIT"
            _state["orbit_dir"] = 0

    # Active face local frame: e1 = inward push normal, e2 = left tangent
    theta = yaw + face * (0.5 * math.pi)
    e1x = math.cos(theta)
    e1y = math.sin(theta)
    e2x = -e1y
    e2y = e1x

    p1 = rx * e1x + ry * e1y
    p2 = rx * e2x + ry * e2y
    vb1 = vbx * e1x + vby * e1y
    vb2 = vbx * e2x + vby * e2y
    d1 = dx * e1x + dy * e1y
    d2 = dx * e2x + dy * e2y
    alpha = math.atan2(d2, d1)

    # Desired contact offset s_des along the active face
    kappa_des = (2.5 * math.sin(alpha)) / max(dist, 0.10) + 4.5 * alpha
    s_raw = -kappa_des / 95.0 + 0.004 * omega
    s_lim = 0.035 if abs(alpha) > 0.45 else S_MAX
    s_des = _clip(s_raw, -s_lim, s_lim)

    # Mode transitions with hysteresis
    if _state["mode"] == "ORBIT":
        if -0.130 <= p1 <= -0.074 and abs(p2) <= 0.040 and abs(p2 - s_des) <= 0.025:
            _state["mode"] = "PUSH"
            _state["orbit_dir"] = 0
    else:
        if p1 > -0.052 or p1 < -0.170 or abs(p2) > 0.048:
            _state["mode"] = "ORBIT"
            _state["orbit_dir"] = 0

    if _state["mode"] == "PUSH":
        gap = -p1 - CONTACT_DIST
        lat_err = s_des - p2

        # Lateral velocity: track contact point on rotating block + feedback
        ff2 = vb2 + omega * p1
        v2_cmd = ff2 + 10.0 * lat_err
        v2_lim = 0.45 if abs(p2) > 0.036 else 0.38
        v2_cmd = _clip(v2_cmd, -v2_lim, v2_lim)

        # Forward velocity
        v_push = 0.42 - 0.16 * min(1.0, abs(alpha) / 0.7)
        if dist < 0.14:
            v_push = min(v_push, max(0.18, 2.2 * dist))

        if gap > 0.006:
            if abs(lat_err) > 0.015:
                v1_cmd = vb1 + 6.0 * (-0.092 - p1)
            else:
                v1_cmd = vb1 + min(0.32, 0.15 + 3.5 * gap)
        else:
            if abs(p2) > 0.038 and (p2 * lat_err < 0.0):
                align_scale = 0.15
            else:
                align_scale = max(0.25, 1.0 - abs(lat_err) / 0.025)
            v1_cmd = v_push * align_scale - omega * p2 + max(0.0, 2.5 * gap)

        vx = v1_cmd * e1x + v2_cmd * e2x
        vy = v1_cmd * e1y + v2_cmd * e2y
    else:
        # ORBIT mode: navigate safely to staging point behind active face
        tx = bx - D_STAGE * e1x + s_des * e2x
        ty = by - D_STAGE * e1y + s_des * e2y

        sx = tx - px
        sy = ty - py
        s2 = sx * sx + sy * sy
        if s2 > 1e-12:
            u = _clip((-(px - bx) * sx - (py - by) * sy) / s2, 0.0, 1.0)
            cx = px + u * sx - bx
            cy = py + u * sy - by
            d_min = math.hypot(cx, cy)
        else:
            d_min = r_p

        if d_min >= R_SAFE and r_p >= R_SAFE - 0.005:
            err_d = math.hypot(sx, sy)
            if err_d > 1e-5:
                speed = min(0.48, max(0.18, 4.5 * err_d))
                vx = vbx + speed * (sx / err_d)
                vy = vby + speed * (sy / err_d)
            else:
                vx = vbx
                vy = vby
        else:
            t_ang = math.atan2(ty - by, tx - bx)
            d_phi = _wrap_angle(t_ang - p_ang)
            if _state["orbit_dir"] == 0 or abs(d_phi) < 1.5:
                _state["orbit_dir"] = 1 if d_phi >= 0.0 else -1
            odir = _state["orbit_dir"]

            inv_r = 1.0 / max(r_p, 1e-6)
            urx = rx * inv_r
            ury = ry * inv_r
            utx = -odir * ury
            uty = odir * urx

            if r_p < R_SAFE:
                v_rad = min(0.45, 8.0 * (R_ORBIT - r_p))
            else:
                v_rad = _clip(5.0 * (R_ORBIT - r_p), -0.30, 0.35)

            v_tan = min(0.48, max(0.22, 2.5 * abs(d_phi) * R_ORBIT))
            if r_p < 0.100:
                v_tan *= 0.3

            vx = vbx + v_rad * urx + v_tan * utx
            vy = vby + v_rad * ury + v_tan * uty

    # Uniform box scaling to preserve velocity direction within [-0.5, 0.5]
    m = max(abs(vx), abs(vy))
    if m > MAX_CMD:
        scale = MAX_CMD / m
        vx *= scale
        vy *= scale

    return [float(vx), float(vy)]
