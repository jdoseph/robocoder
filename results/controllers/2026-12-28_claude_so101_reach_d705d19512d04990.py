"""Damped-least-squares reaching with a smooth, rate-limited joint setpoint."""
import math

import numpy as np

LO = np.array([-1.91986, -1.74533, -1.69, -1.658063, -2.743847])
HI = np.array([1.91986, 1.74533, 1.69, 1.658063, 2.841206])

DT = 0.02
MAX_STEP = 0.024      # rad per control step (1.2 rad/s)
GAIN = 0.11           # fraction of the IK correction applied per step
DAMPING = 0.02        # DLS damping (m/rad)
MAX_LEAD = 0.12       # how far the setpoint may run ahead of the arm (rad)
PAN_X = 0.039         # approximate x position of the shoulder_pan axis (m)

_state = {}


def reset(seed: int) -> None:
    _state.clear()


def _solve(J, err, cmd):
    """DLS step; joints that would push past a limit are removed and re-solved."""
    active = np.ones(5, dtype=bool)
    while True:
        Ja = J * active
        dq = Ja.T @ np.linalg.solve(Ja @ Ja.T + DAMPING ** 2 * np.eye(3), err)
        blocked = active & (((cmd >= HI - 1e-3) & (dq > 0)) | ((cmd <= LO + 1e-3) & (dq < 0)))
        if not blocked.any():
            return dq
        active &= ~blocked


def _pan_guess(target):
    """Pan angle that faces the target, or None if it is too close to the axis.

    Positive pan turns toward -y. Targets come from poses with |pan| < 0.87 rad,
    so an angle beyond 90 degrees means the arm reaches back over its base.
    """
    x, y = float(target[0]) - PAN_X, float(target[1])
    if math.hypot(x, y) < 0.06:
        return None
    pan = -math.atan2(y, x)
    if abs(pan) > math.pi / 2:
        pan -= math.copysign(math.pi, pan)
    return pan


def control(obs: dict, t: float) -> list[float]:
    q = np.array(obs["q_rad"][:5], dtype=float)
    err = np.array(obs["target"], dtype=float) - np.array(obs["ee"], dtype=float)
    J = np.array(obs["ee_jac"], dtype=float).reshape(3, 5)
    dist = float(np.linalg.norm(err))
    pan = _pan_guess(obs["target"])

    if "cmd" not in _state:
        _state.update(cmd=q.copy(), grip=float(obs["q"][5]),
                      best=dist, best_t=t, escape_until=-1.0, escapes=0)
    s = _state
    cmd = s["cmd"]

    # Stall detection: if stuck away from the target, re-posture and retry.
    if dist < s["best"] - 0.005:
        s["best"], s["best_t"] = dist, t
    if dist > 0.018 and t - s["best_t"] > 0.6 and t >= s["escape_until"]:
        # Distinct elbow/wrist configurations to restart the descent from.
        postures = [
            [0.0, -0.4, 0.4, 0.5, 0.0],
            [0.0, 0.3, -0.5, 0.0, 0.0],
            [0.0, -0.9, 0.9, -0.3, 0.0],
            [0.0, 0.5, 0.3, 0.8, 0.0],
            [0.0, 0.0, 0.0, -0.8, 0.0],
        ]
        posture = np.array(postures[s["escapes"] % len(postures)])
        posture[0] = q[0] if pan is None else pan
        s["posture"] = posture
        s["escapes"] += 1
        s["escape_until"] = t + 0.6
        s["best"], s["best_t"] = np.inf, t + 0.6

    if t < s["escape_until"]:
        step = s["posture"] - cmd
    elif pan is not None and dist > 0.08 and abs(pan - cmd[0]) > 0.3:
        # Far from facing the target: turn the base, let the other joints reach.
        J_rest = J.copy()
        J_rest[:, 0] = 0.0
        step = GAIN * _solve(J_rest, err, cmd)
        step[0] = np.clip(pan - cmd[0], -MAX_STEP, MAX_STEP)
    else:
        step = GAIN * _solve(J, err, cmd)

    # Scale the whole vector so the direction of motion is preserved.
    biggest = float(np.max(np.abs(step)))
    if biggest > MAX_STEP:
        step = step * (MAX_STEP / biggest)

    cmd = np.clip(cmd + step, q - MAX_LEAD, q + MAX_LEAD)
    cmd = np.clip(cmd, LO, HI)
    s["cmd"] = cmd

    norm = 200.0 * (cmd - LO) / (HI - LO) - 100.0
    return [float(v) for v in norm] + [s["grip"]]
