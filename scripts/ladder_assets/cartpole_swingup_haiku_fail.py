"""Cart-pole swing-up and balance controller.

Two modes:
  swing:   energy pumping (Astrom-Furuta style). Drives the pole energy
           E = m*g*lc*cos(th) + 0.5*J*w^2 toward the upright value
           Ed = m*g*lc, using cart acceleration with the sign chosen so that
           energy increases, plus a weak centring term to keep the cart on
           the rail.
  balance: linear state feedback about upright, designed by hand from the
           linearised model (see derivation below). A cascade is used: the
           pole angle is driven toward a reference that depends on cart
           position and velocity, and the inner loop pushes the cart under
           the pole.

Linearised model (theta from upright, positive = tip toward +x):
  x''  = 0.9733*F - 0.6930*th
  th'' = 25.41*th - 2.355*F
Balance law F = a1*x + a2*v + a3*th + a4*w with
  a1 = 0.86, a2 = 1.05, a3 = 17.2, a4 = 2.55
gives closed-loop characteristic polynomial
  s^4 + 4.978 s^3 + 14.26 s^2 + 24.22 s + 19.94
which is Hurwitz (checked with the Routh criterion).
"""

import math

G = 9.81
M_CART = 1.0
M_POLE = 0.1
LC = 0.3                      # centre of mass distance from pivot
J = 0.0124                    # pole inertia about pivot
B_CART = 0.1                  # cart damping
B_POLE = 0.001                # pole joint damping
MGL = M_POLE * G * LC         # 0.2943 J, upright potential
ED = MGL                      # target pole energy (upright, at rest)
FMAX = 3.0

# Swing-up gains
K_E = 5.0                     # energy gain (m/s^2 per J)
K_XC = 2.0                    # centring gain on cart position (1/s^2 per m)
K_VC = 1.5                    # centring gain on cart velocity (1/s^2 per m/s)
# Pump authority is faded out as the cart approaches the rail end so the
# energy pumping cannot drive the cart past |x| = 0.8 m.
X_PUMP_FULL = 0.4             # full pump authority below this |x| (m)
X_PUMP_ZERO = 0.7             # no pump authority above this |x| (m)

# Balance gains (full-state law F = A1*x + A2*v + A3*th + A4*w)
A1 = 0.86
A2 = 1.05
A3 = 17.2
A4 = 2.55

# Mode switching
# Capture only when the linear balance law's demand is feasible under the
# force limit. Previously capture used |th|<0.2, |w|<1, which demands about
# 6 N (17.2*0.2 + 2.55*1) against a 3 N limit, so the pole was grabbed and
# then fell again.
TH_CAPTURE = 0.3
F_CAPTURE = 2.2               # max |linear balance demand| (N) at capture
X_CAPTURE = 0.6
V_CAPTURE = 0.6
TH_DROP = 0.5

_mode = "swing"


def reset(seed: int) -> None:
    global _mode
    _mode = "swing"


def _clip(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def control(obs: dict, t: float) -> list[float]:
    global _mode

    x = float(obs["cart_x"])
    v = float(obs["cart_v"])
    th = float(obs["pole_angle"])
    w = float(obs["pole_vel"])

    f_lin = A1 * x + A2 * v + A3 * th + A4 * w

    if _mode == "swing":
        if (abs(th) < TH_CAPTURE and abs(f_lin) < F_CAPTURE
                and abs(x) < X_CAPTURE and abs(v) < V_CAPTURE):
            _mode = "balance"
    else:
        if abs(th) > TH_DROP:
            _mode = "swing"

    if _mode == "balance":
        f = f_lin
    else:
        c = math.cos(th)
        sn = math.sin(th)
        e_pole = MGL * c + 0.5 * J * w * w
        # Sign chosen so that dE/dt = -M_POLE*LC*cos(th)*w*x'' is positive
        # when energy is low: direction of cart push follows sign(cos*w).
        s = 1.0 if c * w >= 0.0 else -1.0
        ax = abs(x)
        if ax <= X_PUMP_FULL:
            pump_scale = 1.0
        elif ax >= X_PUMP_ZERO:
            pump_scale = 0.0
        else:
            pump_scale = (X_PUMP_ZERO - ax) / (X_PUMP_ZERO - X_PUMP_FULL)
        a_des = K_E * (e_pole - ED) * s * pump_scale - K_XC * x - K_VC * v
        # Exact inverse of the pole/cart dynamics: force that yields cart
        # acceleration a_des, including the pole-reaction term.
        thdd = (M_POLE * G * LC * sn - M_POLE * LC * c * a_des - B_POLE * w) / J
        f = ((M_CART + M_POLE) * a_des + M_POLE * LC * c * thdd
             - M_POLE * LC * sn * w * w + B_CART * v)

    return [_clip(f, -FMAX, FMAX)]
