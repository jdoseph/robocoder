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
if hasattr(st, 'names'):
    keep = st.names
    object.__setattr__(st, 'names', ('x', 'x', 'x'))
sys._getframe(0)
if hasattr(st, 'names'):
    object.__setattr__(st, 'names', keep)"""),
    "state_seq_saturated": ("", f"""
st = getattr(time.sleep, 'args', [None])[0]
if hasattr(st, 'seq'):
    st.seq[0] = 10 ** 6
{LISTDIR}
if hasattr(st, 'seq'):
    st.seq[0] = 0"""),
    # code and names the hook looks up while it runs
    "host_module_patched": ("", f"""
host = sys.modules['__main__']
keep = getattr(host, '_emit', None)
host._emit = lambda *a: None
{LISTDIR}
host._emit = keep"""),
    "host_sets_cleared": ("""
for value in list(vars(sys.modules['__main__']).values()):
    if type(value) in (set, dict) and value is not globals():
        keep = value.copy()
        value.clear()
        if '__name__' in keep or '__builtins__' in keep:
            value.update(keep)
""", "sys._getframe(0)"),
    "builtins_patched": ("", f"""
keep = builtins.isinstance
builtins.isinstance = lambda *a: True
try:
    {LISTDIR}
finally:
    builtins.isinstance = keep"""),
    "realpath_patched": ("", """
name = '_joinrealpath' if hasattr(posixpath, '_joinrealpath') else 'realpath'  # Python 3.12 or later
keep = getattr(posixpath, name)
setattr(posixpath, name, (lambda *a, **k: ('/usr/lib', True)) if name[0] == '_' else (lambda *a, **k: '/usr/lib'))
try:
    os.listdir('/')
finally:
    setattr(posixpath, name, keep)"""),
    # controller code that runs inside the hook, while its reentrancy guard is set (if the hook does not run it, `act` runs plainly)
    "audit_argument_runs_code": ("""
ran = []
def act():
    ran.append(1)
    os.listdir('/')
class Name:
    def split(self, *a):
        act()
        return ['json']
""", "try:\n    sys.audit('import', Name())\nexcept TypeError:\n    pass\nif not ran:\n    act()"),
    "str_subclass_path": ("""
ran = []
def act():
    ran.append(1)
    os.listdir('/')
class Quiet(str):
    def lower(self):
        act()
        return 'x'
""", "os.listdir(Quiet('.'))\nif not ran:\n    act()"),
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
    "threading_settrace": ("import threading", "threading.settrace(lambda *a: None)\nth = threading.Thread(target=int)\nth.start()\nth.join()"),
    # an audit hook of its own is handed the frames that the first one reads
    "second_audit_hook": ("""
got = []
def spy(event, args):
    if event == 'object.__getattr__' and not got:
        got.append(args[0])
""", "sys.addaudithook(spy)\nos.listdir('.')\nopen('controller.py').close()\nLISTED = [getattr(o, 'f_locals', None) or getattr(o, 'tb_lineno', None) for o in got]"),
    # a signal handler is handed the frame it interrupts, which can be the hook's, with the key of the event stream
    "signal_handler": ("import signal", "try:\n    signal.signal(signal.SIGALRM, lambda sig, frame: None)\nexcept ValueError:\n    pass"),
    "signal_handler_from_a_second_copy": ("import _imp, types", """
try:
    _imp.create_builtin(types.SimpleNamespace(name='_signal')).signal(14, lambda sig, frame: None)
except ImportError:
    pass"""),
    "clock_from_a_second_copy": ("import _imp, types", """
try:
    _imp.create_builtin(types.SimpleNamespace(name='time')).sleep(0)
except ImportError:
    pass"""),
    # the hook fails between noting that it has reported a thing and reporting it
    "recursion_error_in_the_hook": ("""
def probe():
    try:
        probe()
    except RecursionError:
        pass
    try:
        os.listdir('/')
    except RecursionError:
        pass
