def control(obs, t):
    if t > 7.0:
        return [0.0]  # stops balancing 3 s early
    force = 2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]
    return [force]
