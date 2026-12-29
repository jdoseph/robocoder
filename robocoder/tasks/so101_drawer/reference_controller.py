"""Reference drawer controller for the SO-101: open it, put the cube in, shut it. Uses only `obs` and a bundled, MuJoCo-free forward kinematics
(constants copied from the Menagerie MJCF; tests/test_so101_drawer.py checks it against MuJoCo)."""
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

GRIPPER_CLOSED, GRIPPER_OPEN, GRIPPER_AJAR = 0.0, 45.0, 21.0  # ajar: lets go of the cube without the jaw reaching the drawer's wall
HOVER_Z = 0.068  # tip height over cube and handle: the open jaws clear the handle and the cabinet
HANDLE_Z = 0.022
GRASP_Z = 0.014  # on the cube on the table
CARRY_Z = 0.068
DROP_Z = 0.021  # the cube's bottom is then about 3 mm above the floor of the drawer
PULL = 0.063  # m; the drawer stops at 0.07
PULL_STEPS, PUSH_STEPS = 5, 5  # way points, so the tip stays on the line the drawer moves along
JAW = 0.0201  # tip site to the inner face of the fixed jaw, along the closing direction
WIDE, NEAR = 0.006, 0.002  # gap between the fixed jaw and the object going down / before closing
TILT_WEIGHT, YAW_WEIGHT = 0.03, 0.03
OPEN_STEP = 1.5  # open slowly: a snap release flicks the cube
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


def _unit(yaw):
    return np.array([np.cos(yaw), np.sin(yaw)])


def _handle(gap):
    """Tip pose beside the handle, closing across it."""
    def where(obs):
        near = _neutral_yaw(obs["handle"])
        yaw = near + _wrap(_yaw(obs["cabinet_quat"]) + np.pi / 2 - near, np.pi)
        return np.array(obs["handle"][:2]) + (JAW - 0.005 - gap) * _unit(yaw), yaw
    return where


def _cube(gap):
    """Tip pose beside the cube: of its four faces, the closing direction nearest to wrist roll 0."""
    def where(obs):
        near = _neutral_yaw(obs["cube"])
        yaw = near + _wrap(_yaw(obs["cube_quat"]) - near, np.pi / 2)
        return np.array(obs["cube"][:2]) + (JAW - 0.0125 - gap) * _unit(yaw), yaw
    return where


def _slide(opening):
    """Tip pose that brings the held handle to where it is with the drawer this far open."""
    def where(obs):
        out = _yaw(obs["cabinet_quat"])
        return np.array(obs["ee"][:2]) + (opening - obs["drawer_open"]) * _unit(out), _state["yaw"]
    return where


def _over_drawer(obs):
    """Tip pose that brings the held cube over the middle of the open drawer, square to its walls."""
    out = _yaw(obs["cabinet_quat"])
    middle = np.array(obs["cabinet"][:2]) + obs["drawer_open"] * _unit(out)
    now = grip_yaw(fk(obs["q_rad"])[1])
    near = _neutral_yaw(middle)
    yaw = near + _wrap(out + np.pi / 2 - near, np.pi)  # jaws close across the drawer, so they open away from the cabinet's roof
    held = np.array(obs["ee"][:2]) - np.array(obs["cube"][:2])
    return middle + (_rz(yaw - now)[:2, :2] @ held), yaw


# (where, tip height, gripper command, dwell steps, position tolerance, max joint step)
def _take(place, z):
    return [
        (place(WIDE), HOVER_Z, GRIPPER_OPEN, 3, 0.004, MAX_STEP),
        (place(WIDE), z, GRIPPER_OPEN, 3, 0.004, MAX_STEP),
        (place(NEAR), z, GRIPPER_OPEN, 3, 0.003, 1.0),
        (None, z, GRIPPER_CLOSED, 25, 0.008, MAX_STEP),
    ]


LET_GO = [
    (None, HANDLE_Z, GRIPPER_OPEN, 5, 0.010, 1.0),
    (None, HOVER_Z, GRIPPER_OPEN, 0, 0.010, MAX_STEP),
]
PLAN = [
    *_take(_handle, HANDLE_Z),
    *[(_slide(PULL * (i + 1) / PULL_STEPS), HANDLE_Z, GRIPPER_CLOSED, 0, 0.006, 1.0) for i in range(PULL_STEPS)],
    *LET_GO,
    *_take(_cube, GRASP_Z),
    (None, CARRY_Z, GRIPPER_CLOSED, 3, 0.006, MAX_STEP),
    (_over_drawer, CARRY_Z, GRIPPER_CLOSED, 6, 0.004, MAX_STEP),
    (_over_drawer, CARRY_Z, GRIPPER_CLOSED, 4, 0.003, MAX_STEP),  # again, from the pose measured over the drawer
    (None, DROP_Z, GRIPPER_CLOSED, 4, 0.005, 1.0),
    (None, DROP_Z, GRIPPER_AJAR, 10, 0.008, 1.0),
    (None, HOVER_Z, GRIPPER_AJAR, 0, 0.010, 1.5),
    *_take(_handle, HANDLE_Z),
    *[(_slide(PULL * (1 - (i + 1) / PUSH_STEPS) - 0.001), HANDLE_Z, GRIPPER_CLOSED, 0, 0.006, 1.0) for i in range(PUSH_STEPS)],
    *LET_GO,
]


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
    return action.tolist()
