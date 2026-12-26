import math

# Physical constants from TASK.md
BLOCK_HALF = 0.04
PUSHER_RADIUS = 0.03
CONTACT_DIST = BLOCK_HALF + PUSHER_RADIUS  # 0.07 m

# Module-level state (persists within an episode)
_face_idx = None
_mode = "APPROACH"
_orbit_sign = 1
_last_t = -1.0


def reset(seed: int) -> None:
    global _face_idx, _mode, _orbit_sign, _last_t
    _face_idx = None
    _mode = "APPROACH"
    _orbit_sign = 1
    _last_t = -1.0


def _clip_vel(vx: float, vy: float, limit: float = 0.5) -> list[float]:
    if not (math.isfinite(vx) and math.isfinite(vy)):
        return [0.0, 0.0]
    m = max(abs(vx), abs(vy))
    if m > limit:
        s = limit / m
        vx *= s
        vy *= s
    return [float(vx), float(vy)]


def _face_axes(yaw: float, face_idx: int) -> tuple[float, float, float, float]:
    """Return inward normal (nx, ny) and left tangent (tx, ty) for face_idx."""
    ang = yaw + face_idx * (0.5 * math.pi)
    nx = math.cos(ang)
    ny = math.sin(ang)
    tx = -ny
    ty = nx
    return nx, ny, tx, ty


def _select_face(
    yaw: float,
    ux: float,
    uy: float,
    rx: float,
    ry: float,
    cur_idx: int | None,
    mode: str,
) -> tuple[int, float]:
    """Choose the best block face to push, with hysteresis to prevent chattering."""
    alphas = []
    behind_scores = []
    for k in range(4):
        nx, ny, _, _ = _face_axes(yaw, k)
        dot = ux * nx + uy * ny
        cross = ux * ny - uy * nx
        alpha = math.atan2(cross, dot)
        alphas.append(alpha)
        # More negative x_f means pusher is already more behind this face
        x_f = rx * nx + ry * ny
        behind_scores.append(x_f)

    # Best face by alignment, with tie-breaking near 45 deg favoring closer face
    best_k = min(range(4), key=lambda k: abs(alphas[k]))
    for k in range(4):
        if k != best_k and abs(abs(alphas[k]) - abs(alphas[best_k])) < 0.14:
            if behind_scores[k] < behind_scores[best_k]:
                best_k = k

    if cur_idx is None:
        return best_k, alphas[best_k]

    cur_alpha = alphas[cur_idx]
    best_alpha = alphas[best_k]

    if mode == "PUSH":
        # Hysteresis while pushing, but switch cleanly before circling the goal
        if abs(cur_alpha) > 0.88:
            return best_k, best_alpha
        return cur_idx, cur_alpha
    else:
        # Moderate hysteresis while approaching
        if abs(cur_alpha) > 0.86:
            return best_k, best_alpha
        if abs(best_alpha) + 0.20 < abs(cur_alpha) and behind_scores[cur_idx] > -0.08:
            return best_k, best_alpha
        return cur_idx, cur_alpha


