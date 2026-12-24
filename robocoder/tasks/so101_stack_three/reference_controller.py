"""Reference three-cube tower controller for the SO-101. Uses only `obs` and a bundled, MuJoCo-free forward kinematics
(constants copied from the Menagerie MJCF; tests/test_so101_stack_three.py checks it against MuJoCo)."""
import numpy as np

LO = np.array([-1.91986, -1.7453293, -1.69, -1.658063, -2.7438473, -0.174533])
HI = np.array([1.91986, 1.7453293, 1.69, 1.658063, 2.8412063, 1.7453292])
# (parent->body translation, parent->body quaternion wxyz) for shoulder, upper_arm, lower_arm, wrist, gripper; all joints rotate about z.
CHAIN = [
    ([0.0388353, 0.0, 0.0624], [0.0, 0.0, -1.0, 0.0]),
    ([-0.0303992, -0.0182778, -0.0542], [0.5, -0.5, -0.5, -0.5]),
    ([-0.11257, -0.028, 0.0], [0.7071067811865475, 0.0, 0.0, 0.7071067811865475]),
    ([-0.1349, 0.0052, 0.0], [0.7071067811865475, 0.0, 0.0, -0.7071067811865475]),
    ([5.55112e-17, -0.0611, 0.0181], [0.017209108230571014, -0.017209108230571014, 0.7068973380865913, 0.7068973380865913]),
]
SITE = ([0.012, -0.000218, -0.098127], [0.7071067811865475, 0.0, 0.7071067811865475, 0.0])

GRIPPER_CLOSED, GRIPPER_OPEN = 5.0, 75.0
CUBE = 0.025
GRASP_Z = 0.012  # tip height when closing on a cube on the table
HOVER_Z = 0.075  # tip height over a cube on the table
CLEAR = 0.018  # how far above its resting height a cube is carried
RETREAT = 0.030  # tip height above the resting height after letting go
DROP = 0.002  # release height above the resting height
TILT_WEIGHT = 0.03
OPEN_STEP = 1.5  # open slowly: a snap release flicks the cube off the tower
MAX_STEP = 2.0  # normalized units per 20 ms step
JOBS = [("cube_b", "cube_c", 1), ("cube_a", "cube_b", 2)]  # (cube, goes onto, level)


def _rot(q):
    w, x, y, z = np.asarray(q) / np.linalg.norm(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ])


