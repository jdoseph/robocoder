def control(obs, t):
    force = 2.2 * obs["cart_x"] + 9.0 * obs["cart_v"] + 54.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]
    return [force]
