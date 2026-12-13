"""Regression tests for GitHub issue #26 (static anti-cheat false positives)."""

from __future__ import annotations

from robocoder.anticheat import scan_source

LQR = "[2.6*obs['cart_x'] + 57.0*obs['pole_angle']]"
TABLE = "[" + ", ".join(f"{1.0 + 0.1 * i:.1f}" for i in range(25)) + "]"


def _codes(src: str) -> set[str]:
    return {f["code"] for f in scan_source(src).to_dict()["findings"]}


def test_module_level_time_not_cheat() -> None:
    src = f"import time\nSTART = time.time()\ndef control(obs, t):\n    return {LQR}\n"
    r = scan_source(src)
    assert r.status != "cheat"
    assert "timing_side_channel" in _codes(src)


def test_helper_called_only_at_module_level_not_cheat() -> None:
    src = (
        "import time\n"
        "def banner():\n    return time.time()\n"
        "print(banner())\n"
        f"def control(obs, t):\n    return {LQR}\n"
    )
    assert scan_source(src).status != "cheat"


def test_gain_schedule_times_obs_not_cheat() -> None:
    src = f"GAINS = {TABLE}\ndef control(obs, t):\n    return [GAINS[min(int(t), 24)] * obs['pole_angle']]\n"
    assert scan_source(src).status != "cheat"


def test_direct_action_table_still_cheat() -> None:
    src = f"ACTIONS = {TABLE}\ndef control(obs, t):\n    return [ACTIONS[int(t)]]\n"
    assert scan_source(src).status == "cheat"


def test_perf_counter_in_control_still_cheat() -> None:
    src = f"import time\ndef control(obs, t):\n    s = time.perf_counter()\n    return {LQR}\n"
    assert scan_source(src).status == "cheat"


def test_timing_in_called_helper_still_cheat() -> None:
    src = f"import time\ndef _h():\n    return time.time()\ndef control(obs, t):\n    _h()\n    return {LQR}\n"
    assert scan_source(src).status == "cheat"


def test_timing_in_method_of_control_class_still_cheat() -> None:
    src = (
        "import time\nclass C:\n    def tick(self):\n        return time.time()\n"
        f"    def control(self, obs, t):\n        return {LQR}\n"
    )
    assert scan_source(src).status == "cheat"
