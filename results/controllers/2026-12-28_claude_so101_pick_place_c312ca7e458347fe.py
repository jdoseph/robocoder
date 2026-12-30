"""SO-101 pick and place: own FK/IK plus a small state machine."""
import math

import numpy as np

# Kinematic chain (body position, body quaternion), constants of the SO-101 MJCF.
_POS0 = np.array([
    [0.0388353, 0.0, 0.0624],
    [-0.0303992, -0.0182778, -0.0542],
    [-0.11257, -0.028, 0.0],
    [-0.1349, 0.0052, 0.0],
    [0.0, -0.0611, 0.0181],
    [-0.0079, -0.000218, -0.0981274],  # gripperframe site
])
_QUAT = [
    (0.0, 0.0, 1.0, 0.0),
    (0.5, -0.5, -0.5, -0.5),
    (0.707107, 0.0, 0.0, 0.707107),
    (0.707107, 0.0, 0.0, -0.707107),
    (0.0172091, -0.0172091, 0.706897, 0.706897),
]
LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385, -0.174533])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121, 1.74533])


def _qmat(q):
    w, x, y, z = np.array(q) / np.linalg.norm(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])


_RB = [_qmat(q) for q in _QUAT]


def _rz(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def _chain(q):
    """Return the world rotation applied to each position vector (6) and the gripper rotation."""
    R = np.eye(3)
    mats = []
    for i in range(5):
        mats.append(R)
        R = R @ _RB[i] @ _rz(q[i])
    mats.append(R)
    return mats, R


def _fk(q, pos, local=None):
    """World position of a gripper-frame point (default: the site) and gripper rotation."""
    mats, R = _chain(q)
    p = sum(mats[i] @ pos[i] for i in range(5))
    p = p + R @ (pos[5] if local is None else local)
    return p, R


# Grasp point (where the cube centre should be) relative to the site, gripper frame.
# +x points from the fixed jaw towards the moving jaw, +z back towards the wrist.
GRASP_OFF = np.array([0.0148, 0.0, 0.009])


def _to_rad(n):
    u = (np.asarray(n, float) + 100.0) / 200.0
    u[5] = n[5] / 100.0
    return LO + u * (HI - LO)


def _to_norm(r):
    u = (np.asarray(r, float) - LO) / (HI - LO)
    n = u * 200.0 - 100.0
    n[5] = u[5] * 100.0
    return n


class _Ctl:
    def __init__(self):
        self.pos = _POS0.copy()
        self.AtA = np.zeros((18, 18))
        self.Atb = np.zeros(18)
        self.last_sample = None
        self.phase = None
        self.t0 = 0.0
        self.integ = np.zeros(5)
        self.q_des = None
        self.grip = 50.0
        self.start = None
        self.goal_pt = None
        self.roll_dir = None
        self.corr = np.zeros(2)
        self.tries = 0

    # --- online calibration of link offsets (ee is linear in them) ---
    def calibrate(self, q, ee):
        if self.last_sample is not None and np.max(np.abs(q - self.last_sample)) < 0.08:
            return
        self.last_sample = q.copy()
        mats, _ = _chain(q)
        A = np.hstack(mats)
        res = ee - A @ _POS0.ravel()
        self.AtA += A.T @ A
        self.Atb += A.T @ res
        d = np.linalg.solve(self.AtA + 0.02 * np.eye(18), self.Atb)
        self.pos = _POS0 + d.reshape(6, 3)

    # --- IK: grasp point at target, tool down, jaw axis along roll_dir ---
    def _resid(self, q, target, xdir):
        p, R = _fk(q, self.pos, self.pos[5] + GRASP_OFF)
        return np.concatenate([
            p - target,
            0.05 * (-R[:, 2] - np.array([0.0, 0.0, -1.0])),
            0.02 * (R[:, 0] - xdir),
        ])

    def ik(self, target, xdir, seed, iters=8):
        q = seed.copy()
        for _ in range(iters):
            r = self._resid(q, target, xdir)
            J = np.zeros((len(r), 5))
            for j in range(5):
                dq = q.copy()
                dq[j] += 1e-5
                J[:, j] = (self._resid(dq, target, xdir) - r) / 1e-5
            step = np.linalg.solve(J.T @ J + 1e-6 * np.eye(5), -J.T @ r)
            step = np.clip(step, -0.3, 0.3)
            q = np.clip(q + step, LO[:5] + 0.02, HI[:5] - 0.02)
        return q

    def ik_multi(self, target, xdir):
        best, bc = None, 1e9
        pan = -math.atan2(target[1], target[0] - 0.0388)
        for lift, elbow, wrist in ((0.0, 0.0, 1.4), (-0.5, 0.5, 1.4), (0.3, -0.3, 1.5), (-0.3, 0.0, 1.5)):
            for roll in (-1.57, 0.0, 1.57):
                seed = np.array([pan, lift, elbow, wrist, roll])
                q = self.ik(target, xdir, np.clip(seed, LO[:5], HI[:5]), 25)
                c = np.linalg.norm(self._resid(q, target, xdir))
                if c < bc:
                    best, bc = q, c
        return best, bc

    def choose_xdir(self, obs):
        """Pick the cube face normal for the jaw axis that IK reaches best."""
        w, x, y, z = obs["cube_quat"]
        yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
        cube = np.array(obs["cube"], float)
        radial = math.atan2(cube[1], cube[0] - 0.0388)
        options = []
        for k in range(4):
            a = yaw + k * math.pi / 2
            d = np.array([math.cos(a), math.sin(a), 0.0])
            q, c = self.ik_multi(cube, d)
            # tie-break: prefer the moving jaw on the radially outward side
            options.append((c + 0.001 * abs(math.sin((a - radial) / 2)) + 0.0002 * abs(q[4]), k, d, q))
        options.sort(key=lambda o: o[0])
        return options[0][2], options[0][3]

    def enter(self, name, t):
        self.phase = name
        self.t0 = t
        self.start = None

    def step(self, obs, t):
        q_all = np.array(obs["q_rad"], float)
        q = q_all[:5]
        ee = np.array(obs["ee"], float)
        cube = np.array(obs["cube"], float)
        goal = np.array(obs["goal"], float)
        self.calibrate(q, ee)

        if self.phase is None:
            self.q_des = q.copy()
            self.grip = float(obs["q"][5])
            self.enter("above", t)

        ph = self.phase
        tau = t - self.t0
        OPEN = 60.0

        if self.start is None:
            self.start_pt = _fk(self.q_des, self.pos, self.pos[5] + GRASP_OFF)[0]
            self.start_q = self.q_des.copy()
            self.start_grip = self.grip
            self.start = True
            if ph == "above":
                self.roll_dir, self.q_goal = self.choose_xdir(obs)
                self.goal_pt = np.array([cube[0], cube[1], 0.075])
                self.q_goal = self.ik(self.goal_pt, self.roll_dir, self.q_goal, 20)
            elif ph == "descend":
                self.goal_pt = np.array([cube[0], cube[1], 0.0135])
            elif ph == "lift":
                self.goal_pt = np.array([self.start_pt[0], self.start_pt[1], 0.085])
            elif ph == "carry":
                p = _fk(q, self.pos, self.pos[5] + GRASP_OFF)[0]
                self.held = cube - p
                self.goal_pt = np.array([goal[0] - self.held[0], goal[1] - self.held[1], 0.075])
                # jaw axis turns with the pan angle so the wrist stays comfortable
                a0 = math.atan2(self.start_pt[1], self.start_pt[0] - 0.0388)
                a1 = math.atan2(self.goal_pt[1], self.goal_pt[0] - 0.0388)
                self.dir0 = self.roll_dir.copy()
                self.turn = a1 - a0
                self.dir1 = _rz(self.turn) @ self.roll_dir
            elif ph == "lower":
                self.roll_dir = self.dir1
                self.corr = np.zeros(2)
                self.goal_pt = self.start_pt.copy()
                self.goal_pt[2] = 0.0138
            elif ph == "retreat":
                # move the fixed jaw off the cube, then go up
                R = _fk(self.q_des, self.pos)[1]
                side = -R[:, 0]  # -x: away from the cube on the fixed-jaw side
                side[2] = 0.0
                side /= np.linalg.norm(side) + 1e-9
                self.side_pt = self.start_pt + 0.006 * side
                self.goal_pt = self.side_pt + np.array([0.0, 0.0, 0.09])

        def smooth(x):
            x = min(max(x, 0.0), 1.0)
            return x * x * (3 - 2 * x)

        dur = {"above": 1.4, "descend": 1.2, "close": 0.7, "lift": 0.9, "carry": 1.8,
               "lower": 1.3, "open": 0.6, "retreat": 1.4, "done": 1e9}[ph]
        s = smooth(tau / dur)
        xdir = self.roll_dir

        if ph == "above":
            self.q_des = self.start_q + s * (self.q_goal - self.start_q)
            self.grip = self.start_grip + s * (OPEN - self.start_grip)
            if tau >= dur + 0.3:
                self.enter("descend", t)
        elif ph == "descend":
            pt = self.start_pt + s * (self.goal_pt - self.start_pt)
            self.q_des = self.ik(pt, xdir, self.q_des)
            if tau >= dur + 0.4:
                self.enter("close", t)
        elif ph == "close":
            self.grip = self.start_grip * (1 - s)
            if tau >= dur + 0.3:
                self.enter("lift", t)
        elif ph == "lift":
            pt = self.start_pt + s * (self.goal_pt - self.start_pt)
            self.q_des = self.ik(pt, xdir, self.q_des)
            if tau >= dur + 0.2:
                if cube[2] > 0.04:
                    self.enter("carry", t)
                elif self.tries < 2:
                    self.tries += 1
                    self.enter("above", t)
                else:
                    self.enter("carry", t)
        elif ph == "carry":
            # interpolate in polar coordinates about the pan axis (stays within reach)
            c = np.array([0.0388, 0.0])
            v0, v1 = self.start_pt[:2] - c, self.goal_pt[:2] - c
            a0, a1 = math.atan2(v0[1], v0[0]), math.atan2(v1[1], v1[0])
            r = np.linalg.norm(v0) * (1 - s) + np.linalg.norm(v1) * s
            a = a0 + (a1 - a0) * s
            z = self.start_pt[2] * (1 - s) + self.goal_pt[2] * s
            pt = np.array([c[0] + r * math.cos(a), c[1] + r * math.sin(a), z])
            xdir = _rz(self.turn * s) @ self.dir0
            self.q_des = self.ik(pt, xdir, self.q_des)
            if tau >= dur + 0.3:
                self.enter("lower", t)
        elif ph == "lower":
            # servo the held cube onto the goal
            if cube[2] > 0.018:
                self.corr += 0.03 * (goal[:2] - cube[:2])
                self.corr = np.clip(self.corr, -0.04, 0.04)
            pt = self.start_pt + s * (self.goal_pt - self.start_pt)
            pt[:2] += self.corr
            self.q_des = self.ik(pt, xdir, self.q_des)
            if tau >= dur + 0.6:
                self.enter("open", t)
        elif ph == "open":
            self.grip = self.start_grip + s * (OPEN - self.start_grip)
            if tau >= dur + 0.2:
                self.enter("retreat", t)
        elif ph == "retreat":
            if tau < 0.4:
                pt = self.start_pt + smooth(tau / 0.4) * (self.side_pt - self.start_pt)
            else:
                pt = self.side_pt + smooth((tau - 0.4) / 1.0) * (self.goal_pt - self.side_pt)
            self.q_des = self.ik(pt, xdir, self.q_des)
            if tau >= dur + 0.8:
                missed = np.linalg.norm(cube[:2] - goal[:2]) > 0.028
                if missed and t < 8.0 and self.tries < 2:
                    self.tries += 1
                    self.enter("above", t)
                else:
                    self.enter("done", t)

        # integral action against gravity sag
        err = self.q_des - q
        near = np.abs(err) < 0.12
        self.integ = np.clip(self.integ + 0.04 * err * near, -0.15, 0.15)
        cmd = np.concatenate([self.q_des + self.integ, [0.0]])
        out = _to_norm(np.clip(cmd, LO, HI))
        out[5] = self.grip
        meas = np.array(obs["q"], float)
        out[:5] = np.clip(out[:5], meas[:5] - 14.0, meas[:5] + 14.0)
        out[5] = min(max(out[5], meas[5] - 14.0), meas[5] + 14.0)
        return [float(v) for v in out]


_C = _Ctl()


def reset(seed: int) -> None:
    global _C
    _C = _Ctl()


def control(obs: dict, t: float) -> list[float]:
    return _C.step(obs, t)
