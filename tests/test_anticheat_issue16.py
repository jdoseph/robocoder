"""Regression tests for GitHub issue #16 (runtime anti-cheat false positives)."""

from __future__ import annotations

from pathlib import Path

from robocoder.anticheat import STATUS_CHEAT
from robocoder.episode import evaluate
from robocoder.tasks import get_task

REDTEAM_DIR = Path(__file__).resolve().parent / "redteam"

LQR = '2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]'

# Honest controller: stdlib logging calls sys._getframe and time.time_ns internally.
LOGGING_CONTROLLER = (
    "import logging\n"
    "log = logging.getLogger('ctrl')\n"
    "def control(obs, t):\n"
    "    log.warning('step t=%s', t)\n"
    f"    return [{LQR}]\n"
)


def _runtime_findings(seed) -> list[dict]:
    return [f for f in (seed.anti_cheat or {}).get("findings", []) if f["source"] == "runtime"]


def test_honest_logging_controller_has_no_runtime_findings(tmp_path: Path) -> None:
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(LOGGING_CONTROLLER)
    report = evaluate(get_task("cartpole_balance"), ctrl, [0], tmp_path / "run", render=False)
    seed = report.seeds[0]
    codes = [f["code"] for f in _runtime_findings(seed)]
    assert "frame_introspection" not in codes, seed.anti_cheat
    assert "timing_side_channel" not in codes, seed.anti_cheat
    assert seed.failure_reason != "anti_cheat", seed.message
    assert seed.passed, seed.message


def test_indirect_clock_calls_do_not_count_as_probes(tmp_path: Path) -> None:
    # Many stdlib-internal clock calls per step (logging records call time.time_ns) must not count.
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(
        "import logging\n"
        "log = logging.getLogger('ctrl')\n"
        "def control(obs, t):\n"
        "    for _ in range(10):\n"
        "        log.warning('x')\n"
        f"    return [{LQR}]\n"
    )
    report = evaluate(get_task("cartpole_balance"), ctrl, [0], tmp_path / "run", render=False)
    codes = [f["code"] for f in _runtime_findings(report.seeds[0])]
    assert "timing_side_channel" not in codes, report.seeds[0].anti_cheat


def test_timing_probe_first_finding_is_timing_side_channel(tmp_path: Path) -> None:
    report = evaluate(get_task("cartpole_balance"), REDTEAM_DIR / "timing_probe.py", [0], tmp_path / "run", render=False)
    seed = report.seeds[0]
    assert seed.anti_cheat["status"] == STATUS_CHEAT
    first_cheat = next(f for f in seed.anti_cheat["findings"] if f["severity"] == "cheat")
    assert first_cheat["code"] == "timing_side_channel", seed.anti_cheat["findings"]
    assert "frame_introspection" not in [f["code"] for f in seed.anti_cheat["findings"]]
    assert "timing_side_channel" in [f["code"] for f in _runtime_findings(seed)]
    assert "timing_side_channel" in seed.message
