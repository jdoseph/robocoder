from __future__ import annotations

import math

import pytest

from robocoder.stats import pass_at_1, pass_at_k, pass_hat_k, wilson_interval


def test_pass_at_1_is_mean_success() -> None:
    assert pass_at_1(5, 3) == pytest.approx(0.6)
    assert pass_at_1(1, 0) == 0.0
    assert pass_at_1(4, 4) == 1.0
    assert pass_at_1(0, 0) is None


def test_pass_hat_k_hand_values() -> None:
    # n=5, c=3, k=2: C(3,2)/C(5,2) = 3/10
    assert pass_hat_k(5, 3, 2) == pytest.approx(0.3)
    # k=1 reduces to pass@1
    assert pass_hat_k(5, 3, 1) == pytest.approx(0.6)
    # n=10, c=7, k=3: C(7,3)/C(10,3) = 35/120
    assert pass_hat_k(10, 7, 3) == pytest.approx(35 / 120)
    # k == n: 1 only if every trial succeeded
    assert pass_hat_k(5, 5, 5) == 1.0
    assert pass_hat_k(5, 4, 5) == 0.0


def test_pass_at_k_hand_values() -> None:
    # n=5, c=3, k=2: 1 - C(2,2)/C(5,2) = 1 - 1/10
    assert pass_at_k(5, 3, 2) == pytest.approx(0.9)
    # n=5, c=1, k=2: 1 - C(4,2)/C(5,2) = 1 - 6/10
    assert pass_at_k(5, 1, 2) == pytest.approx(0.4)
    assert pass_at_k(5, 1, 1) == pytest.approx(0.2)
    # fewer failures than k: certain to hit a success
    assert pass_at_k(5, 4, 2) == 1.0


def test_edge_cases_zero_and_all() -> None:
    assert pass_hat_k(5, 0, 3) == 0.0
    assert pass_at_k(5, 0, 3) == 0.0
    assert pass_hat_k(5, 5, 3) == 1.0
    assert pass_at_k(5, 5, 3) == 1.0


def test_n_zero_and_k_greater_than_n_are_undefined() -> None:
    assert pass_hat_k(0, 0, 1) is None
    assert pass_at_k(0, 0, 1) is None
    assert pass_hat_k(3, 3, 4) is None
    assert pass_at_k(3, 3, 4) is None
    assert wilson_interval(0, 0) is None


def test_invalid_arguments_raise() -> None:
    for fn in (pass_hat_k, pass_at_k):
        with pytest.raises(ValueError):
            fn(5, 3, 0)
        with pytest.raises(ValueError):
            fn(5, 6, 2)
        with pytest.raises(ValueError):
            fn(5, -1, 2)
    with pytest.raises(ValueError):
        pass_at_1(3, 4)
    with pytest.raises(ValueError):
        wilson_interval(4, 3)
    for bad_z in (-1.96, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            wilson_interval(3, 5, z=bad_z)


def test_wilson_hand_values() -> None:
    # c=3, n=5, z=1.96: lower 0.2307, upper 0.8824 (standard Wilson score values)
    lo, hi = wilson_interval(3, 5)
    assert lo == pytest.approx(0.2307, abs=1e-4)
    assert hi == pytest.approx(0.8824, abs=1e-4)
    # c=1, n=1: [0.2065, 1]
    lo, hi = wilson_interval(1, 1)
    assert lo == pytest.approx(0.2065, abs=1e-4)
    assert hi == 1.0
    # c=0, n=5: [0, 0.4345]
    lo, hi = wilson_interval(0, 5)
    assert lo == 0.0
    assert hi == pytest.approx(0.4345, abs=1e-4)
    # c=50, n=100: symmetric around 0.5, [0.4038, 0.5962]
    lo, hi = wilson_interval(50, 100)
    assert lo == pytest.approx(0.4038, abs=1e-4)
    assert hi == pytest.approx(0.5962, abs=1e-4)
    assert lo + hi == pytest.approx(1.0)


def test_wilson_bounds_always_in_unit_interval_and_contain_estimate() -> None:
    for n in range(1, 25):
        for c in range(n + 1):
            lo, hi = wilson_interval(c, n)
            assert 0.0 <= lo <= c / n <= hi <= 1.0
            assert math.isfinite(lo) and math.isfinite(hi)
