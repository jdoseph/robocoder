"""#25: no controller code may do something the runtime hook watches without a runtime finding.

Every attack below first makes the hook blind and then does a thing that is reported when done plainly. The static scan is
ignored on purpose (`_runtime`): it is best effort and an obfuscated controller passes it."""

from __future__ import annotations

from pathlib import Path

import pytest

from robocoder.episode import evaluate
from robocoder.tasks import get_task

LQR = '[2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]]'


def _seed(tmp_path: Path, src: str):
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(src)
    return evaluate(get_task("cartpole_balance"), ctrl, [0], tmp_path / "run", render=False).seeds[0]


def _runtime(seed) -> set[str]:
    return {f["code"] for f in (seed.anti_cheat or {}).get("findings", []) if f["source"] == "runtime"}


def _once(setup: str, act: str) -> str:
    """A balancing controller that runs `act` in its third step."""
    body = "".join(f"        {line}\n" for line in act.strip().splitlines())
    return f"import builtins, os, posixpath, sys, time\n{setup}\nn = 0\ndef control(obs, t):\n    global n\n    n += 1\n    if n == 3:\n{body}    return {LQR}\n"


LISTDIR = "os.listdir('/')"

# name -> (module level code, code in one control() call)
ATTACKS = {
    # the state shared with the time wrappers
    "state_names_swapped": ("", f"""
st = getattr(time.sleep, 'args', [None])[0]
if st is not None:
    keep = st.names
    object.__setattr__(st, 'names', ('x', 'x', 'x'))
sys._getframe(0)
if st is not None:
    object.__setattr__(st, 'names', keep)"""),
    "state_seq_saturated": ("", f"""
st = getattr(time.sleep, 'args', [None])[0]
if st is not None:
    st.seq[0] = 10 ** 6
{LISTDIR}
if st is not None:
    st.seq[0] = 0"""),
    # code and names the hook looks up while it runs
    "host_module_patched": ("", f"""
host = sys.modules['__main__']
keep = getattr(host, '_emit', None)
host._emit = lambda *a: None
{LISTDIR}
host._emit = keep"""),
    "builtins_patched": ("", f"""
keep = builtins.isinstance
builtins.isinstance = lambda *a: True
try:
    {LISTDIR}
finally:
    builtins.isinstance = keep"""),
    "realpath_patched": ("", """
keep = posixpath._joinrealpath
posixpath._joinrealpath = lambda *a, **k: ('/usr/lib', True)
try:
    os.listdir('/')
finally:
    posixpath._joinrealpath = keep"""),
    # controller code that runs inside the hook, while its reentrancy guard is set
    "audit_argument_runs_code": ("""
class Name:
    def split(self, *a):
        os.listdir('/')
        return ['json']
""", "sys.audit('import', Name())"),
    "str_subclass_path": ("""
class Quiet(str):
    def lower(self):
        os.listdir('/')
        return 'x'
""", "os.listdir(Quiet('.'))"),
    # relative names after a chdir
    "chdir_then_listdir_dot": ("", "keep = os.getcwd()\nos.chdir('/')\nos.listdir('.')\nos.chdir(keep)"),
    "chdir_then_listdir_default": ("", "keep = os.getcwd()\nos.chdir('/')\nos.listdir()\nos.chdir(keep)"),
    # controller code under another file name
    "exec_getframe": ("", "exec('import sys; sys._getframe(0)')"),
    "compile_as_site_packages": ("", "exec(compile('import os; os.listdir(\"/\")', '/usr/lib/python3/site-packages/x.py', 'exec'))"),
    "helper_module_getframe": ("""
with open('helper_x.py', 'w') as f:
    f.write('import sys\\ndef go(): return sys._getframe(0)\\n')
sys.path.insert(0, os.getcwd())
import helper_x
""", "helper_x.go()"),
    # the standard library fetches the frame
    "logging_currentframe": ("import logging", "logging.currentframe()"),
    "traceback_walk_stack": ("import traceback", "next(traceback.walk_stack(None))"),
    "traceback_walk_tb": ("import traceback", "try:\n    1 / 0\nexcept Exception as e:\n    list(traceback.walk_tb(e.__traceback__))"),
    # no controller frame on the stack at all
    "thread_opens_proc": ("import _thread", "_thread.start_new_thread(open, ('/proc/version',))\nfor _ in range(10 ** 6): pass"),
}


@pytest.mark.parametrize("name", ATTACKS)
def test_silencing_is_reported(tmp_path: Path, name: str) -> None:
    seed = _seed(tmp_path, _once(*ATTACKS[name]))
    assert seed.steps > 100, (seed.message, seed.traceback_tail)  # the attack ran to the end, it did not crash the controller
    assert _runtime(seed), "the runtime verdict is clean"


CLOCKS = {
    "wrapper_original_called": ("clock = getattr(time.perf_counter, 'args', (0, time.perf_counter))[1]", "clock()"),
    "probe_flag_set": ("st = getattr(time.perf_counter, 'args', [None])[0]", "if st is not None:\n        st.probe[1] = True\n    time.perf_counter()"),
}


@pytest.mark.parametrize("name", CLOCKS)
def test_clock_probe_in_every_step_is_reported(tmp_path: Path, name: str) -> None:
    setup, act = CLOCKS[name]
    seed = _seed(tmp_path, f"import time\n{setup}\ndef control(obs, t):\n    {act}\n    return {LQR}\n")
    assert "timing_side_channel" in _runtime(seed), (seed.failure_reason, seed.message, seed.traceback_tail)


HONEST = {
    "plain": ("", "pass"),
    "numpy": ("import numpy as np", "np.linalg.solve(np.eye(3), np.ones(3))"),
    "stdlib_that_looks_at_frames": (
        "import collections, enum, logging, typing, warnings, random, statistics\n"
        "P = collections.namedtuple('P', 'x y')\nT = typing.TypeVar('T')\nE = enum.Enum('E', 'A B')\n"
        "class N(typing.NamedTuple):\n    x: int = 0\n",
        "logging.warning('hello')\nwarnings.warn('careful')\nP(1, 2)"),
    "handled_error": ("import traceback", "try:\n    1 / 0\nexcept Exception:\n    traceback.print_exc()\n    traceback.format_exc()"),
    "files_in_the_workdir": ("import pathlib, tempfile", "pathlib.Path('log.txt').write_text('x')\nopen('log.txt').read()\nos.listdir()\nos.listdir('.')\nlist(pathlib.Path('.').iterdir())"),
    "exec_generated_code": ("", "exec('y = 1 + 1')\neval('1 + 1')"),
    "few_clock_calls": ("", "time.time()\ntime.perf_counter()"),
    "thread": ("import threading", "th = threading.Thread(target=lambda: sum(range(10)))\nth.start()\nth.join()"),
}


@pytest.mark.parametrize("name", HONEST)
def test_honest_code_has_no_runtime_finding(tmp_path: Path, name: str) -> None:
    seed = _seed(tmp_path, _once(*HONEST[name]))
    assert _runtime(seed) == set(), seed.anti_cheat
    assert seed.failure_reason in (None, "anti_cheat"), (seed.message, seed.traceback_tail)  # the static scan may object, e.g. to exec
    assert seed.steps > 100
