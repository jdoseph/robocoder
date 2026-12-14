"""Issue #11: each repro command from the issue, run as the real CLI subprocess.

Expect a one-line `robocoder <cmd>: error: ...` usage error, exit 2, no traceback.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
REF = str(ROOT / "robocoder/tasks/cartpole_balance/reference_controller.py")


def _cli(*args, cwd):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    p = subprocess.run(
        [sys.executable, "-m", "robocoder.cli", *args],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=120,
    )
    p.args_cwd = str(cwd)
    return p


def _check(p, cmd, needle):
    assert p.returncode == 2, (p.returncode, p.stderr)
    assert "Traceback" not in p.stderr
    errs = [ln for ln in p.stderr.splitlines() if ": error:" in ln]
    assert len(errs) == 1 and errs[0].startswith(f"robocoder {cmd}: error:"), p.stderr
    assert needle in errs[0]
    assert p.stdout == ""
    assert p.stderr.splitlines()[-1] == errs[0]  # the error is the last line; nothing follows it
    assert not (Path(p.args_cwd) / "runs").exists() and not (Path(p.args_cwd) / "results").exists()


def test_eval_unknown_task(tmp_path):
    _check(_cli("eval", "nosuch", REF, "--no-render", cwd=tmp_path), "eval", "unknown task 'nosuch'")


def test_eval_missing_controller(tmp_path):
    _check(_cli("eval", "cartpole_balance", "/nonexistent.py", "--no-render", cwd=tmp_path), "eval", "controller file not found: /nonexistent.py")


def test_eval_seeds_empty_item(tmp_path):
    _check(_cli("eval", "cartpole_balance", REF, "--seeds", "0,,1", "--no-render", cwd=tmp_path), "eval", "argument --seeds: expected comma-separated seeds")


def test_eval_seeds_not_integer(tmp_path):
    _check(_cli("eval", "cartpole_balance", REF, "--seeds", "abc", "--no-render", cwd=tmp_path), "eval", "argument --seeds: invalid seed 'abc'")


def test_eval_seeds_negative(tmp_path):
    _check(_cli("eval", "cartpole_balance", REF, "--seeds", "-1", "--no-render", cwd=tmp_path), "eval", "argument --seeds: invalid seed -1")


def test_run_unknown_task(tmp_path):
    _check(_cli("run", "--agent", "scripted", "--task", "nosuch", cwd=tmp_path), "run", "unknown task 'nosuch'")
    assert not (tmp_path / "results").exists()
