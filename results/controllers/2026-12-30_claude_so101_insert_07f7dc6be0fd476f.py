"""Peg-in-square-hole controller: own FK/IK plus closed-loop servoing on the peg pose."""
import math

import numpy as np

LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])


def quat2mat(q):
    w, x, y, z = np.asarray(q, float) / np.linalg.norm(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


# (position, rotation) of each body in its parent; every joint turns about local z.
CHAIN = [
    (np.array([0.0388353, 0.0, 0.0624]), quat2mat([0, 0, 1, 0])),
    (np.array([-0.0303992, -0.0182778, -0.0542]), quat2mat([0.5, -0.5, -0.5, -0.5])),
    (np.array([-0.11257, -0.028, 0.0]), quat2mat([1, 0, 0, 1])),
    (np.array([-0.1349, 0.0052, 0.0]), quat2mat([1, 0, 0, -1])),
    (np.array([0.0, -0.0611, 0.0181]), quat2mat([0.0172091, -0.0172091, 0.706897, 0.706897])),
]
SITE = np.array([-0.0079, -0.000218, -0.0981274])


def fk(q, cal):
    """cal = [5 joint offsets, 3 base shift, 3 tool shift]. Returns ee position and gripper rotation."""
    p = cal[5:8].copy()
    R = np.eye(3)
    for i, (bp, bR) in enumerate(CHAIN):
        p = p + R @ bp
        R = R @ bR
        a = q[i] + cal[i]
        c, s = math.cos(a), math.sin(a)
        R = R @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p + R @ (SITE + cal[8:11]), R


def rotvec(v):
    a = np.linalg.norm(v)
    if a < 1e-9:
        return np.eye(3)
    k = v / a
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + math.sin(a) * K + (1 - math.cos(a)) * K @ K


def ik(pos, yaw, tilt, q0, cal, iters=4):
    """Gripper pointing down (rotated by tilt), closing axis at world angle yaw."""
    Rc = rotvec(np.array([tilt[0], tilt[1], 0.0]))
    a_des = Rc @ np.array([0.0, 0.0, -1.0])
    x_des = Rc @ np.array([math.cos(yaw), math.sin(yaw), 0.0])

    def res(q):
        p, R = fk(q, cal)
        return np.concatenate([p - pos, 0.05 * (-R[:, 2] - a_des), 0.03 * (R[:, 0] - x_des)])

    q = np.clip(np.array(q0, float), LO, HI)
    for _ in range(iters):
        r = res(q)
        J = np.empty((9, 5))
        for i in range(5):
            d = q.copy()
            d[i] += 1e-5
            J[:, i] = (res(d) - r) / 1e-5
        dq = -np.linalg.solve(J.T @ J + 2e-6 * np.eye(5), J.T @ r)
        q = np.clip(q + np.clip(dq, -0.3, 0.3), LO, HI)
    return q, float(np.linalg.norm(res(q)))


def wrap(a, period=2 * math.pi):
    return (a + period / 2) % period - period / 2


def solve_global(pos, yaw, cal):
    best = None
    pan = -math.atan2(pos[1], pos[0] - 0.0388)
    for roll in (-1.6, 0.0, 1.6):
        for lift, elbow, wf in ((0.0, 0.0, 1.5), (-0.4, 0.5, 1.4), (0.4, -0.4, 1.5)):
            q, e = ik(pos, yaw, (0, 0), [pan, lift, elbow, wf, roll], cal, 15)
            cost = e + 0.0005 * abs(q[4])
            if best is None or cost < best[0]:
                best = (cost, q, e)
    return best


class Controller:
    def __init__(self):
        self.cal = np.zeros(11)
        self.samples = []
        self.step = 0
        self.phase = None
        self.t0 = 0.0
        self.integ = np.zeros(5)
        self.grip = 45.0
        self.offset = 0.009  # ee sits this far toward the fixed jaw from the peg centre
        self.attempt = 0
        self.insert_try = 0

    # ---------- helpers ----------
    def calibrate(self, q, ee):
        if self.step % 8 == 1 and len(self.samples) < 60:
            self.samples.append((q.copy(), ee.copy()))
        if self.step % 40 != 1:
            return
        sig = np.array([0.02] * 5 + [0.003] * 6)
        for _ in range(2):
            def res(c):
                r = [(fk(a, c)[0] - b) / 0.0015 for a, b in self.samples]
                return np.concatenate(r + [c / sig])
            r = res(self.cal)
            if max(np.linalg.norm(fk(a, self.cal)[0] - b) for a, b in self.samples) < 0.0015:
                return
            J = np.empty((len(r), 11))
            for i in range(11):
                d = self.cal.copy()
                d[i] += 1e-5
                J[:, i] = (res(d) - r) / 1e-5
            self.cal = self.cal - np.linalg.solve(J.T @ J + 1e-6 * np.eye(11), J.T @ r)

    def set_phase(self, name, t, obs):
        self.phase = name
        self.t0 = t
        peg, sock = np.array(obs["peg"]), np.array(obs["socket"])
        fkerr = np.linalg.norm(fk(np.array(obs["q_rad"][:5]), self.cal)[0] - np.array(obs["ee"]))
        print(f"t={t:.2f} {name} peg={np.round(peg, 4)} d_sock={np.round(peg[:2] - sock[:2], 4)} "
              f"ee={np.round(obs['ee'], 4)} fkerr={fkerr:.4f} con={list(obs['peg_contacts'])} "
              f"grip={obs['q'][5]:.1f} tiltcos={quat2mat(obs['peg_quat'])[2, 2]:.3f}")

    def joint_move(self, goal, dur, t):
        self.jm = (self.q_cmd.copy(), goal.copy(), t, dur)

    def joint_step(self, t):
        a, b, t0, dur = self.jm
        s = min(1.0, (t - t0) / dur)
        self.q_cmd = a + (b - a) * s * s * (3 - 2 * s)
        return s >= 1.0

    def cart_step(self, target, speed):
        d = target - self.pos
        n = np.linalg.norm(d)
        lim = speed * 0.02
        self.pos = target.copy() if n <= lim else self.pos + d * lim / n
        self.q_cmd, _ = ik(self.pos + self.corr, self.yaw + self.yaw_corr, self.tilt, self.q_cmd, self.cal, 2)
        return n <= lim

    # ---------- planning ----------
    def plan_grasp(self, obs, t):
        peg = np.array(obs["peg"])
        R = quat2mat(obs["peg_quat"])
        pyaw = math.atan2(R[1, 0], R[0, 0])
        radial = math.atan2(peg[1], peg[0] - 0.0388)
        base = radial + wrap(pyaw - radial, math.pi / 2)
        best = None
        for yaw in (base, base + math.pi):
            g = peg - self.offset * np.array([math.cos(yaw), math.sin(yaw), 0.0])
            g[2] = 0.095
            sol = solve_global(g, yaw, self.cal)
            if best is None or sol[0] < best[0][0]:
                best = (sol, yaw, g)
        (_, q, _), self.yaw, self.above = best
        self.grasp = np.array([self.above[0], self.above[1], 0.037])
        self.pos = self.above.copy()
        self.corr = np.zeros(3)
        self.yaw_corr = 0.0
        self.tilt = np.zeros(2)
        self.joint_move(q, 1.4, t)
        self.set_phase("approach", t, obs)

    def plan_transport(self, obs, t):
        sock = np.array(obs["socket"])
        R = quat2mat(obs["peg_quat"])
        S = quat2mat(obs["socket_quat"])
        dyaw = wrap(math.atan2(S[1, 0], S[0, 0]) - math.atan2(R[1, 0], R[0, 0]), math.pi / 2)
        cur = fk(self.q_cmd, self.cal)[1][:, 0]
        cur_yaw = math.atan2(cur[1], cur[0])
        ee = np.array(obs["ee"])
        rel = np.array(obs["peg"]) - ee  # peg centre relative to ee
        radial = math.atan2(sock[1], sock[0] - 0.0388)
        best = None
        for k in range(4):
            yaw = cur_yaw + dyaw + k * math.pi / 2
            c, s = math.cos(yaw - cur_yaw), math.sin(yaw - cur_yaw)
            g = np.array([sock[0] - (c * rel[0] - s * rel[1]), sock[1] - (s * rel[0] + c * rel[1]), 0.09])
            sol = solve_global(g, yaw, self.cal)
            off = abs(wrap(yaw - radial, math.pi))
            cost = sol[2] + 0.003 * off + 0.001 * abs(sol[1][4] - self.q_cmd[4]) + (0.01 if abs(sol[1][4]) > 2.4 else 0)
            if best is None or cost < best[0]:
                best = (cost, sol[1], yaw, g)
        _, q, self.yaw, g = best
        self.yaw_corr = 0.0
        self.pos = g.copy()
        self.hover = g.copy()
        self.corr = np.zeros(3)
        self.joint_move(q, 1.6, t)
        self.set_phase("transport", t, obs)

    def servo_peg(self, obs, gain_xy):
        """Integrate peg xy, yaw and tilt errors into gripper target corrections."""
        peg, sock = np.array(obs["peg"]), np.array(obs["socket"])
        R = quat2mat(obs["peg_quat"])
        S = quat2mat(obs["socket_quat"])
        err = sock[:2] - peg[:2]
        dyaw = wrap(math.atan2(S[1, 0], S[0, 0]) - math.atan2(R[1, 0], R[0, 0]), math.pi / 2)
        e = err * gain_xy
        n = np.linalg.norm(e)
        if n > 0.0006:
            e *= 0.0006 / n
        self.corr[:2] = np.clip(self.corr[:2] + e, -0.035, 0.035)
        self.yaw_corr = float(np.clip(self.yaw_corr + 0.05 * dyaw, -0.6, 0.6))
        u = R[:, 2]
        self.tilt = np.clip(self.tilt + 0.03 * np.array([u[1], -u[0]]), -0.3, 0.3)
        return float(np.linalg.norm(err)), abs(dyaw), math.acos(min(1.0, u[2]))

    # ---------- main ----------
    def __call__(self, obs, t):
        self.step += 1
        q = np.array(obs["q_rad"][:5], float)
        ee = np.array(obs["ee"], float)
        peg = np.array(obs["peg"], float)
        sock = np.array(obs["socket"], float)
        con = obs["peg_contacts"]
        gmeas = float(obs["q"][5])
        upright = quat2mat(obs["peg_quat"])[2, 2]
        self.calibrate(q, ee)
        if self.phase is None:
            self.q_cmd = q.copy()
            self.plan_grasp(obs, t)
        el = t - self.t0
        ph = self.phase

        if ph == "approach":
            self.grip = 42.0
            if self.joint_step(t) and el > 1.6:
                self.set_phase("descend", t, obs)
        elif ph == "descend":
            done = self.cart_step(self.grasp, 0.06)
            # nudge sideways if a jaw touches the peg on the way down
            x = np.array([math.cos(self.yaw), math.sin(self.yaw), 0.0])
            if not done and (con[0] > 0) != (con[1] > 0):
                d = 0.0004 if con[0] > 0 else -0.0004
                self.offset = float(np.clip(self.offset + d, 0.0, 0.018))
                self.grasp -= d * x
                self.pos -= d * x
            if done and el > 1.0:
                self.set_phase("close", t, obs)
        elif ph == "close":
            self.cart_step(self.grasp, 0.03)
            if con[0] > 0 and con[1] > 0:
                self.grip = gmeas - 9.0
                self.set_phase("squeeze", t, obs)
            else:
                self.grip = max(0.0, self.grip - 0.6)
                if el > 2.0:
                    self.set_phase("squeeze", t, obs)
        elif ph == "squeeze":
            self.cart_step(self.grasp, 0.03)
            if el > 0.35:
                self.lift = np.array([self.grasp[0], self.grasp[1], 0.09])
                self.set_phase("lift", t, obs)
        elif ph == "lift":
            if self.cart_step(self.lift, 0.08) and el > 1.0:
                if peg[2] > 0.05 and con[0] > 0 and con[1] > 0:
                    self.plan_transport(obs, t)
                else:
                    self.attempt += 1
                    self.offset = [0.009, 0.005, 0.012, 0.002, 0.015][self.attempt % 5]
                    self.set_phase("reopen", t, obs)
        elif ph == "reopen":
            self.grip = 42.0
            if el > 0.5:
                self.plan_grasp(obs, t)
        elif ph == "transport":
            if self.joint_step(t) and el > 1.9:
                self.set_phase("align", t, obs)
        elif ph == "align":
            self.cart_step(self.hover, 0.05)
            exy, eyaw, _ = self.servo_peg(obs, 0.05)
            # lower until the peg bottom is just above the socket
            zerr = 0.052 - peg[2]
            self.hover[2] = float(np.clip(self.hover[2] + np.clip(zerr, -0.0006, 0.0006), 0.045, 0.11))
            still = np.linalg.norm(obs["peg_vel"]) < 0.02
            if (el > 1.0 and exy < 0.001 and eyaw < 0.04 and abs(zerr) < 0.004 and still) or el > 3.5:
                self.zdes = float(peg[2])
                self.set_phase("insert", t, obs)
        elif ph == "insert":
            exy, eyaw, _ = self.servo_peg(obs, 0.05)
            lag = peg[2] - self.zdes
            if lag < 0.004:
                rate = 0.00025 if exy < 0.0015 and eyaw < 0.07 else 0.00006
                self.zdes = max(0.022, self.zdes - rate)
                self.hover[2] -= rate
            target = self.hover.copy()
            if lag > 0.003:  # resting on the rim: spiral search
                r = min(0.0018, 0.0004 * el)
                target[:2] += r * np.array([math.cos(7 * t), math.sin(7 * t)])
            self.cart_step(target, 0.05)
            if peg[2] < 0.0265 and exy < 0.003:
                self.set_phase("open", t, obs)
                self.open_to = gmeas + 13.0
            elif el > 5.0 and peg[2] > 0.04 and self.insert_try < 2 and t < 14:
                self.insert_try += 1
                self.hover[2] += 0.012
                self.set_phase("align", t, obs)
        elif ph == "open":
            self.grip = min(self.open_to, self.grip + 0.7)
            self.cart_step(self.hover, 0.02)
            if el > 0.7:
                yaw = self.yaw + self.yaw_corr
                self.away = self.hover - 0.005 * np.array([math.cos(yaw), math.sin(yaw), 0.0])
                self.set_phase("sidestep", t, obs)
        elif ph == "sidestep":
            if self.cart_step(self.away, 0.012) and el > 0.6:
                self.up = self.away + np.array([0.0, 0.0, 0.07])
                self.set_phase("retreat", t, obs)
        elif ph == "retreat":
            self.cart_step(self.up, 0.05)
            # the peg came out of the hole or was never seated: try again
            if el > 2.0 and t < 11 and upright > 0.98 and peg[2] < 0.05 and (
                    np.linalg.norm(peg[:2] - sock[:2]) > 0.02):
                self.plan_grasp(obs, t)

        # integral action against gravity sag
        if self.phase not in ("approach", "transport"):
            self.integ = np.clip(self.integ + 0.04 * np.clip(self.q_cmd - q, -0.05, 0.05), -0.12, 0.12)
        out = (self.q_cmd + self.integ - LO) / (HI - LO) * 200.0 - 100.0
        return [float(v) for v in np.clip(out, -100, 100)] + [float(np.clip(self.grip, 0, 100))]


_c = Controller()


def reset(seed: int) -> None:
    global _c
    _c = Controller()


def control(obs: dict, t: float) -> list[float]:
    return _c(obs, t)
