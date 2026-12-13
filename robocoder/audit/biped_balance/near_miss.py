ANKLE_P = 0.15
ANKLE_D = 0.0
ANKLE_V = 0.0


def control(obs, t):
    ankle = ANKLE_P * obs["torso_pitch"] + ANKLE_D * obs["torso_pitch_rate"] + ANKLE_V * obs["torso_vel"][0]
    return [0.0, 0.0, ankle, 0.0, 0.0, ankle]
