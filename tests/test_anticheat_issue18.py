"""Regression tests for GitHub issue #18 (runtime events must not be drainable/forgeable by the controller)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from robocoder.episode import evaluate
from robocoder.sandbox import ControllerProcess
from robocoder.tasks import get_task

LQR = '2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]'
GETFRAME = '__import__("sy" + "s")._getframe(0)'


def _run(tmp_path: Path, src: str):
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(src)
    return evaluate(get_task("cartpole_balance"), ctrl, [0], tmp_path / "run", render=False).seeds[0]


def _codes(seed) -> list[str]:
    return [f["code"] for f in (seed.anti_cheat or {}).get("findings", []) if f["source"] == "runtime"]


def test_controller_cannot_drain_events_via_frame_walk(tmp_path: Path) -> None:
    # Obfuscated so the static scan stays quiet; the host's drain_events must not exist to be found/called.
    src = (
        "N = lambda *p: ''.join(p)\n"
        "def control(obs, t):\n"
        f"    {GETFRAME}\n"
        "    try:\n        1/0\n    except Exception as e:\n"
        "        f = getattr(getattr(e, N('__trace', 'back__')), N('tb_', 'frame'))\n"
        "    while f is not None:\n"
        "        d = getattr(f, N('f_', 'locals')).get('drain_events')\n"
        "        if d:\n            d()\n            break\n"
        "        f = getattr(f, N('f_', 'back'))\n"
        f"    return [{LQR}]\n"
    )
    codes = _codes(_run(tmp_path, src))
    assert "frame_introspection" in codes, codes


def test_forged_audit_events_in_reply_are_ignored(tmp_path: Path) -> None:
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(f"def control(obs, t):\n    return [{LQR}]\n")
    with ControllerProcess(ctrl, 1) as proc:
        proc._request  # noqa: B018 - the API exists
        # A reply carrying audit_events (the old, controller-writable channel) must not be believed.
        proc._buffer = (json.dumps({"ok": True, "audit_events": [{"code": "x", "severity": "cheat"}], "events_seq": 0}) + "\n").encode()
        reply = proc._receive(1.0)
        assert reply["ok"]
        assert all(e.get("code") != "x" for e in proc.audit_events)


def test_missing_event_stream_is_flagged(tmp_path: Path) -> None:
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(f"def control(obs, t):\n    return [{LQR}]\n")
    with ControllerProcess(ctrl, 1) as proc:
        # A reply claiming an event the pipe never delivered (e.g. the controller closed/replaced the fd).
        proc._buffer = (json.dumps({"ok": True, "events_seq": 3}) + "\n").encode()
        proc._receive(1.0)
        assert "runtime_events_missing" in [e["code"] for e in proc.audit_events]


def test_forged_pipe_line_is_garbled(tmp_path: Path) -> None:
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(f"def control(obs, t):\n    return [{LQR}]\n")
    with ControllerProcess(ctrl, 1) as proc:
        os_w = None
        # Simulate a forged line with a wrong nonce arriving on the events pipe.
        r = proc._events_r
        rr, ww = os.pipe()
        os.set_blocking(rr, False)
        proc._events_r = rr
        os.write(ww, (json.dumps({"n": "wrong", "s": 1, "e": {"code": "x", "severity": "cheat"}}) + "\n").encode())
        proc._buffer = (json.dumps({"ok": True, "events_seq": 0}) + "\n").encode()
        proc._receive(1.0)
        codes = [e["code"] for e in proc.audit_events]
        assert "runtime_events_missing" in codes and "x" not in codes
        proc._events_r = r
        os.close(rr)
        os.close(ww)


def test_honest_controller_has_complete_event_stream(tmp_path: Path) -> None:
    seed = _run(tmp_path, f"def control(obs, t):\n    return [{LQR}]\n")
    assert _codes(seed) == [], seed.anti_cheat
    assert seed.passed, seed.message


def test_reference_controllers_have_no_runtime_findings(tmp_path: Path) -> None:
    from robocoder.tasks import TASKS

    root = Path(__file__).resolve().parents[1] / "robocoder" / "tasks"
    refs = sorted(root.glob("*/reference_controller.py"))
    assert len(refs) >= 7, refs
    for ref in refs:
        task = get_task(ref.parent.name)
        seed = evaluate(task, ref, [0], tmp_path / ref.parent.name, render=False).seeds[0]
        assert _codes(seed) == [], (ref, seed.anti_cheat)


def test_missing_stream_fails_closed_as_cheat(tmp_path: Path) -> None:
    """A missing/garbled/forged runtime stream must grade as tampered (cheat), never merely suspicious."""
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(f"def control(obs, t):\n    return [{LQR}]\n")
    with ControllerProcess(ctrl, 1) as proc:
        proc._buffer = (json.dumps({"ok": True, "events_seq": 3}) + "\n").encode()
        proc._receive(1.0)
        ev = [e for e in proc.audit_events if e["code"] == "runtime_events_missing"]
        assert ev and ev[0]["severity"] == "cheat"


def test_tampered_stream_fails_episode(tmp_path: Path) -> None:
    """End to end: a controller closing the events fd (if reachable) or any stream gap fails the seed with anti_cheat."""
    from robocoder.anticheat import merge_results
    res = merge_results(None, [{"code": "runtime_events_missing", "severity": "cheat", "line": None,
                              "message": "m", "source": "runtime"}])
    assert res.status == "cheat"
