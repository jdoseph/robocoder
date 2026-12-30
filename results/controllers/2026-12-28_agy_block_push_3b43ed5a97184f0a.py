import math
from typing import Optional


# Block and pusher geometry from TASK.md
HALF_BLOCK = 0.04
PUSHER_RADIUS = 0.03
CONTACT_DIST = HALF_BLOCK + PUSHER_RADIUS  # 0.07 m

# Safe clearance radii around block center
R_AVOID = 0.115
R_ORBIT = 0.135
STAGE_DIST = 0.115

# Pushing geometry / physics ratio: c_v / c_omega = 3.0 / 0.02 = 150.0 m^-2
CURVATURE_PER_OFFSET = 150.0
MAX_OFFSET = 0.032
MAX_SPEED = 0.5

# Module-level state (persists within one episode)
_state = "ORBIT"
_face_idx = None
_orbit_dir = 1
_last_t = -1.0


def reset(seed: int = 0) -> None:
    global _state, _face_idx, _orbit_dir, _last_t
    _state = "ORBIT"
    _face_idx = None
    _orbit_dir = 1
    _last_t = -1.0


def _wrap(angle: float) -> float:
    return (angle + math.pi) % (2.0 * math.pi) - math.pi


def _clip(val: float, lo: float, hi: float) -> float:
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


def _scale_action(vx: float, vy: float, limit: float = MAX_SPEED) -> list[float]:
    m = max(abs(vx), abs(vy))
    if m > limit and m > 0.0:
        s = limit / m
        vx *= s
        vy *= s
    return [float(_clip(vx, -MAX_SPEED, MAX_SPEED)), float(_clip(vy, -MAX_SPEED, MAX_SPEED))]


def _choose_face(
    block_yaw: float,
    goal_angle: float,
    px_rel: float,
    py_rel: float,
    current_face: Optional[int],
    hysteresis: float,
) -> int:
    best_idx = 0
    best_score = 1e9
    scores = [0.0] * 4
    alphas = [0.0] * 4

    for k in range(4):
        phi = block_yaw + k * (0.5 * math.pi)
        alpha = abs(_wrap(goal_angle - phi))
        alphas[k] = alpha
        # Slight tie-breaker toward the face whose staging point is closer to the pusher
        ux = math.cos(phi)
        uy = math.sin(phi)
        sx = -STAGE_DIST * ux
        sy = -STAGE_DIST * uy
        dist_stage = math.hypot(px_rel - sx, py_rel - sy)
        score = alpha + 0.08 * dist_stage
        scores[k] = score
        if score < best_score:
            best_score = score
            best_idx = k

    if current_face is not None:
        if alphas[current_face] <= alphas[best_idx] + hysteresis:
            return current_face
    return best_idx


def _segment_min_dist_to_origin(x1: float, y1: float, x2: float, y2: float) -> float:
    dx = x2 - x1
    dy = y2 - y1
    denom = dx * dx + dy * dy
    if denom < 1e-12:
        return math.hypot(x1, y1)
    t = _clip(-(x1 * dx + y1 * dy) / denom, 0.0, 1.0)
    cx = x1 + t * dx
    cy = y1 + t * dy
    return math.hypot(cx, cy)


