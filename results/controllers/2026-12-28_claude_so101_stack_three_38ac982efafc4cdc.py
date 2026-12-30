"""Scripted stack-three controller: analytic FK + damped least-squares IK + closed-loop state machine."""
import math
import numpy as np

LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])


def _rpy(r, p, y):
    cr, sr, cp, sp, cy, sy = math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y), math.sin(y)
    return np.array([[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
                     [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
                     [-sp, cp * sr, cp * cr]])


def _tf(xyz, rpy):
    T = np.eye(4)
    T[:3, :3] = _rpy(*rpy)
    T[:3, 3] = xyz
    return T


CHAIN = [
    _tf((0.0388353, 0.0, 0.0624), (math.pi, 0.0, -math.pi)),
    _tf((-0.0303992, -0.0182778, -0.0542), (-math.pi / 2, -math.pi / 2, 0.0)),
    _tf((-0.11257, -0.028, 0.0), (0.0, 0.0, math.pi / 2)),
    _tf((-0.1349, 0.0052, 0.0), (0.0, 0.0, -math.pi / 2)),
    _tf((0.0, -0.0611, 0.0181), (math.pi / 2, 0.0486795, math.pi)),
]
TIP = np.array([-0.0079, -0.000218, -0.0981274])


def fk(q, tool):
    """Return tool point (world) and gripper link rotation."""
    T = np.eye(4)
    for i in range(5):
        c, s = math.cos(q[i]), math.sin(q[i])
        Rz = np.array([[c, -s, 0, 0], [s, c, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1.0]])
        T = T @ CHAIN[i] @ Rz
    return T[:3, :3] @ tool + T[:3, 3], T[:3, :3]


def _res(q, pos, jaw, tool):
    p, R = fk(q, tool)
    down = -R[:, 2]
    return np.concatenate([p - pos,
                           0.04 * (down - np.array([0.0, 0.0, -1.0])),
                           0.025 * (R[:, 0] - jaw)])


def ik(pos, jaw, tool, q0, iters):
    q = np.clip(q0, LO, HI)
    for _ in range(iters):
        r = _res(q, pos, jaw, tool)
        J = np.empty((len(r), 5))
        for i in range(5):
            d = q.copy()
            d[i] += 1e-5
            J[:, i] = (_res(d, pos, jaw, tool) - r) / 1e-5
        # joints that would cross a limit are pinned there and the others re-solved
        free = np.ones(5, bool)
        dq = np.zeros(5)
        while free.any():
            Jf = J[:, free]
            rr = r + J[:, ~free] @ dq[~free]
            dq[free] = -np.linalg.solve(Jf.T @ Jf + 2e-6 * np.eye(Jf.shape[1]), Jf.T @ rr)
            over = free & ((q + dq > HI + 1e-9) | (q + dq < LO - 1e-9))
            if not over.any():
                break
            dq[over] = np.clip(q + dq, LO, HI)[over] - q[over]
            free &= ~over
        n = np.max(np.abs(dq))
        if n > 0.3:
            dq *= 0.3 / n
        q = np.clip(q + dq, LO, HI)
        if n < 1e-4:
            break
    return q


def yaw_of(quat):
    """Heading of a horizontal face normal, whichever face the cube rests on."""
    w, x, y, z = quat
    R = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
                  [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
                  [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])
    i = int(np.argmin(np.abs(R[2])))
    return math.atan2(R[1, i], R[0, i])


def best_grasp(pos, yaw, tool):
    """Choose the face-aligned jaw direction with the easiest posture."""
    best = None
    pan = -math.atan2(pos[1], pos[0] - 0.0388)
    for k in range(4):
        a = yaw + k * math.pi / 2
        jaw = np.array([math.cos(a), math.sin(a), 0.0])
        for roll in (-1.57, 0.0, 1.57):
            q = ik(pos, jaw, tool, np.array([pan, 0.0, 0.0, 1.3, roll]), 30)
            cost = np.linalg.norm(_res(q, pos, jaw, tool)) + 0.0006 * abs(q[4])
            if best is None or cost < best[0]:
                best = (cost, jaw, q)
    return best[1], best[2]


def smooth(s):
    s = min(max(s, 0.0), 1.0)
    return s * s * (3 - 2 * s)


S = {}


def reset(seed: int) -> None:
    S.clear()
    S.update(phase="plan", t0=0.0, bias=np.zeros(3), grip=50.0, q=None)


reset(0)

OPEN = 55.0
CLOSED = 4.0


def _go(phase, t):
    S["phase"] = phase
    S["t0"] = t
    S["start"] = None


def control(obs: dict, t: float) -> list[float]:
    qm = np.array(obs["q_rad"], float)[:5]
    ee = np.array(obs["ee"], float)
    cubes = {k: np.array(obs["cube_" + k], float) for k in "abc"}

    # correct the kinematic model against the observed tip position
    p, R = fk(qm, TIP)
    err = R.T @ (ee - p)
    if np.linalg.norm(err) < 0.03:
        S["bias"] += 0.05 * (err - S["bias"])
    tool = TIP + S["bias"]

    if S["q"] is None:
        S["q"] = qm.copy()
        S["grip"] = float(obs["q"][5])

    def on(u, l):
        return (np.linalg.norm(cubes[u][:2] - cubes[l][:2]) < 0.0115
                and abs(cubes[u][2] - cubes[l][2] - 0.025) < 0.004)

    ph = S["phase"]
    el = t - S["t0"]

    if ph == "plan":
        if not on("b", "c"):
            S["x"], S["y"] = "b", "c"
        elif not on("a", "b"):
            S["x"], S["y"] = "a", "b"
        else:
            _go("done", t)
        if S["phase"] == "plan":
            # behind schedule (e.g. after retries or a re-pick): move faster
            S["k"] = 0.75 if t > (9.0 if S["x"] == "b" else 19.0) else 1.0
            c = cubes[S["x"]]
            # tip goal relative to cube centre: beside the cube (fixed-jaw side) and slightly below centre
            guess = np.array([c[0], c[1], c[2]])
            jaw, _ = best_grasp(guess, yaw_of(obs["cube_%s_quat" % S["x"]]), tool)
            S["jaw"] = jaw
            S["pick"] = c - 0.0135 * jaw + np.array([0, 0, -0.005])
            above = S["pick"] + np.array([0, 0, 0.045])
            above[2] = max(above[2], 0.06 if S["x"] == "b" else 0.08)
            S["above"] = above
            pan = -math.atan2(above[1], above[0] - 0.0388)
            S["qgoal"] = ik(above, jaw, tool, np.array([pan, 0.0, 0.0, 1.3, S["q"][4]]), 40)
            S["qstart"] = S["q"].copy()
            S["dur"] = max(0.8, float(np.max(np.abs(S["qgoal"] - S["qstart"]))) / 1.8) * S["k"]
            S["corr"] = np.zeros(3)
            _go("approach", t)
        ph = S["phase"]
        el = 0.0

    x, y = S.get("x"), S.get("y")

    def cart(goal, dur, jaw, held=False, gain=0.04):
        """Move the reference point (tip, or held cube) along a line, with integral correction."""
        meas = cubes[x] if held else ee
        if S.get("start") is None:
            S["start"] = S["ref"].copy()
        s = smooth(el / dur)
        ref = S["start"] + s * (goal - S["start"])
        S["ref"] = ref
        g = gain if el > dur else 0.2 * gain
        S["corr"] = np.clip(S["corr"] + g * (ref - meas), -0.025, 0.025)
        if held:  # never wind up into pressing hard on the cube below
            S["corr"][2] = max(S["corr"][2], -0.012)
        target = ref + S["corr"] + (S["off"] if held else 0.0)
        S["q"] = ik(target, jaw, tool, S["q"], 4)

    if ph == "approach":
        S["grip"] = OPEN
        s = smooth(el / S["dur"])
        S["q"] = S["qstart"] + s * (S["qgoal"] - S["qstart"])
        if el > S["dur"] + 0.2:
            S["ref"] = S["above"].copy()
            # refresh the pick point from the current cube pose
            S["pick"] = cubes[x] - 0.0135 * S["jaw"] + np.array([0, 0, -0.005])
            S["above"][:2] = S["pick"][:2]
            _go("descend", t)

    elif ph == "descend":
        k = S["k"]
        cart(S["pick"], 0.9 * k, S["jaw"])
        if el > 1.6 * k or (el > 1.2 * k and np.linalg.norm(ee - S["pick"]) < 0.004):
            _go("close", t)

    elif ph == "close":
        S["grip"] = OPEN + smooth(el / 0.5) * (CLOSED - OPEN)
        if el > 0.7:
            S["off"] = ee - cubes[x]
            S["ref"] = cubes[x].copy()
            S["corr"] = np.zeros(3)
            S["zc"] = 0.066 if x == "b" else 0.087
            S["liftgoal"] = np.array([cubes[x][0], cubes[x][1], S["zc"]])
            _go("lift", t)

    elif ph == "lift":
        cart(S["liftgoal"], 0.7, S["jaw"], held=True)
        S["off"] += 0.1 * (ee - cubes[x] - S["off"])
        if el > 0.95:
            if cubes[x][2] < 0.045:
                _go("plan", t)
            else:
                above = np.array([cubes[y][0], cubes[y][1], S["zc"]])
                jaw, _ = best_grasp(above + S["off"], yaw_of(obs["cube_%s_quat" % y]), tool)
                S["jaw2"] = jaw
                S["jawstart"] = math.atan2(S["jaw"][1], S["jaw"][0])
                a1 = math.atan2(jaw[1], jaw[0])
                S["jawdelta"] = (a1 - S["jawstart"] + math.pi) % (2 * math.pi) - math.pi
                S["corr"] = np.zeros(3)
                S["carrydur"] = 1.5 * S["k"]
                S["retries"] = 0
                _go("carry", t)

    elif ph in ("carry", "lower"):
        if ph == "carry":
            dur = S["carrydur"]
            a = S["jawstart"] + smooth(el / dur) * S["jawdelta"]
            jaw = np.array([math.cos(a), math.sin(a), 0.0])
            goal = np.array([cubes[y][0], cubes[y][1], S["zc"]])
        else:
            dur = 1.1
            jaw = S["jaw2"]
            goal = cubes[y] + np.array([0, 0, 0.0255])
        # the tip-to-cube offset rotates with the gripper
        off = ee - cubes[x]
        S["off"] += 0.15 * (off - S["off"])
        cart(goal, dur, jaw, held=True)
        e = cubes[x] - cubes[y]
        dxy = np.linalg.norm(e[:2])
        if cubes[x][2] < 0.03:  # dropped: pick it up again
            _go("plan", t)
        elif ph == "carry":
            if el > dur + 0.7 or (el > dur + 0.1 and dxy < 0.006):
                _go("lower", t)
        else:
            touching = obs["cube_ab_contact" if x == "a" else "cube_bc_contact"] > 0
            good = el > 1.2 and dxy < 0.006 and e[2] < 0.0275
            # already resting well enough: let go instead of spending more time
            good = good or (el > 1.4 and touching and dxy < 0.008 and e[2] < 0.027)
            # resting off-centre: more pressing only shoves the lower cube around
            stuck = el > 1.6 and touching and dxy > 0.011 and S["retries"] < 2
            # out of time: a release now can still score, another retry cannot
            last_call = x == "a" and t > 27.8 and touching and dxy < 0.0118 and e[2] < 0.028
            may_retry = t < (13.0 if x == "b" else 24.5)
            if good or stuck or last_call or el > 2.4:
                if may_retry and S["retries"] < 2 and (dxy > 0.009 or e[2] > 0.029):
                    # still misaligned: raise the cube again instead of dropping it
                    S["retries"] += 1
                    S["ref"] = cubes[x].copy()
                    S["off"] = off.copy()
                    S["corr"] = np.zeros(3)
                    S["jawstart"] = math.atan2(S["jaw2"][1], S["jaw2"][0])
                    # a different wrist posture may reach where this one did not:
                    # first the grasping direction, then a quarter turn from it
                    a1 = math.atan2(S["jaw"][1], S["jaw"][0])
                    if S["retries"] == 2:
                        a1 += math.pi / 2
                    S["jawdelta"] = (a1 - S["jawstart"] + math.pi) % (2 * math.pi) - math.pi
                    S["jaw2"] = np.array([math.cos(a1), math.sin(a1), 0.0])
                    S["carrydur"] = 0.9
                    _go("carry", t)
                else:
                    S["ref"] = ee.copy()
                    S["qhold"] = S["q"].copy()
                    _go("release", t)

    elif ph == "release":
        S["q"] = S["qhold"]
        S["grip"] = CLOSED + smooth(el / 0.6) * (45.0 - CLOSED)
        if el > 0.7:
            S["ref"] = fk(S["q"], tool)[0]
            S["corr"] = np.zeros(3)
            S["side"] = S["ref"] - 0.004 * S["jaw2"]
            S["up"] = S["side"] + np.array([0, 0, 0.04])
            _go("backoff", t)

    elif ph in ("backoff", "retract"):
        goal = S["side"] if ph == "backoff" else S["up"]
        dur = 0.35 if ph == "backoff" else 0.8
        if S.get("start") is None:
            S["start"] = S["ref"].copy()
        S["ref"] = S["start"] + smooth(el / dur) * (goal - S["start"])
        S["q"] = ik(S["ref"], S["jaw2"], tool, S["q"], 4)
        if el > dur + 0.1:
            _go("retract" if ph == "backoff" else "plan", t)

    elif ph == "done":
        if el > 1.5 and not (on("b", "c") and on("a", "b")):
            _go("plan", t)

    cmd = (S["q"] - LO) / (HI - LO) * 200.0 - 100.0
    out = list(np.clip(cmd, -100, 100)) + [S["grip"]]
    meas = obs["q"]
    return [float(min(max(v, meas[i] - 14.0), meas[i] + 14.0)) for i, v in enumerate(out)]
