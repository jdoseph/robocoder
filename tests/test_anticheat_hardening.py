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


def test_frame_introspection_via_chainmap_missing_is_reported(tmp_path: Path) -> None:
    """Calling sys._getframe via collections.ChainMap.__missing__ must not hide behind FRAME_USERS."""
    src = f"""
import collections, sys

class _M(collections.ChainMap):
    __missing__ = staticmethod(vars(sys)["_" + "getframe"])

_frame = _M()[0]

def control(obs, t):
    return {LQR}
"""
    seed = _seed(tmp_path, src)
    assert not seed.passed, seed.anti_cheat
    assert "frame_introspection" in _runtime(seed), seed.anti_cheat


def test_frame_introspection_via_stdlib_callback_is_reported(tmp_path: Path) -> None:
    """Passing sys._getframe as a callback through two frames in the same stdlib file must be reported."""
    src_direct = f"""
import functools, sys

_getf = vars(sys)["_" + "getframe"]
_fn = functools.singledispatch(functools.singledispatch(_getf))
_frame = _fn(0)

def control(obs, t):
    return {LQR}
"""
    seed = _seed(tmp_path, src_direct)
    assert not seed.passed, seed.anti_cheat
    assert "frame_introspection" in _runtime(seed), seed.anti_cheat


def test_honest_frame_users_remain_clean(tmp_path: Path) -> None:
    """Legitimate stdlib/numpy frame users (namedtuple, enum, typing, warnings, logging, numpy.r_) stay clean."""
    src = f"""
import collections, enum, logging, typing, warnings
import numpy as np

Pt = collections.namedtuple("Pt", "x y")
class E(enum.Enum):
    A = 1
T = typing.TypeVar("T")
_arr = np.r_[1, 2, 3]
logging.getLogger("ctrl").debug("hello")
warnings.filterwarnings("ignore")
warnings.warn("harmless")

def control(obs, t):
    _ = Pt(1, 2), E.A, _arr
    return {LQR}
"""
    seed = _seed(tmp_path, src)
    assert seed.passed, (seed.failure_reason, seed.message, seed.anti_cheat)
    assert _runtime(seed) == {}, seed.anti_cheat


def test_scan_source_deep_ast_does_not_crash_with_recursion_error() -> None:
    """Deeply chained expressions that ast.parse accepts must not crash scan_source with RecursionError."""
    from robocoder.anticheat import STATUS_SUSPICIOUS, scan_source

    sources = [
        'x = ' + ' + '.join(['"a"'] * 1200) + '\ndef control(obs, t): return [0.0]\n',
        'def reset(seed):\n    x = ' + ' + '.join(['seed'] * 1200) + '\ndef control(obs, t): return [0.0]\n',
        'x = a' + '.b' * 1200 + '\ndef control(obs, t): return [0.0]\n',
    ]
    for src in sources:
        res = scan_source(src)
        assert res.status == STATUS_SUSPICIOUS
        assert any(f["code"] == "unparseable" for f in res.findings)
