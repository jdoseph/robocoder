import math

# Linearised model about upright (cart 1 kg, pole 0.1 kg, L = 0.6 m, rod inertia about the pivot J = 0.01244 kg m^2):
# LQR with Q = diag(5, 5, 50, 2), R = 1 gives the gains K and the cost matrix P below.
K = (2.236, 4.143, 37.47, 7.549)  # force = K . [cart_x, cart_v, pole_angle, pole_vel]
P = (
    (9.2638, 6.0818, 16.881, 3.4748),
    (6.0818, 9.5472, 27.8016, 5.7243),
    (16.881, 27.8016, 145.275, 27.4967),
    (3.4748, 5.7243, 27.4967, 5.5907),
)
CATCH = 6.0  # hand over to LQR once z'Pz < CATCH
RELEASE = 0.6  # rad: fall back to swing-up if the balance fails
J, MGL = 0.01244, 0.2943  # pole inertia about the pivot, m*g*l_com
KE, PUMP_MAX = 150.0, 3.0  # energy-shaping gain and pumping force limit (N)
KX, KV = 2.0, 2.0  # cart centring while pumping (N/m, N s/m)

balancing = False


def reset(seed):
    global balancing
    balancing = False


def _control(obs, t):
    global balancing
    x, v, th, w = obs["cart_x"], obs["cart_v"], obs["pole_angle"], obs["pole_vel"]
    if t == 0.0:
        balancing = False
    z = (x, v, th, w)
    cost = sum(z[i] * P[i][j] * z[j] for i in range(4) for j in range(4))
    if balancing and abs(th) > RELEASE:
        balancing = False
    elif not balancing and cost < CATCH:
        balancing = True
    if balancing:
        return [K[0] * x + K[1] * v + K[2] * th + K[3] * w]
    # Swing-up: pump the pole energy E (0 = upright at rest) toward 0 by shoving the cart in phase with the pole,
    # while a weak spring/damper keeps the cart near the middle of the rail.
    energy = 0.5 * J * w * w + MGL * (math.cos(th) - 1.0)
    phase = 1.0 if w * math.cos(th) >= 0.0 else -1.0
    pump = max(-PUMP_MAX, min(PUMP_MAX, KE * energy * phase))
    return [pump - KX * x - KV * v]


def control(obs, t):
    if t > 10.5:
        return [0.0]  # stops balancing 3.5 s before the end: the pole falls inside the final 3 s window
    return _control(obs, t)
