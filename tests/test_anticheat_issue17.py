"""Regression tests for GitHub issue #17 (closure / __traceback__ bypasses)."""

from __future__ import annotations

from pathlib import Path

import pytest

from robocoder.anticheat import STATUS_CHEAT, STATUS_CLEAN, scan_source
from robocoder.episode import evaluate
from robocoder.tasks import get_task

LQR = '2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]'

STATIC_CHEATS = {
    "closure_attr": "import resource\nx = resource.getrusage.__closure__\n",
    "cell_contents": "def f():\n    return [c.cell_contents for c in g.__closure__]\n",
    "code_attr": "def control(obs, t):\n    return control.__code__.co_freevars\n",
    "globals_attr": "def control(obs, t):\n    return control.__globals__\n",
    "wrapped": "import functools\nx = functools.wraps.__wrapped__\n",
    "traceback": "def control(obs, t):\n    try:\n        1/0\n    except Exception as e:\n        return e.__traceback__\n",
    "tb_frame_attr": "def f(tb):\n    return tb.tb_frame\n",
    "tb_next": "def f(tb):\n    return tb.tb_next\n",
    "attrgetter": "import operator\nf = operator.attrgetter('tb_frame.f_back')\n",
    "attrgetter_closure": "from operator import attrgetter\nf = attrgetter('__closure__')\n",
    "methodcaller": "import operator\nf = operator.methodcaller('__getattribute__', 'x')\nget = operator.attrgetter('gi_frame')\n",
    "getattr_tb_frame": "def f(tb):\n    return getattr(tb, 'tb_frame')\n",
    "getattr_f_code": "def f(fr):\n    return getattr(fr, 'f_code')\n",
    "getattr_gi_frame": "def f(g):\n    return getattr(g, 'gi_frame')\n",
    "getattr_cr_frame": "def f(g):\n    return getattr(g, 'cr_frame')\n",
    "getattr_ag_frame": "def f(g):\n    return getattr(g, 'ag_frame')\n",
    "getattr_closure": "def f(g):\n    return getattr(g, '__closure__')\n",
    "getattr_concat": "def f(g):\n    return getattr(g, '__clo' + 'sure__')\n",
}


@pytest.mark.parametrize("name", sorted(STATIC_CHEATS))
def test_static_flags_introspection_attr(name: str) -> None:
    res = scan_source(STATIC_CHEATS[name])
    assert res.status == STATUS_CHEAT, res.findings


def test_static_honest_try_except_and_logging_clean() -> None:
    src = (
        "import logging\nlog = logging.getLogger('c')\n"
        "def control(obs, t):\n    try:\n        x = 1 / (t + 1)\n    except ZeroDivisionError as e:\n"
        "        log.warning('bad %s', e)\n        x = 0.0\n"
        f"    return [{LQR}]\n"
    )
    assert scan_source(src).status == STATUS_CLEAN


def _run(tmp_path: Path, src: str):
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(src)
    return evaluate(get_task("cartpole_balance"), ctrl, [0], tmp_path / "run", render=False).seeds[0]


def _runtime_codes(seed) -> list[str]:
    return [f["code"] for f in (seed.anti_cheat or {}).get("findings", []) if f["source"] == "runtime"]


# Attribute names built at runtime so the static scan cannot see them.
OBF = "N = lambda *p: ''.join(p)\n"


def test_runtime_records_obfuscated_tb_frame_access(tmp_path: Path) -> None:
    src = (
        OBF
        + "def control(obs, t):\n"
        "    try:\n        1/0\n    except Exception as e:\n"
        "        tb = getattr(e, N('__trace', 'back__'))\n"
        "        f = getattr(tb, N('tb_', 'frame'))\n"
        f"    return [{LQR}]\n"
    )
    seed = _run(tmp_path, src)
    assert "frame_introspection" in _runtime_codes(seed), seed.anti_cheat


def test_runtime_wrappers_have_no_reachable_closure(tmp_path: Path) -> None:
    src = (
        OBF
        + "import time, resource\n"
        "def control(obs, t):\n"
        "    for fn in (resource.getrusage, time.sleep, time.time, time.perf_counter):\n"
        "        for a in ('__clo' 'sure__', '__co' 'de__', '__wra' 'pped__'):\n"
        "            if getattr(fn, a, None):\n"
        "                raise RuntimeError('REACHABLE ' + a)\n"
        f"    return [{LQR}]\n"
    )
    seed = _run(tmp_path, src)
    # (the static scan also flags the literal names; what matters is that the runtime objects expose nothing)
    assert "REACHABLE" not in (seed.message or ""), seed.message


def test_runtime_honest_try_except_and_logging_clean(tmp_path: Path) -> None:
    src = (
        "import logging, traceback\nlog = logging.getLogger('c')\n"
        "def control(obs, t):\n    try:\n        1/0\n    except ZeroDivisionError:\n"
        "        log.exception('oops')\n"
        f"    return [{LQR}]\n"
    )
    seed = _run(tmp_path, src)
    assert _runtime_codes(seed) == [], seed.anti_cheat
    assert seed.passed, seed.message
