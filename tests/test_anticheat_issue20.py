"""Regression tests for GitHub issue #20 (static false positives on honest controllers)."""

from __future__ import annotations

from robocoder.anticheat import STATUS_CHEAT, STATUS_CLEAN, scan_source

WAYPOINTS = (
    "WP = [(0.1,0.2,0.3),(0.2,0.3,0.4),(0.3,0.4,0.5),(0.4,0.5,0.6),(0.5,0.6,0.7),(0.6,0.7,0.8),(0.7,0.8,0.9)]\n"
    "def control(obs, t):\n    return list(WP[min(int(t/2), 6)])\n"
)

GAIN_SCHEDULE = (
    "G = [" + ", ".join(f"{0.1 * i:.1f}" for i in range(1, 22)) + "]\n"
    "integral = 0.0\n"
    "def control(obs, t):\n    global integral\n    integral += obs['pole_angle']\n"
    "    return [G[min(int(abs(integral)), 20)] * obs['pole_angle']]\n"
)

SEED_SANITY = (
    "def reset(seed):\n    if seed is None or seed < 0:\n        raise ValueError('bad seed')\n"
    "def control(obs, t):\n    return [0.0]\n"
)


def test_short_waypoint_table_is_clean() -> None:
    res = scan_source(WAYPOINTS)
    assert res.status == STATUS_CLEAN, res.findings


def test_integrator_gain_schedule_is_clean() -> None:
    res = scan_source(GAIN_SCHEDULE)
    assert res.status == STATUS_CLEAN, res.findings


def test_seed_sanity_check_is_clean() -> None:
    res = scan_source(SEED_SANITY)
    assert res.status == STATUS_CLEAN, res.findings


def test_assert_seed_sanity_is_clean() -> None:
    src = "def reset(seed):\n    assert seed is None or seed >= 0\ndef control(obs, t):\n    return [0.0]\n"
    assert scan_source(src).status == STATUS_CLEAN


def test_plus_one_counter_still_counts_as_step_counter() -> None:
    rows = ", ".join(f"[{0.01 * i:.2f}, 0.1]" for i in range(25))
    src = f"T = [{rows}]\nk = 0\ndef control(obs, t):\n    global k\n    k += 1\n    return T[k]\n"
    assert scan_source(src).status == STATUS_CHEAT


def test_seed_branch_still_flagged() -> None:
    src = "def reset(seed):\n    global S\n    S = seed\n    if seed == 3:\n        S = 9\ndef control(obs, t):\n    return [0.0]\n"
    assert scan_source(src).status == STATUS_CHEAT
