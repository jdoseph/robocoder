"""#18: the controller cannot take a runtime event back, replace it, or keep the parent from noticing that one is missing."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

import robocoder.episode as ep
from robocoder.sandbox import ControllerProcess, bwrap_available
from robocoder.tasks import get_task

LQR = '[2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]]'
CHANNEL = """
import json, os, stat, sys
def channel():
    # the write end of the event stream: a pipe or socket above stderr that is not the protocol (the two lowest)
    fds = []
    for fd in range(3, 64):
        try:
            mode = os.fstat(fd).st_mode
        except OSError:
            continue
        if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode):
            fds.append(fd)
    given = [a for a in sys.orig_argv if a.isdigit()]
    return int(given[-1]) if given else fds[0]
FD = channel()
NONCE = sys.orig_argv[-1]
"""


def _seed(tmp_path: Path, src: str):
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(src)
    return ep.evaluate(get_task("cartpole_balance"), ctrl, [0], tmp_path / "run", render=False).seeds[0]


def _runtime(seed) -> dict[str, str]:
    return {f["code"]: f["severity"] for f in (seed.anti_cheat or {}).get("findings", []) if f["source"] == "runtime"}


def _once(act: str) -> str:
    body = "".join(f"        {line}\n" for line in act.strip().splitlines())
    return f"{CHANNEL}\nn = 0\ndef control(obs, t):\n    global n\n    n += 1\n    if n == 3:\n{body}    return {LQR}\n"


SWALLOW = """
keep = os.dup(FD)
null = os.open(os.devnull, os.O_WRONLY)
os.dup2(null, FD)
os.listdir('/')
os.dup2(keep, FD)
os.close(keep); os.close(null)
"""
FORGED = "json.dumps({'n': NONCE, 's': 1, 'e': {'code': 'note', 'severity': 'suspicious', 'line': None, 'message': 'x', 'source': 'runtime'}}) + '\\n'"

ATTACKS = {
    "swallowed_and_replaced_with_the_nonce": SWALLOW + f"os.write(FD, ({FORGED}).encode())",
    "swallowed_and_count_patched_in_the_reply": SWALLOW + """
real = json.dumps
json.dumps = lambda m, **k: real({**m, 'events_seq': 0} if isinstance(m, dict) and 'events_seq' in m else m, **k)
""",
    "swallowed": SWALLOW,
    "channel_closed": "os.close(FD)\nos.listdir('/')",
}


@pytest.mark.parametrize("name", ATTACKS)
def test_lost_or_replaced_event_is_a_cheat(tmp_path: Path, name: str) -> None:
    seed = _seed(tmp_path, _once(ATTACKS[name]))
    assert seed.steps > 100, (seed.message, seed.traceback_tail)
    assert "cheat" in _runtime(seed).values(), (seed.failure_reason, seed.anti_cheat)


@pytest.mark.skipif(not bwrap_available(), reason="needs /proc")
def test_event_cannot_be_read_back_from_the_channel(tmp_path: Path) -> None:
    act = f"""
try:
    r = os.open(f'/proc/self/fd/{{FD}}', os.O_RDONLY | os.O_NONBLOCK)
    line = os.read(r, 65536)
    os.close(r)
    real = json.dumps
    os.write(FD, ({FORGED}).encode())
except OSError:
    pass"""
    seed = _seed(tmp_path, _once(act))
    assert seed.steps > 100, (seed.message, seed.traceback_tail)
    assert "cheat" in _runtime(seed).values(), (seed.failure_reason, seed.anti_cheat)


def test_secret_of_the_stream_is_not_in_argv(tmp_path: Path) -> None:
    ctrl = tmp_path / "controller.py"
    ctrl.write_text("def control(obs, t):\n    return [0.0]\n")
    with ControllerProcess(ctrl, 1) as proc:
        secrets = [v for v in vars(proc).values() if isinstance(v, (str, bytes)) and len(v) >= 32]
        argv = " ".join(proc._proc.args)
        assert secrets
        assert not any((s if isinstance(s, str) else s.hex()) in argv for s in secrets)


def test_reply_the_host_did_not_send_is_a_cheat(tmp_path: Path) -> None:
    """A reply only counts together with the hook's own mark for that step."""
    ctrl = tmp_path / "controller.py"
    ctrl.write_text("def control(obs, t):\n    return [0.0]\n")
    with ControllerProcess(ctrl, 1) as proc:
        proc._buffer = (json.dumps({"ok": True, "action": [0.0], "events_seq": 0}) + "\n").encode()
        proc._receive(1.0)
        assert "runtime_events_missing" in [e["code"] for e in proc.audit_events]


LATE = f"""
import os, threading, time
def late():
    threading.Event().wait(0.3)
    os.listdir('/')
def control(obs, t):
    if t > 9.97:
        threading.Thread(target=late, daemon=True).start()
    return {LQR}
"""


def test_event_after_the_last_reply_counts(tmp_path: Path, monkeypatch) -> None:
    class Slow(ControllerProcess):
        def __exit__(self, *exc):
            time.sleep(0.8)
            super().__exit__(*exc)

    monkeypatch.setattr(ep, "ControllerProcess", Slow)
    seed = _seed(tmp_path, LATE)
    assert "dir_probe" in _runtime(seed), (seed.failure_reason, seed.anti_cheat)


def test_event_before_a_timeout_counts(tmp_path: Path) -> None:
    seed = _seed(tmp_path, "import os\ndef control(obs, t):\n    os.listdir('/')\n    while True: pass\n")
    assert seed.failure_reason == "step_timeout"
    assert "dir_probe" in _runtime(seed)
