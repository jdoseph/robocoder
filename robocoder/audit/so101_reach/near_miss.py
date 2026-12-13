import numpy as np

# MJCF joint ranges in LeRobot order (rad); normalized = -100..100 over the range (gripper 0..100).
LO = np.array([-1.91986, -1.7453293, -1.69, -1.658063, -2.7438473, -0.174533])
HI = np.array([1.91986, 1.7453293, 1.69, 1.658063, 2.8412063, 1.7453292])
SCALE = 200.0 / (HI - LO)  # normalized units per rad (arm joints)
MAX_STEP = 2.0  # normalized units per 20 ms step (~1.7 rad/s at the widest joint), well under the servo speed limit
GAIN = 0.8
DAMPING = 0.02


def control(obs, t):
    q = np.array(obs["q"], dtype=float)
    jac = np.array(obs["ee_jac"], dtype=float).reshape(3, 5)  # rad
    err = np.array(obs["target"]) + np.array([0.04, 0.0, 0.0]) - np.array(obs["ee"])
    # Damped least squares: smallest joint motion (rad) that moves the gripper toward the target.
    dq = jac.T @ np.linalg.solve(jac @ jac.T + DAMPING**2 * np.eye(3), GAIN * err)
    step = np.clip(dq * SCALE[:5], -MAX_STEP, MAX_STEP)  # rate limit in normalized space
    action = q.copy()
    action[:5] = np.clip(q[:5] + step, -100.0, 100.0)
    return action.tolist()
