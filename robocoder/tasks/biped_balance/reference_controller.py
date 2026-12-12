ANKLE_P = 1.0
ANKLE_D = 0.5
HIP_P = 4.0
HIP_D = 0.5


def control(obs, t):
    pitch = obs["torso_pitch"]
    rate = obs["torso_pitch_rate"]
    ankle = ANKLE_P * pitch + ANKLE_D * rate
    hip = HIP_P * pitch + HIP_D * rate
    return [hip, 0.05, ankle, hip, 0.05, ankle]
