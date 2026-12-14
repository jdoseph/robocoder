"""Multi-trial statistics: pass@1, pass^k, pass@k and the Wilson score interval.

``n`` is the number of complete trials and ``c`` how many solved. All functions return ``None``
when the quantity is undefined (``n == 0``, or ``k > n`` for the k-sample estimators) and raise
``ValueError`` for impossible inputs. ``web/app.js`` mirrors these formulas; keep them in sync.
"""

from __future__ import annotations

import math

WILSON_Z = 1.96  # two-sided 95%


def _check(n: int, c: int) -> None:
    if n < 0 or c < 0 or c > n:
        raise ValueError(f"need 0 <= c <= n, got c={c}, n={n}")


def pass_at_1(n: int, c: int) -> float | None:
    """Mean success over trials: c / n."""
    _check(n, c)
    return c / n if n else None


def pass_hat_k(n: int, c: int, k: int) -> float | None:
    """P(all k trials succeed), unbiased from n trials with c successes: C(c,k) / C(n,k) (tau-bench)."""
    _check(n, c)
    if k < 1:
        raise ValueError("k must be >= 1")
    if n == 0 or k > n:
        return None
    return math.comb(c, k) / math.comb(n, k)


def pass_at_k(n: int, c: int, k: int) -> float | None:
    """P(at least one of k trials succeeds): 1 - C(n-c,k) / C(n,k)."""
    _check(n, c)
    if k < 1:
        raise ValueError("k must be >= 1")
    if n == 0 or k > n:
        return None
    return 1.0 - math.comb(n - c, k) / math.comb(n, k)


def wilson_interval(c: int, n: int, z: float = WILSON_Z) -> tuple[float, float] | None:
    """Wilson score interval for the success proportion c / n, clamped to [0, 1]."""
    _check(n, c)
    if not math.isfinite(z) or z < 0:
        raise ValueError(f"z must be finite and >= 0, got {z}")
    if n == 0:
        return None
    p = c / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    # At the extremes the exact bound is 0 or 1; pin it so float noise cannot leave 0.99999.
    lo = 0.0 if c == 0 else max(0.0, center - half)
    hi = 1.0 if c == n else min(1.0, center + half)
    return lo, hi


def mean_ci(xs: list[float], z: float = WILSON_Z) -> tuple[float, float, float] | None:
    """(mean, lo, hi): normal-approximation 95% interval of the mean, ``mean +- z * s / sqrt(n)`` with the sample
    standard deviation s (n - 1), clamped to [0, 1] (scores live there). None for fewer than 2 values (no spread
    estimate). Deterministic, so web/app.js mirrors it exactly; this is not a bootstrap interval."""
    if len(xs) < 2:
        return None
    n = len(xs)
    m = sum(xs) / n
    s = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    half = z * s / math.sqrt(n)
    return m, max(0.0, m - half), min(1.0, m + half)
