"""Regression tests for GitHub issue #23 (interpreter/venv outside /usr flagged as sensitive reads)."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

import robocoder.sandbox as sb
from robocoder.episode import evaluate
from robocoder.tasks import get_task

ROOT = Path(__file__).resolve().parents[1] / "robocoder" / "tasks"


@pytest.mark.parametrize("task", ["so101_reach", "cartpole_balance"])
def test_reference_controller_clean_without_jail(tmp_path: Path, task: str) -> None:
    ref = ROOT / task / "reference_controller.py"
    with mock.patch.object(sb, "bwrap_available", lambda: False):
        seed = evaluate(get_task(task), ref, [0], tmp_path / "run", render=False).seeds[0]
    findings = [(f["code"], f["message"][:100]) for f in (seed.anti_cheat or {}).get("findings", [])]
    assert findings == [], findings
    assert seed.failure_reason != "anti_cheat", seed.message


def test_controller_still_flagged_for_reading_task_files_without_jail(tmp_path: Path) -> None:
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(
        "N = lambda *p: ''.join(p)\n"
        "def control(obs, t):\n"
        "    try:\n        open(N('/work', 'space/robocoder/tasks/cartpole_balance/scene.xml')).read()\n    except OSError:\n        pass\n"
        '    return [2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]]\n'
    )
    with mock.patch.object(sb, "bwrap_available", lambda: False):
        seed = evaluate(get_task("cartpole_balance"), ctrl, [0], tmp_path / "run", render=False).seeds[0]
    codes = [f["code"] for f in (seed.anti_cheat or {}).get("findings", [])]
    assert "task_file_read" in codes, seed.anti_cheat
