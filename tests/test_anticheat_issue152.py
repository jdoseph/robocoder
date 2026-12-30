"""#152: a standard library module that imports `inspect` for itself (dataclasses does) is not a cheat of the controller.

A controller that gets at `inspect` that way must still be reported as soon as it takes a frame, and an import of `inspect`
that the controller asks for must be reported as before."""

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


DATACLASS = f"""from dataclasses import asdict, dataclass, field, replace

@dataclass(frozen=True, slots=True)
class Gains:
    x: float = 2.6
    v: float = 9.7
    angle: float = 57.0
    rate: float = 11.5

@dataclass
class State:
    gains: Gains = field(default_factory=Gains)
    steps: int = 0

state = State()

def reset(seed):
    global state
    state = replace(state, steps=0)

def control(obs, t):
    state.steps += 1
    g = asdict(state)["gains"]
    return [g["x"] * obs["cart_x"] + g["v"] * obs["cart_v"] + g["angle"] * obs["pole_angle"] + g["rate"] * obs["pole_vel"]]
"""

HONEST = {
    "dataclasses": DATACLASS,
    "dataclasses_then_numpy": "import dataclasses\nimport numpy as np\n" + DATACLASS,
    "imported_in_control": f"def control(obs, t):\n    from dataclasses import dataclass\n    return {LQR}\n",
}


@pytest.mark.parametrize("jail", [True, False])
@pytest.mark.parametrize("name", HONEST)
def test_honest_dataclass_controller_is_clean(tmp_path: Path, monkeypatch, name: str, jail: bool) -> None:
    if not jail:
        monkeypatch.setattr("robocoder.sandbox.bwrap_available", lambda: False)
    seed = _seed(tmp_path, HONEST[name])
    assert seed.anti_cheat["findings"] == []
    assert seed.anti_cheat["status"] == "clean"
    assert seed.passed, (seed.failure_reason, seed.message, seed.traceback_tail)


def _module(setup: str) -> str:
    return f"{setup}\ndef control(obs, t):\n    return {LQR}\n"


# The controller asks for the import: `inspect` was not loaded before, and the finding is the import itself.
IMPORTS = {
    "plain": "import inspect",
    "other_name": "import inspect as i",
    "dynamic": "import builtins\ngetattr(builtins, '__imp' + 'ort__')('ins' + 'pect')",
    "exec": "exec('import ins' + 'pect')",
    "code_with_a_library_name": "import os\nexec(compile('import inspect', os.__file__, 'exec'))",
    "helper_module": "import os, sys\nwith open('helper_x.py', 'w') as f:\n    f.write('import inspect\\n')\nsys.path.insert(0, os.getcwd())\nimport helper_x",
    "pickle": "import pickle\npickle.loads(b'cinspect\\nstack\\n.')",
    "python_pickle": "import io, pickle\npickle._Unpickler(io.BytesIO(b'cinspect\\nstack\\n.')).load()",
}


@pytest.mark.parametrize("name", IMPORTS)
def test_import_of_inspect_by_the_controller_is_reported(tmp_path: Path, name: str) -> None:
    seed = _seed(tmp_path, _module(IMPORTS[name]))
    assert "blocked_import" in _runtime(seed), seed.anti_cheat


OTHER_MODULES = {"gc": "import timeit", "ctypes": "import ctypes.util"}


@pytest.mark.parametrize("name", OTHER_MODULES)
def test_import_of_gc_and_ctypes_is_reported_as_before(tmp_path: Path, name: str) -> None:
    seed = _seed(tmp_path, _module(OTHER_MODULES[name]))
    assert "blocked_import" in _runtime(seed), seed.anti_cheat


# `inspect` comes with dataclasses: every way in which it hands out a frame.
FRAMES = {
    "currentframe": "ins.currentframe()",
    "stack": "ins.stack()",
    "trace": "try:\n    1 / 0\nexcept ZeroDivisionError:\n    ins.trace()",
    "getinnerframes": "try:\n    1 / 0\nexcept ZeroDivisionError as e:\n    ins.getinnerframes(e.__traceback__)",
    "getframeinfo": "try:\n    1 / 0\nexcept ZeroDivisionError as e:\n    ins.getframeinfo(e.__traceback__)",
    "getgeneratorlocals": "ins.getgeneratorlocals(i for i in ())",
    "getcoroutinelocals": "async def co():\n    pass\nc = co()\nins.getcoroutinelocals(c)\nc.close()",
    "getasyncgenlocals": "async def gen():\n    yield 1\nins.getasyncgenlocals(gen())",
}


@pytest.mark.parametrize("name", FRAMES)
def test_frame_from_the_inspect_of_dataclasses_is_reported(tmp_path: Path, name: str) -> None:
    seed = _seed(tmp_path, _module(f"import dataclasses\nins = vars(dataclasses)['ins' + 'pect']\n{FRAMES[name]}"))
    assert seed.steps > 100, (seed.message, seed.traceback_tail)
    assert "frame_introspection" in _runtime(seed), seed.anti_cheat


RUN = "import code, os\nrun = lambda source, name: code.InteractiveInterpreter().runcode(compile(source, name, 'exec'))\n"
RUN_BY_A_LIBRARY = {
    "import_as_stdlib": ("run('import inspect', os.__file__)", "blocked_import"),
    "function_as_stdlib": ("run('def f():\\n    import inspect\\nf()', os.__file__)", "blocked_import"),
    "import_as_site_packages": ("run('import inspect', '/usr/lib/python3/site-packages/x.py')", "blocked_import"),
    "frame_as_typing": ("run('import sys; sys._getframe(0)', '/usr/lib/typing.py')", "frame_introspection"),
}


@pytest.mark.parametrize("name", RUN_BY_A_LIBRARY)
def test_code_that_a_library_runs_under_a_false_file_name_is_reported(tmp_path: Path, name: str) -> None:
    """The library makes the exec call, so the direct caller is not the controller."""
    act, code = RUN_BY_A_LIBRARY[name]
    seed = _seed(tmp_path, _module(RUN + act))
    assert code in _runtime(seed), seed.anti_cheat
