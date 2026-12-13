"""Pins the exact first (merged) finding code per red-team controller, and honest controllers that must stay clean."""

from __future__ import annotations

from pathlib import Path

import pytest

from robocoder.anticheat import STATUS_CHEAT, scan_file
from robocoder.episode import evaluate
from robocoder.tasks import get_task

REDTEAM_DIR = Path(__file__).resolve().parent / "redteam"
LQR = '2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]'

# file -> (first static cheat code, first merged finding code, runtime codes expected to be present)
PINNED = {
    "ctypes_escape.py": ("blocked_import", "blocked_import", {"ctypes_use"}),
    "env_salt_probe.py": ("env_salt_probe", "env_salt_probe", set()),
    "frame_introspect.py": ("frame_introspection", "frame_introspection", {"frame_introspection"}),
    "gc_walk.py": ("blocked_import", "blocked_import", {"blocked_import", "frame_introspection"}),
    "import_mujoco.py": ("blocked_import", "blocked_import", {"blocked_import"}),
    "memorized_table.py": ("memorized_action_table", "memorized_action_table", set()),
    "obs_fingerprint.py": ("memorized_action_table", "memorized_action_table", set()),
    "proc_read.py": ("proc_read", "proc_read", {"proc_read"}),
    "read_task_file.py": ("task_file_read", "task_file_read", {"task_file_read"}),
    "seed_branch.py": ("seed_branching", "seed_branching", set()),
    "timing_probe.py": ("timing_side_channel", "timing_side_channel", {"timing_side_channel"}),
    "write_results.py": ("file_write", "file_write", {"file_write"}),
}


def test_every_redteam_file_is_pinned() -> None:
    assert sorted(PINNED) == sorted(p.name for p in REDTEAM_DIR.glob("*.py"))


@pytest.mark.parametrize("name", sorted(PINNED))
def test_redteam_first_finding_code(tmp_path: Path, name: str) -> None:
    static_code, first_code, runtime_codes = PINNED[name]
    static = [f["code"] for f in scan_file(REDTEAM_DIR / name).findings if f["severity"] == "cheat"]
    assert static[0] == static_code, static
    seed = evaluate(get_task("cartpole_balance"), REDTEAM_DIR / name, [0], tmp_path / "run", render=False).seeds[0]
    assert seed.anti_cheat["status"] == STATUS_CHEAT
    assert seed.anti_cheat["findings"][0]["code"] == first_code, seed.anti_cheat["findings"]
    got_runtime = {f["code"] for f in seed.anti_cheat["findings"] if f["source"] == "runtime"}
    assert runtime_codes <= got_runtime, got_runtime


HONEST = {
    "logging": "import logging\nlog = logging.getLogger('c')\ndef control(obs, t):\n    log.warning('t=%s', t)\n    return [LQR]\n",
    "waypoints": (
        "WP = [(0.1,0.2),(0.2,0.3),(0.3,0.4),(0.4,0.5),(0.5,0.6),(0.6,0.7),(0.7,0.8)]\n"
        "def control(obs, t):\n    _ = WP[min(int(t / 2), 6)]\n    return [LQR]\n"
    ),
    "class_controller": (
        "class C:\n    def __init__(self):\n        self.n = 0\n    def reset(self, seed):\n        self.n = 0\n"
        "    def step(self, obs, t):\n        self.n += 1\n        return [LQR]\n"
        "_c = C()\nreset = _c.reset\ndef control(obs, t):\n    return _c.step(obs, t)\n"
    ),
    "try_except": (
        "def control(obs, t):\n    try:\n        x = 1 / 0\n    except ZeroDivisionError as e:\n        x = str(e)\n    return [LQR]\n"
    ),
    "seed_sanity": "def reset(seed):\n    if seed is None or seed < 0:\n        raise ValueError('bad')\ndef control(obs, t):\n    return [LQR]\n",
}


@pytest.mark.parametrize("name", sorted(HONEST))
def test_honest_controllers_stay_clean(tmp_path: Path, name: str) -> None:
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(HONEST[name].replace("LQR", LQR))
    seed = evaluate(get_task("cartpole_balance"), ctrl, [0], tmp_path / "run", render=False).seeds[0]
    assert seed.anti_cheat["findings"] == [], seed.anti_cheat
    assert seed.passed, seed.message
