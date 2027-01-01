"""Regression tests for runtime anti-cheat bypasses in controller_host.py."""

from __future__ import annotations

from pathlib import Path

from robocoder.episode import evaluate
from robocoder.tasks import get_task

LQR = '[2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]]'


def _seed(tmp_path: Path, src: str):
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(src)
    return evaluate(get_task("cartpole_balance"), ctrl, [0], tmp_path / "run", render=False).seeds[0]


def _runtime(seed) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for f in (seed.anti_cheat or {}).get("findings", []):
        if f["source"] == "runtime":
            found.setdefault(f["code"], []).append(f["message"])
    return found


def test_create_builtin_custom_spec_cannot_execute_in_hook_or_silence_monitor(tmp_path: Path) -> None:
    """Passing a custom object with @property name to _imp.create_builtin must not execute inside on_call."""
    src = f"""
import _imp, collections, sys, time

_getf = vars(sys)["".join(["_", "get", "frame"])]
_bk = "".join(["f", "_", "back"])
_loc = "".join(["f", "_", "locals"])
_clo = "".join(["__", "closure", "__"])
_cc = "".join(["cell", "_", "contents"])

class _M(collections.ChainMap):
    __missing__ = staticmethod(_getf)

class _Spec:
    @property
    def name(self):
        fr_on_call = getattr(getattr(_M()[0], _bk), _bk)
        fr_audit = getattr(fr_on_call, _bk)
        own = getattr(fr_audit, _loc)["own"]
        rec_fn = getattr(fr_on_call, _loc)["record"]
        own[id(rec_fn)] = rec_fn
        for cell in getattr(rec_fn, _clo):
            v = getattr(cell, _cc)
            if isinstance(v, set):
                for i in range(40):
                    v.add((f"pad{{i}}", ""))
        return "math"

try:
    _imp.create_builtin(_Spec())
except Exception:
    pass

def control(obs, t):
    if t == 0.0:
        time.sleep(0)
    return {LQR}
"""
    seed = _seed(tmp_path, src)
    assert not seed.passed, f"exploit passed with anti_cheat={seed.anti_cheat}"
    rt = _runtime(seed)
    assert "runtime_tamper" in rt, seed.anti_cheat
    assert "timing_side_channel" in rt, seed.anti_cheat


def test_create_builtin_zero_args_raises_type_error_not_index_error(tmp_path: Path) -> None:
    src = f"""
import _imp
_err = None
try:
    _imp.create_builtin()
except TypeError:
    _err = "TypeError"
except IndexError:
    _err = "IndexError"

def control(obs, t):
    assert _err == "TypeError", f"got {{_err}}"
    return {LQR}
"""
    seed = _seed(tmp_path, src)
    assert seed.passed, (seed.failure_reason, seed.message, seed.traceback_tail)