def _rz(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def fk(q_rad):
    """Gripper-frame site pose (position, rotation) in the base frame from the five arm joint angles (rad)."""
    p, R = np.zeros(3), np.eye(3)
    for (pos, quat), a in zip(CHAIN, q_rad[:5]):
        p = p + R @ np.array(pos)
        R = R @ _rot(quat) @ _rz(a)
    return p + R @ np.array(SITE[0]), R @ _rot(SITE[1])


def ik(target):
    """Damped least squares on (pan, lift, elbow, wrist_flex): site position == target, tool axis (site x) pointing down.

    The downward axis has a small weight: above ~8 cm a vertical tool is out of reach, so the tool tilts a little there.
    Every solve starts from the same tool-down pose aimed at the target, so it always ends in the same elbow branch."""
    q = np.array([-np.arctan2(target[1], target[0] - 0.0388353), -0.08, 0.28, 1.37, 0.0])
    for _ in range(100):
        def resid(qq):
            p, R = fk(qq)
            return np.concatenate([p - target, TILT_WEIGHT * (R[:, 0] - np.array([0.0, 0.0, -1.0]))])

        r = resid(q)
        J = np.zeros((6, 4))
        for i in range(4):
            dq = q.copy()
            dq[i] += 1e-5
            J[:, i] = (resid(dq) - r) / 1e-5
        step = -J.T @ np.linalg.solve(J @ J.T + 1e-6 * np.eye(6), r)
        stuck = ((q[:4] <= LO[:4]) & (step < 0)) | ((q[:4] >= HI[:4]) & (step > 0))
        if stuck.any():  # solve again with the joints that sit at their limits held there
            J[:, stuck] = 0.0
            step = -J.T @ np.linalg.solve(J @ J.T + 1e-6 * np.eye(6), r)
        if np.max(np.abs(step)) < 1e-5:
            break
        q[:4] = np.clip(q[:4] + np.clip(step, -0.2, 0.2), LO[:4], HI[:4])
    return q


def to_norm(rad):
    return (np.asarray(rad) - LO[:5]) / (HI[:5] - LO[:5]) * 200.0 - 100.0


_state = {}


def reset(seed):
    _state.clear()


def _swing_offset(cube, ee, base):
    """Tip-to-cube offset after the pan joint has swung the grasped cube from here to over `base`."""
    a = np.arctan2(base[1], base[0] - 0.0388353) - np.arctan2(cube[1], cube[0] - 0.0388353)
    return _rz(a) @ (cube - ee)


def _plan(cube, base, level, offset):
    """(tip target fn, gripper command, dwell steps, position tolerance, max joint step) for one pick and place."""
    rest_z = 0.0125 + CUBE * level

    def over_cube(z):
        return lambda: np.array([cube[0], cube[1], z])

    def over_base(cube_z):
        return lambda: np.array([base[0], base[1], cube_z]) - np.clip(offset(), -0.018, 0.018)

    return [
        (over_cube(HOVER_Z), GRIPPER_OPEN, 0, 0.006, MAX_STEP),
        (over_cube(GRASP_Z), GRIPPER_OPEN, 6, 0.005, MAX_STEP),
        (over_cube(GRASP_Z), GRIPPER_CLOSED, 35, 0.006, MAX_STEP),
        (over_cube(rest_z + CLEAR), GRIPPER_CLOSED, 8, 0.006, MAX_STEP),
        (over_base(rest_z + CLEAR), GRIPPER_CLOSED, 12, 0.004, MAX_STEP),
        (over_base(rest_z + DROP), GRIPPER_CLOSED, 12, 0.004, 1.2),
        (over_base(rest_z + DROP), GRIPPER_OPEN, 25, 0.006, 1.0),
        (over_base(rest_z + RETREAT), GRIPPER_OPEN, 0, 0.008, 1.5),
    ]


def control(obs, t):
    q = np.array(obs["q"], dtype=float)
    s = _state
    if not s or t < 1e-9:
        s.clear()
        s.update(job=0, phase=0, wait=0, age=0, target=None, offset=np.zeros(3))

    name, base_name, level = JOBS[s["job"]]
    cube, base, ee = (np.array(obs[k], dtype=float) for k in (name, base_name, "ee"))
    plan = _plan(cube, base, level, lambda: s["offset"])
    target_fn, g_cmd, dwell, pos_tol, max_step = plan[s["phase"]]

    if s["target"] is None:  # entering a phase: fix its target once, from the poses measured now
        if s["phase"] == 4:
            s["offset"] = _swing_offset(cube, ee, base)
        elif s["phase"] == 5:
            s["offset"] = cube - ee
        s["target"] = target_fn()
        s["goal"] = to_norm(ik(s["target"]))
        s["age"] = 0
    s["age"] += 1

    action = np.zeros(6)
    delta = s["goal"] - q[:5]  # scaled as one vector: the joints arrive together, so a carried cube does not dip on the way
    action[:5] = np.clip(q[:5] + delta * min(1.0, max_step / max(np.max(np.abs(delta)), 1e-9)), -100.0, 100.0)
    action[5] = np.clip(q[5] + np.clip(g_cmd - q[5], -3.0, OPEN_STEP), 0.0, 100.0)

    g_done = abs(g_cmd - q[5]) < 2.0 or (s["age"] > 25 and abs(obs["qd"][5]) < 0.05)
    if np.linalg.norm(ee - s["target"]) < pos_tol and g_done and np.max(np.abs(obs["qd"][:5])) < 0.15:
        s["wait"] += 1
        last_phase = s["phase"] == len(plan) - 1
        if s["wait"] >= dwell and not (last_phase and s["job"] == len(JOBS) - 1):
            s["job"], s["phase"] = (s["job"] + 1, 0) if last_phase else (s["job"], s["phase"] + 1)
            s["wait"], s["target"] = 0, None
    return action.tolist()