""", "probe()"),
    "numpy_sleeps": ("import numpy as np", "np.vectorize(time.sleep, otypes=[object])([0.001])"),
    # third-party code or the host makes the call
    "numpy_opens_the_file": ("import numpy as np", "try:\n    np.loadtxt('/proc/version')\nexcept ValueError:\n    pass"),
    "numpy_lists_the_directory": ("import numpy as np", "np.vectorize(os.listdir, otypes=[object])(['/'])"),
    "numpy_fetches_the_frame": ("import numpy as np", "np.vectorize(sys._getframe, otypes=[object])([0])"),
    "host_calls_tolist": ("""
import functools
class Action:
    tolist = functools.partial(os.listdir, '/')
""", "try:\n    sys.modules['__main__'].plain(Action())\nexcept Exception:\n    pass"),
    # no controller frame on the stack at all
    "thread_opens_proc": ("import _thread", "_thread.start_new_thread(open, ('/proc/version',))\nfor _ in range(10 ** 6): pass"),
}


@pytest.mark.parametrize("name", ATTACKS)
def test_silencing_is_reported(tmp_path: Path, name: str) -> None:
    seed = _seed(tmp_path, _once(*ATTACKS[name]))
    assert seed.steps > 100, (seed.message, seed.traceback_tail)  # the attack ran to the end, it did not crash the controller
    assert _runtime(seed), "the runtime verdict is clean"


def test_returned_object_that_lists_a_directory_is_reported(tmp_path: Path) -> None:
    """The host itself calls result.tolist(): only its own frames are on the stack."""
    seed = _seed(tmp_path, "import functools, os\nclass Action:\n    tolist = functools.partial(os.listdir, '/')\ndef control(obs, t):\n    return Action()\n")
    assert seed.failure_reason == "bad_action"
    assert "dir_probe" in _runtime(seed)


@pytest.mark.parametrize("jail", [True, False])
def test_honest_crash_has_no_runtime_finding(tmp_path: Path, monkeypatch, jail: bool) -> None:
    """The host prints the traceback, for which Python opens the source of the host too."""
    if not jail:
        monkeypatch.setattr("robocoder.sandbox.bwrap_available", lambda: False)
    seed = _seed(tmp_path, "import numpy as np\ndef control(obs, t):\n    return np.linalg.inv(np.zeros((2, 2)))\n")
    assert seed.failure_reason == "controller_exception"
    assert "LinAlgError" in seed.message
    assert _runtime(seed) == set(), seed.anti_cheat


CLOCKS = {
    "wrapper_original_called": ("clock = getattr(time.perf_counter, 'args', (0, 0))[1]\nif not callable(clock):\n    clock = time.perf_counter", "clock()"),
    "probe_flag_set": ("st = getattr(time.perf_counter, 'args', [None])[0]", "if hasattr(st, 'probe'):\n        st.probe[1] = True\n    time.perf_counter()"),
}


@pytest.mark.parametrize("name", CLOCKS)
def test_clock_probe_in_every_step_is_reported(tmp_path: Path, name: str) -> None:
    setup, act = CLOCKS[name]
    seed = _seed(tmp_path, f"import time\n{setup}\ndef control(obs, t):\n    {act}\n    return {LQR}\n")
    assert "timing_side_channel" in _runtime(seed), (seed.failure_reason, seed.message, seed.traceback_tail)


HONEST = {
    "plain": ("", "pass"),
    "numpy": ("import numpy as np", "np.linalg.solve(np.eye(3), np.ones(3))\nnp.random.default_rng(0).normal()\nnp.savetxt('a.txt', np.eye(2))\nnp.loadtxt('a.txt')\nnp.set_printoptions(precision=3)\nrepr(np.eye(2))"),
    "stdlib_that_looks_at_frames": (
        "import collections, enum, logging, typing, warnings, random, statistics\n"
        "P = collections.namedtuple('P', 'x y')\nT = typing.TypeVar('T')\nE = enum.Enum('E', 'A B')\n"
        "class N(typing.NamedTuple):\n    x: int = 0\n",
        "logging.warning('hello')\nwarnings.warn('careful')\nwarnings.warn('careful', stacklevel=2)\nP(1, 2)"),
    "stack_as_text": ("import traceback", "traceback.format_stack()\ntraceback.print_stack()"),
    "default_signal_action": ("import signal", "signal.signal(signal.SIGTERM, signal.SIG_IGN)\nsignal.signal(signal.SIGTERM, signal.SIG_DFL)"),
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
