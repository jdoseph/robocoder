"""Reference peg insertion controller for the SO-101. Uses only `obs` and a bundled, MuJoCo-free forward kinematics
(constants copied from the Menagerie MJCF; tests/test_so101_insert.py checks it against MuJoCo)."""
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

GRIPPER_CLOSED, GRIPPER_OPEN = 0.0, 45.0
GRASP_Z = 0.036  # tip height when closing on the peg on the table: above the 2 cm socket when the peg is in
HOVER_Z = 0.070  # tip height over the peg on the table
CARRY_Z = 0.066  # tip height while carrying: the peg's bottom is then 1 cm above the socket
WIDE, NEAR = 0.0050, 0.0085  # tip to peg centre along the closing direction: the fixed jaw is then 5 mm / 1.5 mm from the peg
TILT_WEIGHT, YAW_WEIGHT = 0.03, 0.03
OPEN_STEP = 1.5  # open slowly: a snap release flicks the peg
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


def grip_yaw(R):
    """Yaw of the closing direction (site z axis, from the fixed jaw to the moving jaw)."""
    return np.arctan2(R[1, 2], R[0, 2])


def _wrap(a, period=2 * np.pi):
    return (a + period / 2) % period - period / 2


def ik(target, yaw):
    """Damped least squares on the five arm joints: tip position == target, tool axis (site x) down, closing direction at `yaw`."""
    pan = -np.arctan2(target[1], target[0] - 0.0388353)
    q = np.array([pan, -0.08, 0.28, 1.37, 0.0])
    down = np.array([0.0, 0.0, -1.0])
    for _ in range(100):
        def resid(qq):
            p, R = fk(qq)
            return np.concatenate([p - target, TILT_WEIGHT * (R[:, 0] - down), [YAW_WEIGHT * _wrap(grip_yaw(R) - yaw)]])

        r = resid(q)
        J = np.zeros((7, 5))
        for i in range(5):
            dq = q.copy()
            dq[i] += 1e-5
            J[:, i] = (resid(dq) - r) / 1e-5
        step = -J.T @ np.linalg.solve(J @ J.T + 1e-6 * np.eye(7), r)
        if np.max(np.abs(step)) < 1e-5:
            break
        q = np.clip(q + np.clip(step, -0.2, 0.2), LO[:5], HI[:5])
    return q


def to_norm(rad):
    return (np.asarray(rad) - LO[:5]) / (HI[:5] - LO[:5]) * 200.0 - 100.0


def _yaw(quat):
    w, x, y, z = quat
    return np.arctan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


_state = {}


def reset(seed):
    _state.clear()


def _neutral_yaw(point):
    """Closing direction over `point` with the wrist roll at 0."""
    return grip_yaw(fk(ik_seed(point))[1])


def ik_seed(point):
    return np.array([-np.arctan2(point[1], point[0] - 0.0388353), -0.08, 0.28, 1.37, 0.0])


def _grasp(obs, offset=WIDE):
    """(peg xy shifted along the closing direction, closing yaw): the peg face direction nearest to wrist roll 0."""
    peg = np.array(obs["peg"])
    near = _neutral_yaw(peg)
    yaw = near + _wrap(_yaw(obs["peg_quat"]) - near, np.pi / 2)
    return peg[:2] + offset * np.array([np.cos(yaw), np.sin(yaw)]), yaw


def _grasp_near(obs):
    return _grasp(obs, NEAR)


def _place(obs):
    """(tip xy, closing yaw) that bring the held peg over the hole, turned by the smallest angle that lines up the faces."""
    socket, ee = np.array(obs["socket"]), np.array(obs["ee"])
    foot = np.array(obs["peg"]) - 0.025 * _rot(obs["peg_quat"])[:, 2]  # centre of the bottom face: a held peg leans a little
    now = grip_yaw(fk(obs["q_rad"])[1])
    in_hand = _yaw(obs["peg_quat"]) - now
    near = _neutral_yaw(socket)
    yaw = near + _wrap(_yaw(obs["socket_quat"]) - in_hand - near, np.pi / 2)
    return socket[:2] + (_rz(yaw - now) @ (ee - foot))[:2], yaw


# (where, tip height, gripper command, dwell steps, position tolerance, max joint step)
PLAN = [
    (_grasp, HOVER_Z, GRIPPER_OPEN, 4, 0.002, MAX_STEP),  # settle before going down beside the peg
    (_grasp, GRASP_Z, GRIPPER_OPEN, 3, 0.004, MAX_STEP),
    (_grasp_near, GRASP_Z, GRIPPER_OPEN, 4, 0.002, 1.0),
    (None, GRASP_Z, GRIPPER_CLOSED, 25, 0.008, MAX_STEP),
    (None, CARRY_Z, GRIPPER_CLOSED, 5, 0.006, MAX_STEP),
    (_place, CARRY_Z, GRIPPER_CLOSED, 10, 0.004, MAX_STEP),
    (_place, CARRY_Z, GRIPPER_CLOSED, 10, 0.002, MAX_STEP),  # again, from the pose measured over the hole
    (None, GRASP_Z + 0.001, GRIPPER_CLOSED, 10, 0.005, 1.0),
    (None, GRASP_Z + 0.001, GRIPPER_OPEN, 20, 0.008, 1.0),
    (None, HOVER_Z, GRIPPER_OPEN, 0, 0.008, 1.5),
]


ALIGN, INSERT = 5, 7  # phases: line up over the hole, go down
STUCK_STEPS = 60  # still on top of the socket after this long: go up and line up again


def control(obs, t):
    q = np.array(obs["q"], dtype=float)
    s = _state
    if not s or t < 1e-9:
        s.clear()
        s.update(phase=0, wait=0, age=0, target=None, xy=None, yaw=0.0)
    where, z, g_cmd, dwell, pos_tol, max_step = PLAN[s["phase"]]
    ee = np.array(obs["ee"])

    if s["target"] is None:  # entering a phase: fix its target once, from the poses measured now
        if where is not None:
            s["xy"], s["yaw"] = where(obs)
        s["target"] = np.array([s["xy"][0], s["xy"][1], z])
        s["goal"] = to_norm(ik(s["target"], s["yaw"]))
        s["age"] = 0
    s["age"] += 1

    action = np.zeros(6)
    delta = s["goal"] - q[:5]  # scaled as one vector: the joints arrive together
    action[:5] = np.clip(q[:5] + delta * min(1.0, max_step / max(np.max(np.abs(delta)), 1e-9)), -100.0, 100.0)
    action[5] = np.clip(q[5] + np.clip(g_cmd - q[5], -3.0, OPEN_STEP), 0.0, 100.0)

    g_done = abs(g_cmd - q[5]) < 2.0 or (s["age"] > 25 and abs(obs["qd"][5]) < 0.05)
    if np.linalg.norm(ee - s["target"]) < pos_tol and g_done and np.max(np.abs(obs["qd"][:5])) < 0.15:
        s["wait"] += 1
        if s["wait"] >= dwell and s["phase"] < len(PLAN) - 1:
            s["phase"], s["wait"], s["target"] = s["phase"] + 1, 0, None
    elif s["phase"] == INSERT and s["age"] > STUCK_STEPS and obs["peg"][2] > 0.035:
        s["phase"], s["wait"], s["target"] = ALIGN, 0, None
    return action.tolist()
