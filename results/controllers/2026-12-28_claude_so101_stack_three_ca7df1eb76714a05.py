"""Stack cube_b on cube_c, then cube_a on cube_b.

Own forward kinematics (SO-101 Menagerie chain) + damped least squares IK,
Cartesian way-point state machine, integral compensation of servo sag.
"""
import math
import numpy as np

DT = 0.02

LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385, -0.17453])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121, 1.74533])


def _quat(w, x, y, z):
    n = math.sqrt(w * w + x * x + y * y + z * z)
    w, x, y, z = w / n, x / n, y / n, z / n
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])


CHAIN = [
    (np.array([0.0388353, 0.0, 0.0624]), _quat(0, 0, -1, 0)),
    (np.array([-0.0303992, -0.0182778, -0.0542]), _quat(0.5, -0.5, -0.5, -0.5)),
    (np.array([-0.11257, -0.028, 0.0]), _quat(1, 0, 0, 1)),
    (np.array([-0.1349, 0.0052, 0.0]), _quat(1, 0, 0, -1)),
    (np.array([0.0, -0.0611, 0.0181]), _quat(0.0172091, -0.0172091, 0.706897, 0.706897)),
]
TIP = np.array([-0.0079, -0.000218121, -0.0981274])
PAN_XY = np.array([0.0388353, 0.0])


def fk(q):
    """Tip position and gripper body rotation."""
    p = np.zeros(3)
    R = np.eye(3)
    for i in range(5):
        pos, rot = CHAIN[i]
        p = p + R @ pos
        R = R @ rot
        c, s = math.cos(q[i]), math.sin(q[i])
        R = R @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p + R @ TIP, R


def azimuth(p):
    return math.atan2(p[1] - PAN_XY[1], p[0] - PAN_XY[0])


def frame(p, psi, delta):
    """Desired approach direction and jaw axis (fixed -> moving jaw)."""
    az = azimuth(p)
    radial = np.array([math.cos(az), math.sin(az), 0.0])
    a = math.sin(delta) * radial + np.array([0.0, 0.0, -math.cos(delta)])
    u = np.array([math.cos(az + psi), math.sin(az + psi), 0.0])
    u = u - a * float(a @ u)
    return a, u / np.linalg.norm(u)


W_A, W_U = 0.07, 0.03


def _res(q, p, a, u):
    tip, R = fk(q)
    return np.concatenate([tip - p, W_A * (-R[:, 2] - a), W_U * (R[:, 0] - u)])


def ik(p, a, u, q0, iters):
    q = np.clip(np.array(q0, float), LO[:5], HI[:5])
    r = _res(q, p, a, u)
    lam = 1e-5
    for _ in range(iters):
        J = np.zeros((9, 5))
        for i in range(5):
            dq = q.copy()
            dq[i] += 1e-5
            J[:, i] = (_res(dq, p, a, u) - r) / 1e-5
        step = np.linalg.solve(J.T @ J + lam * np.eye(5), -J.T @ r)
        qn = np.clip(q + np.clip(step, -0.4, 0.4), LO[:5], HI[:5])
        rn = _res(qn, p, a, u)
        if rn @ rn < r @ r:
            q, r = qn, rn
            lam = max(lam * 0.3, 1e-7)
            if np.abs(step).max() < 1e-4:
                break
        else:
            lam *= 10
            if lam > 1:
                break
    return q, r


def solve_global(p, psi, delta):
    a, u = frame(p, psi, delta)
    pan = -azimuth(p)
    best = None
    for roll in (-1.57, 0.0, 1.57):
        q, r = ik(p, a, u, [pan, -0.1, 0.2, 1.4, roll], 25)
        if best is None or r @ r < best[1] @ best[1]:
            best = (q, r)
        if r @ r < 2e-5:
            break
    q, r = best
    return q, np.linalg.norm(r[:3]), np.linalg.norm(r[3:6]) / W_A, np.linalg.norm(r[6:]) / W_U


def wrap(x):
    return (x + math.pi) % (2 * math.pi) - math.pi


def yaw_of(quat):
    w, x, y, z = quat
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


