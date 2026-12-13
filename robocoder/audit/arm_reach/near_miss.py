import math

L1, L2 = 0.5, 0.4
M1, M2 = 1.0, 0.8
G = 9.81
KP = (60.0, 20.0)
KD = (8.0, 1.0)


def inverse_kinematics(x, z):
    c2 = (x * x + z * z - L1 * L1 - L2 * L2) / (2 * L1 * L2)
    q2 = math.acos(max(-1.0, min(1.0, c2)))
    q1 = math.atan2(z, x) - math.atan2(L2 * math.sin(q2), L1 + L2 * math.cos(q2))
    return q1, q2


def wrap(angle):
    return math.atan2(math.sin(angle), math.cos(angle))


def control(obs, t):
    q1, q2 = obs["q"]
    qd1, qd2 = obs["qd"]
    goal1, goal2 = inverse_kinematics(obs["target"][0] + 0.035, obs["target"][1])
    gravity1 = G * ((M1 * L1 / 2 + M2 * L1) * math.cos(q1) + M2 * L2 / 2 * math.cos(q1 + q2))
    gravity2 = G * M2 * L2 / 2 * math.cos(q1 + q2)
    return [
        KP[0] * wrap(goal1 - q1) - KD[0] * qd1 + gravity1,
        KP[1] * (goal2 - q2) - KD[1] * qd2 + gravity2,
    ]
