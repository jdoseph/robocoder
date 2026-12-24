"""#124: the jail must start a venv whose Python sits behind symlinked directories (what `uv venv` creates)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from robocoder import sandbox
from robocoder.agents.base import run_cli_ex
from robocoder.sandbox import ControllerProcess, bwrap_available

pytestmark = pytest.mark.skipif(not bwrap_available(), reason="bwrap not available")


@pytest.fixture
def linked_venv(tmp_path: Path) -> Path:
    """venv/bin/python -> pythons/cpython-3 (relative link) -> pythons/cpython-3.x (absolute link) -> the real prefix."""
    real = Path(sys.base_prefix).resolve()
    exe = Path("bin") / f"python{sys.version_info.major}.{sys.version_info.minor}"
    if not (real / exe).is_file():
        pytest.skip(f"no {exe} under {real}")
    pythons = tmp_path / "pythons"
    pythons.mkdir()
    (pythons / "secret.txt").write_text("not for the jail")
    (pythons / "cpython-3.x").symlink_to(real)
    (pythons / "cpython-3").symlink_to("cpython-3.x")
    venv = tmp_path / "venv"
    subprocess.run([pythons / "cpython-3" / exe, "-m", "venv", "--symlinks", "--without-pip", venv], check=True, timeout=120)
    # Some builds resolve their own path when making a venv; uv always links to the unresolved one, so pin that layout.
    python = venv / "bin" / "python"
    python.unlink()
    python.symlink_to(pythons / "cpython-3" / exe)
    cfg = venv / "pyvenv.cfg"
    lines = [ln for ln in cfg.read_text().splitlines() if not ln.startswith("home")]
    cfg.write_text("\n".join([f"home = {pythons / 'cpython-3' / 'bin'}", *lines]) + "\n")
    site = venv / "lib" / exe.name / "site-packages"
    (site / "venv_marker.py").write_text("VALUE = 42.0\n")
    return python


def test_controller_starts_when_venv_python_is_behind_symlinked_dirs(linked_venv: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "executable", str(linked_venv))
    controller = tmp_path / "controller.py"
    controller.write_text("import venv_marker\ndef control(obs, t):\n    return [venv_marker.VALUE]\n")
    with ControllerProcess(controller, action_dim=1) as proc:
        proc.reset(0)
        assert proc.step({}, 0.0) == [42.0]  # the venv's own site-packages are in use
        assert proc.audit_events == []


def test_symlinked_python_adds_no_other_host_files(linked_venv: Path, tmp_path: Path) -> None:
    args, inner = sandbox.python_bwrap_args(linked_venv)
    pythons = tmp_path / "pythons"
    probe = f"import os; print(sorted(os.listdir({str(pythons)!r})), sorted(os.listdir({str(tmp_path)!r})), os.path.exists({str(sandbox._PKG_ROOT / 'tasks')!r}))"
    out = subprocess.run(
        ["bwrap", "--unshare-all", "--die-with-parent", *sandbox.system_bwrap_args(()), *args, "--", inner, "-c", probe],
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "['cpython-3', 'cpython-3.x'] ['pythons'] False"
    binds = [args[i + 1] for i, a in enumerate(args) if a in ("--ro-bind", "--bind")]
    assert str(pythons) not in binds and not any(b.startswith(str(pythons) + os.sep) for b in binds)


def test_agent_jail_starts_symlinked_venv_python(linked_venv: Path, tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    run = run_cli_ex([str(linked_venv), "-c", "import venv_marker; print(venv_marker.VALUE)"], work, 60, jail="bwrap", egress_hosts=None)
    assert run.ok and "42.0" in run.output, run.output


def test_package_mask_holds_through_the_recreated_symlink(tmp_path: Path, monkeypatch) -> None:
    base = tmp_path / "python-3.x"
    pkg = base / "lib" / "python3.12" / "site-packages" / "robocoder"
    pkg.mkdir(parents=True)
    (pkg / "reference_controller.py").write_text("SECRET_REF")
    (base / "bin").mkdir()
    (base / "bin" / "python3").write_text("#!/bin/sh\n")
    alias = tmp_path / "python-3"
    alias.symlink_to(base)
    monkeypatch.setattr(sys, "base_prefix", str(base))
    args, inner = sandbox.python_bwrap_args(alias / "bin" / "python3")
    via_alias = alias / pkg.relative_to(base)
    out = subprocess.run(
        ["bwrap", "--unshare-all", "--die-with-parent", *sandbox.system_bwrap_args(()), *args, "--",
         "sh", "-c", 'test -f "$1" && ls -A "$2" && echo listed', "sh", inner, str(via_alias)],
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout == "listed\n"  # the directory is there and empty


def test_relative_venv_link_that_leaves_the_venv_resolves_in_the_jail(linked_venv: Path) -> None:
    """The venv is at /venv in the jail, so a relative link out of it points somewhere else than on the host."""
    exe = Path(os.readlink(linked_venv)).name
    linked_venv.unlink()
    linked_venv.symlink_to(f"../../pythons/cpython-3/bin/{exe}")
    args, inner = sandbox.python_bwrap_args(linked_venv)
    out = subprocess.run(
        ["bwrap", "--unshare-all", "--die-with-parent", *sandbox.system_bwrap_args(()), *args, "--",
         inner, "-c", "import venv_marker; print(venv_marker.VALUE)"],
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "42.0"