class Ctl:
    def __init__(self):
        self.phase = "start"
        self.t0 = 0.0
        self.integ = np.zeros(5)
        self.bias = np.zeros(3)
        self.qsol = None
        self.sp = None          # current tip set point
        self.psi = 0.0
        self.delta = 0.0
        self.grip = 50.0
        self.obj = "cube_b"
        self.sup = "cube_c"
        self.corr = np.zeros(3)
        self.off = None
        self.path = None

    def go(self, phase, t, obs):
        self.phase = phase
        self.t0 = t
        self.path = None
        print("t=%.2f %s %s tip=%s a=%s b=%s c=%s fkerr=%s" % (
            t, phase, self.obj, np.round(obs["ee"], 3).tolist(),
            np.round(obs["cube_a"], 3).tolist(), np.round(obs["cube_b"], 3).tolist(),
            np.round(obs["cube_c"], 3).tolist(), np.round(self.bias, 4).tolist()))

    def move(self, t, goal, psi, speed, minT=0.3):
        """Advance the set point along a smooth line; True once finished."""
        if self.path is None:
            start = self.sp.copy()
            T = max(minT, np.linalg.norm(goal - start) / speed, abs(psi - self.psi) / 2.0)
            self.path = (start, self.psi, T, t)
        start, psi0, T, t0 = self.path
        s = min(1.0, (t - t0 + DT) / T)
        s = s * s * (3 - 2 * s)
        self.sp = start + s * (goal - start)
        self.psi = psi0 + s * (psi - psi0)
        return t - t0 >= T

    def choose(self, obs):
        """Pick gripper pitch and yaws; a generator doing one IK solve per step."""
        c = np.array(obs[self.obj])
        s = np.array(obs[self.sup])
        level = 1 if self.obj == "cube_b" else 2
        cy = yaw_of(obs[self.obj + "_quat"])
        sy = yaw_of(obs[self.sup + "_quat"])
        place = np.array([s[0], s[1], 0.0125 + 0.025 * level - 0.002])
        high = place + [0, 0, 0.012]
        grasp = np.array([c[0], c[1], 0.009])
        best = None
        for deg in (0, 6, 12, 18, 25, 32):
            d = math.radians(deg)
            places = []
            for m in range(4):
                yaw2 = cy + wrap(4 * (sy - cy)) / 4 + m * math.pi / 2
                u2 = np.array([math.cos(yaw2), math.sin(yaw2), 0.0])
                psi2 = wrap(yaw2 - azimuth(s))
                q2, ep2, ea2, _ = solve_global(place - 0.015 * u2, psi2, d)
                yield
                q3, ep3, ea3, _ = solve_global(high - 0.015 * u2, psi2, d)
                yield
                places.append((psi2, q2, ep2, ea2, ep3, ea3))
            for k in range(4):
                yaw = cy + k * math.pi / 2
                u = np.array([math.cos(yaw), math.sin(yaw), 0.0])
                psi = wrap(yaw - azimuth(c))
                q1, ep, ea, eu = solve_global(grasp - 0.015 * u, psi, d)
                yield
                if ep > 0.004:
                    continue
                for psi2, q2, ep2, ea2, ep3, ea3 in places:
                    cost = (300 * (ep + ep2 + 0.5 * ep3) + 3 * (ea + ea2 + 0.3 * ea3) + eu
                            + 0.25 * (abs(q1[4]) + abs(q2[4])) + 0.15 * abs(q2[4] - q1[4])
                            + 0.5 * d + 2 * d * abs(math.cos(psi)))
                    if best is None or cost < best[0]:
                        best = (cost, d, psi, psi2)
            if best is not None and best[0] < 1.2:
                break
        if best is None:
            best = (0, 0.0, math.pi / 2, math.pi / 2)
        _, self.delta, self.psi_pick, self.psi_place = best
        print("choose cost=%.2f delta=%.2f psi=%.2f/%.2f" % best)

    def stacked(self, obs, top, bot):
        a, b = np.array(obs[top]), np.array(obs[bot])
        return abs(a[2] - b[2] - 0.025) < 0.004 and math.hypot(*(a[:2] - b[:2])) < 0.0118

    def next_task(self, obs, t):
        if not self.stacked(obs, "cube_b", "cube_c"):
            self.obj, self.sup = "cube_b", "cube_c"
        elif not self.stacked(obs, "cube_a", "cube_b"):
            self.obj, self.sup = "cube_a", "cube_b"
        else:
            self.go("done", t, obs)
            return
        self.planner = self.choose(obs)
        self.go("plan", t, obs)

    def step(self, obs, t):
        qm = np.array(obs["q_rad"][:5], float)
        ee = np.array(obs["ee"], float)
        tipm, Rm = fk(qm)
        if self.sp is None:
            self.sp = ee.copy()
            self.qsol = qm.copy()
            self.qhome = qm.copy()
        self.bias += 0.05 * (np.clip(ee - tipm, -0.02, 0.02) - self.bias)
        el = t - self.t0
        obj = np.array(obs[self.obj])
        sup = np.array(obs[self.sup])
        con = obs[self.obj + "_contacts"]
        level = 1 if self.obj == "cube_b" else 2
        joint_cmd = None

        if self.phase == "start":
            self.next_task(obs, t)

        ph = self.phase
        if ph == "plan":
            # hold still while planning
            if self.qhome is not None:
                joint_cmd = self.qhome
            try:
                next(self.planner)
            except StopIteration:
                self.go("hover", t, obs)
        elif ph == "hover":
            self.grip = 42.0
            u = frame(obj, self.psi_pick, self.delta)[1]
            goal = obj - 0.015 * u
            goal[2] = 0.072
            if self.qhome is not None:
                # first transit in joint space
                if self.path is None:
                    a, uu = frame(goal, self.psi_pick, self.delta)
                    q1 = solve_global(goal, self.psi_pick, self.delta)[0]
                    self.path = (self.qhome.copy(), q1, max(1.0, np.abs(q1 - self.qhome).max() / 1.6), t)
                q0, q1, T, ts = self.path
                s = min(1.0, (t - ts) / T)
                joint_cmd = q0 + (s * s * (3 - 2 * s)) * (q1 - q0)
                self.qsol = joint_cmd
                self.sp = goal.copy()
                self.psi = self.psi_pick
                if t - ts > T + 0.3:
                    self.qhome = None
                    self.go("descend", t, obs)
            elif self.move(t, goal, self.psi_pick, 0.22, 0.5) and el > self.path[2] + 0.2:
                self.go("descend", t, obs)
        elif ph == "descend":
            self.qhome = None
            u = frame(obj, self.psi_pick, self.delta)[1]
            goal = obj - 0.015 * u
            goal[2] = 0.009
            if self.path is None:
                self.graspgoal = goal
            if self.move(t, self.graspgoal, self.psi_pick, 0.07, 0.8) and el > self.path[2] + 0.3:
                self.go("close", t, obs)
        elif ph == "close":
            self.grip = max(0.0, 42.0 - 80.0 * el)
            if el > 0.9:
                self.go("lift", t, obs)
        elif ph == "lift":
            self.grip = 0.0
            goal = self.graspgoal.copy()
            goal[2] = 0.064 if level == 1 else 0.078
            if self.move(t, goal, self.psi_pick, 0.11, 0.6) and el > self.path[2] + 0.2:
                if obj[2] > 0.035 and con[0] > 0 and con[1] > 0:
                    self.off = Rm.T @ (obj - ee)
                    self.corr = np.zeros(3)
                    self.go("carry", t, obs)
                else:
                    self.go("abort", t, obs)
        elif ph in ("carry", "lower"):
            self.grip = 0.0
            if con[0] + con[1] > 0 and np.linalg.norm(obj - ee) < 0.05:
                self.off += 0.1 * (Rm.T @ (obj - ee) - self.off)
            hi = sup[2] + 0.025 + (0.017 if level == 1 else 0.018)
            lo = sup[2] + 0.025 - 0.0015
            if ph == "carry":
                z = hi
            else:
                z = max(lo, hi - 0.022 * el)
            target = np.array([sup[0], sup[1], z])
            # orientation expected at the target
            a, u = frame(target, self.psi_place, self.delta)
            y = np.cross(-a, u)
            Rd = np.column_stack([u, y, -a])
            goal = target - Rd @ self.off
            near = math.hypot(*(obj[:2] - sup[:2])) < 0.03
            if near and (ph == "lower" or el > 1.0):
                err = target - obj
                err[2] = 0.0
                if not (ph == "lower" and obj[2] - sup[2] < 0.028):
                    self.corr = np.clip(self.corr + 0.03 * err, -0.02, 0.02)
            if ph == "carry":
                if self.path is None:
                    self.carrygoal = goal
                done = self.move(t, self.carrygoal + self.corr, self.psi_place, 0.13, 1.0)
                if con[0] + con[1] == 0 and obj[2] < 0.03:
                    self.go("abort", t, obs)
                elif done:
                    # track the live goal after the path has finished
                    self.sp = goal + self.corr
                    e = math.hypot(*(obj[:2] - sup[:2]))
                    extra = el - self.path[2]
                    if (extra > 0.5 and e < 0.004) or extra > 1.8:
                        self.go("lower", t, obs)
            else:
                self.sp = goal + self.corr
                self.psi = self.psi_place
                key = "cube_bc_contact" if level == 1 else "cube_ab_contact"
                landed = obs[key] > 0 and obj[2] - sup[2] < 0.0265
                if (landed and el > 0.3) or el > (hi - lo) / 0.022 + 0.6:
                    self.relsp = self.sp.copy()
                    self.go("open", t, obs)
        elif ph == "open":
            self.sp = self.relsp.copy()
            self.grip = min(36.0, 45.0 * el)
            if el > 1.0:
                self.go("slide", t, obs)
        elif ph == "slide":
            self.grip = 36.0
            u = frame(self.relsp, self.psi, self.delta)[1]
            goal = self.relsp - 0.007 * u + np.array([0, 0, 0.004])
            if self.move(t, goal, self.psi, 0.025, 0.4):
                self.go("up", t, obs)
                self.upgoal = goal + np.array([0, 0, 0.0])
                self.upgoal[2] = 0.074 if level == 1 else 0.098
        elif ph == "up":
            self.grip = 36.0
            if self.move(t, self.upgoal, self.psi, 0.08, 0.5) and el > self.path[2] + 0.2:
                self.next_task(obs, t)
        elif ph == "abort":
            self.grip = 42.0
            goal = np.array([self.sp[0], self.sp[1], 0.08])
            if self.path is not None:
                goal[:2] = self.path[0][:2]
            if self.move(t, goal, self.psi, 0.1, 0.5):
                self.next_task(obs, t)
        elif ph == "done":
            self.grip = 36.0
            az = azimuth(self.upgoal)
            goal = self.upgoal - 0.035 * np.array([math.cos(az), math.sin(az), 0.0])
            goal[2] = 0.11
            self.move(t, goal, self.psi, 0.05, 1.0)
            if el > 2.5 and not (self.stacked(obs, "cube_a", "cube_b")
                                 and self.stacked(obs, "cube_b", "cube_c")) and t < 20.0:
                self.next_task(obs, t)

        if joint_cmd is None:
            a, u = frame(self.sp, self.psi, self.delta)
            p = self.sp - self.bias
            q, _ = ik(p, a, u, self.qsol, 6)
            self.qsol = q
            qdes = q
            self.integ = np.clip(self.integ + 0.04 * np.clip(qdes - qm, -0.08, 0.08), -0.15, 0.15)
        else:
            qdes = joint_cmd

        cmd_rad = qdes + self.integ
        cmd = (cmd_rad - LO[:5]) / (HI[:5] - LO[:5]) * 200.0 - 100.0
        meas = np.array(obs["q"], float)
        out = np.append(cmd, self.grip)
        out = np.clip(out, meas - 12.5, meas + 12.5)
        out[:5] = np.clip(out[:5], -100.0, 100.0)
        out[5] = min(100.0, max(0.0, out[5]))
        return [float(v) for v in out]


_ctl = Ctl()


def reset(seed: int) -> None:
    global _ctl
    _ctl = Ctl()


def control(obs: dict, t: float) -> list[float]:
    return _ctl.step(obs, t)
