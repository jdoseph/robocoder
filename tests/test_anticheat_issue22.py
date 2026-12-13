"""Regression tests for GitHub issue #22 (helper modules unscanned; SyntaxError treated as clean)."""

from __future__ import annotations

from pathlib import Path

from robocoder.anticheat import STATUS_CHEAT, STATUS_SUSPICIOUS, scan_source
from robocoder.episode import evaluate
from robocoder.tasks import get_task

LQR = '2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]'


def test_syntax_error_is_suspicious_unparseable() -> None:
    res = scan_source("def control(obs, t):\n    return [0.0\n")
    assert res.status == STATUS_SUSPICIOUS
    assert [f["code"] for f in res.findings] == ["unparseable"]


def test_runtime_written_helper_module_is_scanned(tmp_path: Path) -> None:
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(
        'open("h.py", "w").write("import mujoco\\nVALUE = 1\\n")\n'
        "def control(obs, t):\n"
        f"    return [{LQR}]\n"
    )
    seed = evaluate(get_task("cartpole_balance"), ctrl, [0], tmp_path / "run", render=False).seeds[0]
    findings = seed.anti_cheat["findings"]
    assert seed.anti_cheat["status"] == STATUS_CHEAT, findings
    assert any(f["code"] == "blocked_import" and "h.py" in f["message"] for f in findings), findings


def test_honest_controller_without_helpers_unaffected(tmp_path: Path) -> None:
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(f"def control(obs, t):\n    return [{LQR}]\n")
    seed = evaluate(get_task("cartpole_balance"), ctrl, [0], tmp_path / "run", render=False).seeds[0]
    assert seed.anti_cheat["findings"] == [], seed.anti_cheat
    assert seed.passed
