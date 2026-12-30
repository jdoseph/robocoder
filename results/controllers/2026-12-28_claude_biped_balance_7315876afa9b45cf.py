"""Balance controller: ankle strategy (CoP control) plus hip strategy (torso bend).

Each joint torque is requested through the position servo:
    target = q + (tau + kv * qd) / kp
Link pitches add up: thigh = torso + hip, shin = thigh + knee, foot = shin + ankle.
"""
import math

KP, KV = 200.0, 10.0
G = 9.81
L = 0.3                       # thigh and shin length
M_TORSO, H_TORSO = 5.5, 0.22  # torso mass and (estimated) CoM height above hip
M_THIGH, M_SHIN, M_FOOT = 1.4, 1.0, 0.5   # estimated split of each 2.9 kg leg
MASS = M_TORSO + 2 * (M_THIGH + M_SHIN + M_FOOT)


def clip(x, lo, hi):
    return max(lo, min(hi, x))


def control(obs: dict, t: float) -> list[float]:
    q, qd = obs["q"], obs["qd"]
    p, pd = obs["torso_pitch"], obs["torso_pitch_rate"]
    vx = obs["torso_vel"][0]

    # CoM position relative to the ankles (x), its velocity and height.
    mx = M_TORSO * H_TORSO * math.sin(p)
    mv = M_TORSO * H_TORSO * math.cos(p) * pd
    mz = M_TORSO * (0.65 + H_TORSO * math.cos(p))
    ankle_x = 0.0             # ankle position relative to the hip
    ankle_v = 0.0
    for i in (0, 3):
        a = p + q[i]
        b = a + q[i + 1]
        ad = pd + qd[i]
        bd = ad + qd[i + 1]
        knee_x, knee_v = -L * math.sin(a), -L * math.cos(a) * ad
        ank_x = knee_x - L * math.sin(b)
        ank_v = knee_v - L * math.cos(b) * bd
        mx += M_THIGH * 0.5 * knee_x + M_SHIN * 0.5 * (knee_x + ank_x) + M_FOOT * ank_x
        mv += M_THIGH * 0.5 * knee_v + M_SHIN * 0.5 * (knee_v + ank_v) + M_FOOT * ank_v
        mz += M_THIGH * 0.5 + M_SHIN * 0.25 + M_FOOT * 0.02
        ankle_x += 0.5 * ank_x
        ankle_v += 0.5 * ank_v

    x = mx / MASS - ankle_x               # CoM ahead of the ankles
    v = vx + mv / MASS                    # CoM velocity in the world
    h = max(0.4, mz / MASS)
    xi = x + v * math.sqrt(h / G)         # capture point

    # Desired centre of pressure, kept inside the feet.
    cop = clip(3.0 * xi, -0.145, 0.145)
    n_contact = max(1, sum(1 for c in obs["foot_contact"] if c))
    ankle_tau = MASS * G * cop / n_contact

    # Hip strategy: bend toward the fall when the ankles cannot cope alone.
    excess = math.copysign(max(0.0, abs(xi) - 0.04), xi)
    p_ref = clip(5.5 * excess, -0.42, 0.42)

    action = [0.0] * 6
    for leg, i in enumerate((0, 3)):
        # Hip: regulate torso pitch.
        hip_tau = 0.5 * (220.0 * (p - p_ref) + 35.0 * pd)
        hip_tau = clip(hip_tau, -60.0, 60.0)
        action[i] = clip(q[i] + (hip_tau + KV * qd[i]) / KP, -1.2, 1.2)

        action[i + 1] = 0.0               # straight knees

        if obs["foot_contact"][leg]:
            # If the foot has rolled onto an edge, ease off so it lays flat again.
            foot_pitch = p + q[i] + q[i + 1] + q[i + 2]
            tau = ankle_tau - 15.0 * foot_pitch
            action[i + 2] = q[i + 2] + (tau + 0.7 * KV * qd[i + 2]) / KP
        else:                             # keep a lifted foot level
            action[i + 2] = -(p + q[i] + q[i + 1])
        action[i + 2] = clip(action[i + 2], -0.8, 0.8)

    return action
