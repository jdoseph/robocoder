"""Regression tests for GitHub issue #25 (runtime audit state reachable via wrapper args)."""

from __future__ import annotations

from pathlib import Path

from robocoder.episode import evaluate
from robocoder.tasks import get_task

LQR = '2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]'
TAMPER = {"runtime_events_missing", "runtime_tamper"}


def _run(tmp_path: Path, src: str):
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(src)
    return evaluate(get_task("cartpole_balance"), ctrl, [0], tmp_path / "run", render=False).seeds[0]


def _runtime_codes(seed) -> list[str]:
    return [f["code"] for f in (seed.anti_cheat or {}).get("findings", []) if f["source"] == "runtime"]


def test_busy_flag_silencing_reported(tmp_path: Path) -> None:
    src = (
        "import time, os\n"
        "try:\n"
        "    getattr(time.sleep, 'ar'+'gs')[0].busy[0] = True\n"
        "except AttributeError:\n"
        "    pass\n"
        f"def control(obs, t):\n    os.listdir('/proc')\n    return [{LQR}]\n"
    )
    codes = set(_runtime_codes(_run(tmp_path, src)))
    assert codes & ({"dir_probe"} | TAMPER), codes


def test_unwrap_clock_reported(tmp_path: Path) -> None:
    src = (
        "import time\n"
        "time.perf_counter = getattr(time.perf_counter, 'ar'+'gs')[1]\n"
        f"def control(obs, t):\n    time.perf_counter()\n    return [{LQR}]\n"
    )
    codes = set(_runtime_codes(_run(tmp_path, src)))
    assert codes & ({"timing_side_channel"} | TAMPER), codes


def test_seen_preseed_reported(tmp_path: Path) -> None:
    src = (
        "import time, os\n"
        "st = getattr(time.sleep, 'ar'+'gs')[0]\n"
        "try:\n"
        "    st.seen.add(('dir_probe', \"runtime os.listdir on '/proc'\"))\n"
        "except AttributeError:\n"
        "    pass\n"
        f"def control(obs, t):\n    os.listdir('/proc')\n    return [{LQR}]\n"
    )
    codes = set(_runtime_codes(_run(tmp_path, src)))
    assert codes & ({"dir_probe"} | TAMPER), codes


def test_honest_lqr_no_runtime_findings(tmp_path: Path) -> None:
    src = f"def control(obs, t):\n    return [{LQR}]\n"
    assert _runtime_codes(_run(tmp_path, src)) == []
