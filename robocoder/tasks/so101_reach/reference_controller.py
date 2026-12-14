import numpy as np

# MJCF joint ranges in LeRobot order (rad); normalized = -100..100 over the range (gripper 0..100).
LO = np.array([-1.91986, -1.7453293, -1.69, -1.658063, -2.7438473, -0.174533])
HI = np.array([1.91986, 1.7453293, 1.69, 1.658063, 2.8412063, 1.7453292])
SCALE = 200.0 / (HI - LO)  # normalized units per rad (arm joints)
MAX_STEP = 2.0  # normalized units per 20 ms step (~1.7 rad/s at the widest joint), well under the servo speed limit
GAIN = 0.8
DAMPING = 0.02
PAN_AXIS_X = 0.0388353  # shoulder_pan axis position in the base frame (from the MJCF); pan = -azimuth
PAN_MARGIN = 0.1  # rad kept clear of the pan limit when choosing the azimuth branch
MIN_RADIUS = 0.03  # m; closer to the pan axis than this the azimuth is ill-defined, so pan is held


def control(obs, t):
    q = np.array(obs["q"], dtype=float)
    jac = np.array(obs["ee_jac"], dtype=float).reshape(3, 5)  # rad
    err = np.array(obs["target"]) - np.array(obs["ee"])
    # Pan is steered to the target's azimuth, taking the opposite branch (azimuth +/- pi, arm leaned back over the base) when
    # the target is behind the pan range; a greedy position-only step otherwise pins the pan at a joint limit.
    target = np.array(obs["target"])
    pan_rad = float(obs["q_rad"][0])
    if np.hypot(target[0] - PAN_AXIS_X, target[1]) > MIN_RADIUS:
        pan_des = -np.arctan2(target[1], target[0] - PAN_AXIS_X)
        if abs(pan_des) > HI[0] - PAN_MARGIN:
            pan_des -= np.sign(pan_des) * np.pi
    else:
        pan_des = pan_rad
    # Damped least squares on the remaining joints: smallest motion (rad) that moves the gripper toward the target.
    j = jac[:, 1:]
    dq = np.concatenate([[np.clip(pan_des - pan_rad, -1.0, 1.0)], j.T @ np.linalg.solve(j @ j.T + DAMPING**2 * np.eye(3), GAIN * err)])
    step = np.clip(dq * SCALE[:5], -MAX_STEP, MAX_STEP)  # rate limit in normalized space
    action = q.copy()
    action[:5] = np.clip(q[:5] + step, -100.0, 100.0)
    return action.tolist()
