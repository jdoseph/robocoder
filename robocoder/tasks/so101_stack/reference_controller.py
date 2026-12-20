"""Reference cube-stacking controller for the SO-101. Uses only `obs` and a bundled, MuJoCo-free forward kinematics
(constants copied from the Menagerie MJCF; tests/test_so101_stack.py checks it against MuJoCo)."""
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
HOVER_Z, GRASP_Z, CARRY_Z, PLACE_Z, RETREAT_Z = 0.060, 0.012, 0.072, 0.042, 0.095
MAX_STEP = 2.0  # normalized units per 20 ms step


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


def ik(target, q0, roll=0.0):
    """Damped least squares on (pan, lift, elbow, wrist_flex): site position == target, tool axis (site x) pointing down."""
    q = np.array(q0, dtype=float)[:5].copy()
    q[4] = roll
    for _ in range(220):
        def resid(qq):
            p, R = fk(qq)
            return np.concatenate([p - target, 0.3 * (R[:, 0] - np.array([0.0, 0.0, -1.0]))])

        r = resid(q)
        if np.linalg.norm(r[:3]) < 1e-4 and np.linalg.norm(r[3:]) < 1e-3:
            break
        J = np.zeros((6, 4))
        for i in range(4):
            dq = q.copy()
            dq[i] += 1e-5
            J[:, i] = (resid(dq) - r) / 1e-5
        step = -J.T @ np.linalg.solve(J @ J.T + 1e-4 * np.eye(6), r)
        q[:4] = np.clip(q[:4] + np.clip(step, -0.2, 0.2), LO[:4], HI[:4])
    return q


def to_norm(rad):
    return (np.asarray(rad) - LO[:5]) / (HI[:5] - LO[:5]) * 200.0 - 100.0


_state = {}


def reset(seed):
    _state.clear()


def control(obs, t):
    q = np.array(obs["q"], dtype=float)
    s = _state
    if not s or t < 1e-9:
        s.clear()
        s["phase"] = 0
        s["q_rad"] = np.array(obs["q_rad"][:5], dtype=float)
        s["wait"] = 0
        s["grasp_offset"] = np.zeros(3)

    cube_a = np.array(obs["cube_a"], dtype=float)
    cube_b = np.array(obs["cube_b"], dtype=float)
    ee = np.array(obs["ee"], dtype=float)

    def aligned_over_b(z_cube_a):
        off = np.clip(s["grasp_offset"], [-0.018, -0.018, -0.015], [0.018, 0.018, 0.015])
        return np.array([cube_b[0] - off[0], cube_b[1] - off[1], z_cube_a - off[2]])

    plan = [  # (tip target fn, gripper command, dwell steps, pos_tol, max_step)
        (lambda: np.array([cube_a[0], cube_a[1], HOVER_Z]), GRIPPER_OPEN, 0, 0.006, MAX_STEP),
        (lambda: np.array([cube_a[0], cube_a[1], GRASP_Z]), GRIPPER_OPEN, 6, 0.005, MAX_STEP),
        (lambda: np.array([cube_a[0], cube_a[1], GRASP_Z]), GRIPPER_CLOSED, 35, 0.006, MAX_STEP),
        (lambda: np.array([cube_a[0], cube_a[1], CARRY_Z]), GRIPPER_CLOSED, 8, 0.006, MAX_STEP),
        (lambda: aligned_over_b(CARRY_Z), GRIPPER_CLOSED, 12, 0.004, MAX_STEP),
        (lambda: aligned_over_b(PLACE_Z), GRIPPER_CLOSED, 12, 0.004, 1.2),
        (lambda: aligned_over_b(PLACE_Z), GRIPPER_OPEN, 25, 0.006, 1.0),
        (lambda: aligned_over_b(RETREAT_Z), GRIPPER_OPEN, 0, 0.008, 1.5),
    ]

    ph = min(s["phase"], len(plan) - 1)
    target_fn, g_cmd, dwell, pos_tol, max_step = plan[ph]
    key = f"tgt{ph}"
    s["age"] = s["age"] + 1 if s.get("last") == ph else 0
    s["last"] = ph

    if key not in s:
        if ph in (4, 5):
            s["grasp_offset"] = cube_a - ee
            if ph == 4:
                sh = np.array([0.0388353, 0.0])
                v_a = cube_a[:2] - sh
                v_b = cube_b[:2] - sh
                ang = np.arctan2(v_b[1], v_b[0]) - np.arctan2(v_a[1], v_a[0])
                c, sn = np.cos(ang), np.sin(ang)
                R2 = np.array([[c, -sn], [sn, c]])
                off_xy = R2 @ (cube_a[:2] - ee[:2])
                s["grasp_offset"] = np.array([off_xy[0], off_xy[1], cube_a[2] - ee[2]])
        s[key] = target_fn()
        s["q_rad"] = ik(s[key], s["q_rad"])
        s[key + "q"] = to_norm(s["q_rad"])

    tgt = s[key]
    qn_goal = s[key + "q"]
    qn_now = q[:5]
    step = np.clip(qn_goal - qn_now, -max_step, max_step)
    action = np.zeros(6)
    action[:5] = np.clip(qn_now + step, -100.0, 100.0)
    g_step = np.clip(g_cmd - q[5], -3.0, 3.0)
    action[5] = np.clip(q[5] + g_step, 0.0, 100.0)

    pos_err = np.linalg.norm(ee - tgt)
    g_done = abs(g_cmd - q[5]) < 2.0 or (s["age"] > 25 and abs(obs["qd"][5]) < 0.05)
    arrived = pos_err < pos_tol and g_done and np.max(np.abs(obs["qd"][:5])) < 0.15
    if arrived:
        s["wait"] += 1
        if s["wait"] >= dwell and s["phase"] < len(plan) - 1:
            s["phase"] += 1
            s["wait"] = 0
    return action.tolist()