def control(obs: dict, t: float) -> list[float]:
    global _face_idx, _mode, _orbit_sign, _last_t

    if t < _last_t - 1e-9:
        reset(0)
    _last_t = t

    px = float(obs["pusher"][0])
    py = float(obs["pusher"][1])
    bx = float(obs["block"][0])
    by = float(obs["block"][1])
    bvx = float(obs["block_vel"][0])
    bvy = float(obs["block_vel"][1])
    yaw = float(obs["block_yaw"])
    omega = float(obs["block_yaw_rate"])
    gx = float(obs["goal"][0])
    gy = float(obs["goal"][1])

    dx_g = gx - bx
    dy_g = gy - by
    dist_g = math.hypot(dx_g, dy_g)
    if dist_g < 1e-6:
        return [0.0, 0.0]

    ux = dx_g / dist_g
    uy = dy_g / dist_g

    rx = px - bx
    ry = py - by
    r_dist = math.hypot(rx, ry)

    new_face, alpha = _select_face(yaw, ux, uy, rx, ry, _face_idx, _mode)
    if new_face != _face_idx:
        _face_idx = new_face
        _mode = "APPROACH"

    nx, ny, tx, ty = _face_axes(yaw, _face_idx)

    # Pusher position in selected-face frame
    x_f = rx * nx + ry * ny
    s_f = rx * tx + ry * ty

    # Desired lateral contact offset along the flat face to steer block toward goal.
    # Positive alpha means face inward normal is CCW from goal -> need CW torque -> s_des > 0.
    s_max = 0.030
    s_des = 0.075 * alpha + 0.004 * omega
    if s_des > s_max:
        s_des = s_max
    elif s_des < -s_max:
        s_des = -s_max

    # Mode transitions
    if _mode == "APPROACH":
        if (
            -0.125 <= x_f <= -0.068
            and abs(s_f - s_des) <= 0.015
            and abs(s_f) <= 0.036
            and abs(alpha) <= 0.88
        ):
            _mode = "PUSH"
    else:  # PUSH
        # Check if we are moving away from the goal while misaligned near the goal
        v_toward_goal = bvx * ux + bvy * uy
        circling_goal = (dist_g < 0.22 and abs(alpha) > 0.55 and v_toward_goal < -0.01)
        if (
            x_f > -0.056
            or x_f < -0.155
            or abs(s_f) > 0.042
            or (x_f < -0.080 and abs(s_f - s_des) > 0.032)
            or circling_goal
        ):
            _mode = "APPROACH"
            if circling_goal:
                # Re-evaluate best face cleanly on next step
                best_k = min(
                    range(4),
                    key=lambda k: abs(
                        math.atan2(
                            ux * _face_axes(yaw, k)[1] - uy * _face_axes(yaw, k)[0],
                            ux * _face_axes(yaw, k)[0] + uy * _face_axes(yaw, k)[1],
                        )
                    ),
                )
                _face_idx = best_k
                nx, ny, tx, ty = _face_axes(yaw, _face_idx)
                x_f = rx * nx + ry * ny
                s_f = rx * tx + ry * ty
                alpha = math.atan2(ux * ny - uy * nx, ux * nx + uy * ny)
                s_des = max(-s_max, min(s_max, 0.075 * alpha + 0.004 * omega))

    # Block velocity in face frame
    bv_d = bvx * nx + bvy * ny
    bv_t = bvx * tx + bvy * ty

    if _mode == "APPROACH":
        # Check if pusher is safely behind the face to move directly to staging point
        in_rear_zone = (x_f <= -0.090) or (x_f <= -0.074 and abs(s_f) <= 0.040)

        if in_rear_zone:
            x_stage = -0.102
            # If laterally well aligned, start moving closer to engage
            if abs(s_f - s_des) < 0.018:
                x_stage = -0.082
            err_x = x_stage - x_f
            err_s = s_des - s_f
            v_d = bv_d + 6.5 * err_x
            v_t = bv_t - omega * CONTACT_DIST + 7.5 * err_s
            vx = v_d * nx + v_t * tx
            vy = v_d * ny + v_t * ty
            return _clip_vel(vx, vy, 0.5)

        # Otherwise orbit cleanly around the block without colliding.
        # In the rear half-plane (x_f <= 0), always take the shorter side;
        # in the front half-plane (x_f > 0), use hysteresis on s_f to avoid flip-flopping.
        if x_f <= 0.0:
            _orbit_sign = 1 if s_f >= 0.0 else -1
        elif s_f > 0.020:
            _orbit_sign = 1
        elif s_f < -0.020:
            _orbit_sign = -1

        phi = math.atan2(s_f, x_f)
        # Smaller angular lead when close to the block so we spiral outward first
        ang_step = 0.25 if r_dist < 0.105 else 0.55
        if _orbit_sign > 0:
            phi_tgt = min(math.pi, phi + ang_step)
        else:
            phi_tgt = max(-math.pi, phi - ang_step)

        r_orbit = 0.130
        tgt_x = r_orbit * math.cos(phi_tgt)
        tgt_s = r_orbit * math.sin(phi_tgt)

        err_x = tgt_x - x_f
        err_s = tgt_s - s_f
        v_d = bv_d + 6.0 * err_x
        v_t = bv_t + 6.0 * err_s

        # Extra radial safety margin if somehow very close to the block
        if r_dist < 0.100 and r_dist > 1e-6:
            push_out = 5.0 * (0.105 - r_dist)
            v_d += push_out * (x_f / r_dist)
            v_t += push_out * (s_f / r_dist)

        vx = v_d * nx + v_t * tx
        vy = v_d * ny + v_t * ty
        return _clip_vel(vx, vy, 0.5)

    # PUSH mode
    gap = max(0.0, -CONTACT_DIST - x_f)

    # Desired forward push speed: faster when aligned, steadier when turning sharply
    align_frac = min(1.0, abs(alpha) / 0.60)
    v_push = 0.34 - 0.14 * align_frac
    if dist_g < 0.12:
        v_push = min(v_push, 0.18 + 1.0 * dist_g)

    if gap > 0.005:
        # Close remaining gap gently to avoid impulsive bounce/spin
        close_speed = min(0.22, 0.10 + 4.0 * gap)
        v_d = max(0.08, bv_d) - omega * s_f + close_speed
    else:
        v_d = v_push - omega * s_f + 4.0 * gap

    s_err = s_des - s_f
    v_t_corr = max(-0.25, min(0.25, 8.0 * s_err))
    v_t = bv_t - omega * CONTACT_DIST + v_t_corr

    vx = v_d * nx + v_t * tx
    vy = v_d * ny + v_t * ty
    return _clip_vel(vx, vy, 0.5)