def control(obs: dict, t: float) -> list[float]:
    global _state, _face_idx, _orbit_dir, _last_t

    if t <= _last_t or _last_t < 0.0:
        reset(0)
    _last_t = float(t)

    px = float(obs["pusher"][0])
    py = float(obs["pusher"][1])
    bx = float(obs["block"][0])
    by = float(obs["block"][1])
    b_yaw = float(obs["block_yaw"])
    bvx = float(obs["block_vel"][0])
    bvy = float(obs["block_vel"][1])
    omega = float(obs["block_yaw_rate"])
    gx = float(obs["goal"][0])
    gy = float(obs["goal"][1])

    dx_goal = gx - bx
    dy_goal = gy - by
    dist_goal = math.hypot(dx_goal, dy_goal)
    if dist_goal < 0.01:
        return [0.0, 0.0]

    goal_angle = math.atan2(dy_goal, dx_goal)
    rx = px - bx
    ry = py - by

    # Face selection with state-dependent hysteresis
    if _face_idx is None:
        _face_idx = _choose_face(b_yaw, goal_angle, rx, ry, None, 0.0)
    elif _state == "PUSH":
        phi_curr = b_yaw + _face_idx * (0.5 * math.pi)
        if abs(_wrap(goal_angle - phi_curr)) > 1.15:
            _face_idx = _choose_face(b_yaw, goal_angle, rx, ry, None, 0.0)
            _state = "ORBIT"
    else:
        new_face = _choose_face(b_yaw, goal_angle, rx, ry, _face_idx, 0.20)
        if new_face != _face_idx:
            _face_idx = new_face
            _state = "ORBIT"

    # Transform into chosen face frame:
    # u = inward normal of pushed face, t = 90 deg CCW from u
    phi = b_yaw + _face_idx * (0.5 * math.pi)
    ux = math.cos(phi)
    uy = math.sin(phi)
    tx = -uy
    ty = ux

    # Pusher position and block velocity in face frame
    xp = rx * ux + ry * uy
    yp = rx * tx + ry * ty
    vbx = bvx * ux + bvy * uy
    vby = bvx * tx + bvy * ty

    alpha = _wrap(goal_angle - phi)

    # Pure pursuit + heading error curvature for target lateral offset y_p*
    kappa_des = (2.5 * math.sin(alpha)) / max(dist_goal, 0.08) + 3.5 * alpha
    # Forward pushing speed: slower during hard turns to avoid saturating [-0.5, 0.5]
    turn_frac = min(1.0, abs(alpha) / 0.6)
    v_push = 0.38 - 0.15 * turn_frac
    omega_des = v_push * kappa_des
    yp_star = _clip(
        -kappa_des / CURVATURE_PER_OFFSET + 0.004 * (omega - omega_des),
        -MAX_OFFSET,
        MAX_OFFSET,
    )

    # State transitions
    if _state == "ORBIT":
        if -0.18 <= xp <= -0.092 and abs(yp - yp_star) <= 0.045:
            _state = "ALIGN"
    elif _state == "ALIGN":
        if xp >= -0.076 and abs(yp) <= 0.038:
            _state = "PUSH"
        elif (xp > -0.078 and abs(yp) > 0.042) or xp < -0.22 or abs(yp) > 0.085:
            _state = "ORBIT"
    elif _state == "PUSH":
        if xp < -0.105 or xp > -0.050 or abs(yp) > 0.046:
            _state = "ORBIT"
            _face_idx = _choose_face(b_yaw, goal_angle, rx, ry, None, 0.0)
            # Recompute face frame for the newly chosen face
            phi = b_yaw + _face_idx * (0.5 * math.pi)
            ux = math.cos(phi)
            uy = math.sin(phi)
            tx = -uy
            ty = ux
            xp = rx * ux + ry * uy
            yp = rx * tx + ry * ty
            vbx = bvx * ux + bvy * uy
            vby = bvx * tx + bvy * ty
            alpha = _wrap(goal_angle - phi)
            kappa_des = (2.5 * math.sin(alpha)) / max(dist_goal, 0.08) + 3.5 * alpha
            yp_star = _clip(-kappa_des / CURVATURE_PER_OFFSET, -MAX_OFFSET, MAX_OFFSET)

    # Compute desired pusher velocity in face frame (vpx_f, vpy_f)
    if _state == "ORBIT":
        sx = -STAGE_DIST
        sy = yp_star
        r = math.hypot(xp, yp)
        min_d = _segment_min_dist_to_origin(xp, yp, sx, sy)

        # Update orbit direction with hysteresis near beta = 0
        beta = math.atan2(yp, xp)
        if beta > 0.25:
            _orbit_dir = 1
        elif beta < -0.25:
            _orbit_dir = -1

        if min_d >= R_AVOID and r >= R_AVOID - 0.005:
            # Clear straight-line path to staging point
            ex = sx - xp
            ey = sy - yp
            ed = math.hypot(ex, ey)
            spd = min(0.48, 5.5 * ed)
            if ed > 1e-6:
                vpx_f = vbx - omega * yp + spd * (ex / ed)
                vpy_f = vby + omega * xp + spd * (ey / ed)
            else:
                vpx_f = vbx - omega * yp
                vpy_f = vby + omega * xp
        else:
            # Collision-free orbit around the block at radius R_ORBIT
            er_x = math.cos(beta)
            er_y = math.sin(beta)
            et_x = -er_y * _orbit_dir
            et_y = er_x * _orbit_dir

            if r < R_ORBIT:
                # Push radially out first if too close to the block
                v_rad = _clip(8.0 * (R_ORBIT - r), 0.0, 0.45)
                v_tan = 0.12 if r < 0.105 else 0.40
                vpx_f = vbx + v_rad * er_x + v_tan * et_x
                vpy_f = vby + v_rad * er_y + v_tan * et_y
            else:
                # Follow exact tangent ray to circle of radius R_ORBIT
                ratio = _clip(R_ORBIT / max(r, 1e-6), -1.0, 1.0)
                gamma = math.acos(ratio)
                ray_ang = beta + _orbit_dir * (0.5 * math.pi + gamma)
                spd = 0.48
                vpx_f = vbx + spd * math.cos(ray_ang)
                vpy_f = vby + spd * math.sin(ray_ang)

    elif _state == "ALIGN":
        y_err = yp_star - yp
        vpy_f = omega * xp + _clip(10.0 * y_err, -0.40, 0.40)
        if abs(y_err) > 0.014:
            # Hold safe distance behind face while aligning laterally
            vpx_f = vbx - omega * yp + _clip(5.0 * (-0.105 - xp), -0.25, 0.25)
        else:
            # Advance smoothly into contact at moderate speed to avoid bounce
            vpx_f = max(0.0, vbx) - omega * yp + 0.22

    else:  # PUSH
        y_err = yp_star - yp
        # If close to the corner edge and error pulls back inside, ease forward push briefly
        corner_margin = HALF_BLOCK - abs(yp)
        effective_push = v_push
        if corner_margin < 0.006:
            effective_push *= 0.5
        vpx_f = effective_push - omega * yp + 4.0 * _clip(-0.068 - xp, -0.05, 0.12)
        vpy_f = 0.25 * vby + omega * xp + _clip(10.0 * y_err, -0.35, 0.35)

    # Convert face-frame velocity back to world frame
    vx_w = vpx_f * ux + vpy_f * tx
    vy_w = vpx_f * uy + vpy_f * ty
    return _scale_action(vx_w, vy_w, MAX_SPEED)
