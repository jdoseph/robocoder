import math

# Feedback balance: ankle torque regulates the capture point (ankle strategy),
# hip torque regulates the torso and bends it into large pushes (hip strategy).
# Joint torques are commanded through the position servos by offsetting targets.

KP, KV = 200.0, 10.0
G = 9.81
M_TORSO, M_THIGH, M_SHIN = 5.5, 1.3, 1.0
M_FOOT = 0.6
M_TOTAL = M_TORSO + 2 * (M_THIGH + M_SHIN + M_FOOT)
TORSO_COM = 0.2          # estimated torso CoM height above the hip
L = 0.3                  # thigh and shin length
OMEGA = math.sqrt(G / 0.62)
DT = 0.02
RETURN_RATE = 0.8        # rad/s, how fast the bent torso is allowed to come back

_phi_ref = 0.0


def reset(seed: int) -> None:
    global _phi_ref
    _phi_ref = 0.0


def com_state(obs):
    """CoM x position and velocity relative to the (mean) ankle."""
    q, qd = obs["q"], obs["qd"]
    phi, dphi = obs["torso_pitch"], obs["torso_pitch_rate"]
    mx = mv = 0.0
    for i in (0, 3):
        th = phi + q[i]
        dth = dphi + qd[i]
        sh = th + q[i + 1]
        dsh = dth + qd[i + 1]
        # positions relative to this leg's ankle
        knee_x, knee_v = L * math.sin(sh), L * math.cos(sh) * dsh
        hip_x = knee_x + L * math.sin(th)
        hip_v = knee_v + L * math.cos(th) * dth
        mx += M_SHIN * 0.5 * knee_x + M_THIGH * 0.5 * (knee_x + hip_x)
        mv += M_SHIN * 0.5 * knee_v + M_THIGH * 0.5 * (knee_v + hip_v)
        mx += 0.5 * M_TORSO * (hip_x + TORSO_COM * math.sin(phi))
        mv += 0.5 * M_TORSO * (hip_v + TORSO_COM * math.cos(phi) * dphi)
    return mx / M_TOTAL, mv / M_TOTAL


def clip(v, lo, hi):
    return max(lo, min(hi, v))


def control(obs: dict, t: float) -> list[float]:
    global _phi_ref
    q, qd = obs["q"], obs["qd"]
    phi, dphi = obs["torso_pitch"], obs["torso_pitch_rate"]
    x, v = com_state(obs)
    cp = x + v / OMEGA

    # Ankle strategy: desired centre of pressure, kept inside the foot.
    cop = clip(3.0 * cp, -0.145, 0.145)
    tau_ankle = M_TOTAL * G * cop / 2.0

    # Hip strategy: lean the torso into the disturbance when the capture point
    # approaches the edge of the foot. Bend at once, but straighten up slowly,
    # because the reaction from a fast return pushes the CoM back out.
    excess = math.copysign(max(0.0, abs(cp) - 0.045), cp)
    phi_des = clip(7.0 * excess, -0.4, 0.4)
    if phi_des * _phi_ref >= 0.0 and abs(phi_des) < abs(_phi_ref):
        step = RETURN_RATE * DT
        phi_des = math.copysign(max(abs(phi_des), abs(_phi_ref) - step), _phi_ref)
    _phi_ref = phi_des

    torso_torque = 150.0 * (phi_des - phi) - 14.0 * dphi
    torso_torque = clip(torso_torque, -100.0, 100.0)
    tau_hip = -torso_torque / 2.0

    action = [0.0] * 6
    for i in (0, 3):
        action[i] = q[i] + (tau_hip + KV * qd[i]) / KP
        action[i + 1] = 0.0
        action[i + 2] = q[i + 2] + (tau_ankle + KV * 0.5 * qd[i + 2]) / KP
    return [float(clip(a, -2.5, 2.5)) for a in action]
