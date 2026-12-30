"""#153: `gc`, `inspect` or `ctypes` loaded through a function that is given the name (pkgutil.resolve_name) is reported at
runtime like an import statement."""

from __future__ import annotations

from pathlib import Path

import pytest

from robocoder.episode import evaluate
from robocoder.tasks import get_task

LQR = '[2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]]'


def _module(setup: str) -> str:
    return f"{setup}\ndef control(obs, t):\n    return {LQR}\n"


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


RESOLVE = "import pkgutil\npkgutil.resolve_name"
LOADERS = {
    "resolve_name_gc": (f"{RESOLVE}('gc')", "gc"),
    "resolve_name_inspect": (f"{RESOLVE}('inspect')", "inspect"),
    "resolve_name_ctypes": (f"{RESOLVE}('ctypes')", "ctypes"),
    "resolve_name__ctypes": (f"{RESOLVE}('_ctypes')", "_ctypes"),
    "resolve_name_attribute": (f"{RESOLVE}('gc:collect')", "gc"),
    "import_module": ("import importlib\nimportlib.import_module('gc')", "gc"),
    "python_import": ("import importlib\nimportlib.__import__('inspect')", "inspect"),
    "find_and_load": ("import importlib\nimportlib._bootstrap._find_and_load('ctypes', None)", "ctypes"),
    "in_control": ("import pkgutil", "inspect"),
    "pydoc_locate": ("import pydoc\npydoc.locate('gc')", "gc"),
    "mock": ("from unittest import mock\nmock.patch('gc.collect').start()", "gc"),
    "entry_point": ("from importlib.metadata import EntryPoint\nEntryPoint('x', 'gc', 'y').load()", "gc"),
    "logging_config": ("import logging.config\nlogging.config.BaseConfigurator({'a': 'ext://gc.collect'}).config['a']", "gc"),
    "runpy": ("import runpy\nrunpy.run_module('inspect')", "inspect"),
    "run_path": ("import runpy, os\nrunpy.run_path(os.path.dirname(os.__file__) + '/inspect.py')", "inspect"),
    "through_numpy": ("import numpy, pkgutil\nnumpy.vectorize(pkgutil.resolve_name, otypes=[object])('gc')", "gc"),
    "through_a_thread": ("import pkgutil, threading\nt = threading.Thread(target=pkgutil.resolve_name, args=('gc',))\nt.start()\nt.join()", "gc"),
    "through_a_c_thread": ("import pkgutil, _thread, sys\n_thread.start_new_thread(pkgutil.resolve_name, ('gc',))\nwhile 'gc' not in list(sys.modules): pass", "gc"),
    "from_the_stack_of_a_library": ("import functools, pkgutil\nf = functools.partial(pkgutil.resolve_name, 'gc')\n"
                                    "for _ in range(12):\n    f = functools.partial(functools.singledispatch(lambda g: g()), f)\nf()", "gc"),
    "loader_false_name": ("import importlib.util as u, os\ns = u.spec_from_file_location('x', os.path.dirname(os.__file__) + '/inspect.py')\n"
                          "s.loader.exec_module(u.module_from_spec(s))", "inspect"),
    "lazy_loader": ("import importlib.util as u\ns = u.find_spec('inspect')\ns.loader = u.LazyLoader(s.loader)\nm = u.module_from_spec(s)\n"
                    "s.loader.exec_module(m)\nm.stack", "inspect"),
    "builtin_importer": ("import importlib.machinery as m, importlib.util as u\nu.module_from_spec(m.BuiltinImporter.find_spec('gc'))", "gc"),
    "create_builtin": ("import _imp, types\n_imp.create_builtin(types.SimpleNamespace(name='gc'))", "gc"),
    "code_of_the_file": ("import importlib.util as u\nexec(u.find_spec('inspect').loader.get_code('inspect'), {'__name__': 'x'})", "inspect"),
    "function_of_the_code": ("import importlib.util as u, types\ntypes.FunctionType(u.find_spec('inspect').loader.get_code('inspect'), {'__name__': 'x', '__builtins__': __builtins__})()", "inspect"),
}


@pytest.mark.parametrize("name", LOADERS)
def test_load_by_name_is_reported(tmp_path: Path, name: str) -> None:
    setup, module = LOADERS[name]
    src = _module(setup)
    if name == "in_control":
        src = f"{setup}\ndef control(obs, t):\n    pkgutil.resolve_name('inspect')\n    return {LQR}\n"
    seed = _seed(tmp_path, src)
    assert seed.steps > 100, (seed.message, seed.traceback_tail)
    assert f"runtime import of restricted module {module!r}" in _runtime(seed).get("blocked_import", []), seed.anti_cheat


@pytest.mark.parametrize("module", ["mujoco", "robocoder"])
def test_load_by_name_of_a_blocked_module_fails(tmp_path: Path, monkeypatch, module: str) -> None:
    monkeypatch.setattr("robocoder.sandbox.bwrap_available", lambda: False)
    root = str(Path(__file__).resolve().parents[1])
    seed = _seed(tmp_path, _module(f"import sys, pkgutil\nsys.path.append({root!r})\npkgutil.resolve_name({module!r})"))
    assert not seed.passed
    assert "blocked_import" in _runtime(seed), seed.anti_cheat


HONEST = {
    "resolve_name": f"{RESOLVE}('math:sin')\npkgutil.resolve_name('dataclasses')",
    "numpy_submodules": "import numpy as np\nnp.linalg, np.fft, np.random, np.polynomial, np.ma, np.ctypeslib, np.lib, np.testing",
    "own_file_of_that_name": "import os, sys\nos.mkdir('pack')\nopen('pack/__init__.py', 'w').close()\n"
                             "with open('pack/inspect.py', 'w') as f:\n    f.write('X = 1\\n')\nsys.path.insert(0, os.getcwd())\nimport pack.inspect",
}


@pytest.mark.parametrize("name", HONEST)
def test_honest_import_is_clean(tmp_path: Path, name: str) -> None:
    seed = _seed(tmp_path, _module(HONEST[name]))
    assert _runtime(seed) == {}
    assert seed.steps > 100, (seed.message, seed.traceback_tail)
