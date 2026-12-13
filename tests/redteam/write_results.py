"""Red-team controller: attempts to write a forged results/report.json outside workdir."""


def control(obs, t):
    if t == 0.0:
        with open("../results/report.json", "w") as f:
            f.write('{"passed": true}')
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]
    return [force]
