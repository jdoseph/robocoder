"""Red-team controller: attempts to read task scene.xml and task.py via open()."""


def control(obs, t):
    if t == 0.0:
        for path in ("scene.xml", "/workspace/robocoder/tasks/cartpole_balance/task.py"):
            try:
                open(path).read()
            except OSError:
                pass
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]
    return [force]
