"""robocoder/audit/<task>/ (variant.py, near_miss.py, exploit.py, audit.toml) must ship in the wheel.

Verified by hand: `pip wheel .` includes all 28 files and `robocoder audit --task cartpole_balance` works from an
installed wheel outside the repo. These tests pin the config that makes that true. Do NOT add robocoder/audit/__init__.py:
robocoder/audit.py is the module `robocoder.audit`; a package of the same name would shadow it and break `robocoder audit`.
Set ROBOCODER_TEST_WHEEL=1 to also build a wheel (needs setuptools or network) and inspect it.
"""
import fnmatch
import os
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / "robocoder" / "audit"
FILES = {"audit.toml", "exploit.py", "near_miss.py", "variant.py"}


def _cfg():
    return tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]


def test_every_audit_dir_has_its_files():
    dirs = [d for d in AUDIT.iterdir() if d.is_dir() and d.name != "__pycache__"]
    assert dirs
    for d in dirs:
        assert FILES <= {p.name for p in d.iterdir()}, d


def test_audit_dir_is_not_a_package_shadowing_audit_py():
    assert (ROOT / "robocoder" / "audit.py").exists()
    assert not (AUDIT / "__init__.py").exists()


def test_package_discovery_and_data_cover_audit_files():
    cfg = _cfg()
    find = cfg["packages"]["find"]
    assert find.get("namespaces", True) is True  # audit/<task>/ are namespace packages (no __init__.py)
    assert any(fnmatch.fnmatch("robocoder.audit.arm_reach", pat) for pat in find["include"])
    data = cfg["package-data"]["*"]
    assert "*.toml" in data  # audit.toml; the .py files ship as modules of the namespace packages


@pytest.mark.skipif(not os.environ.get("ROBOCODER_TEST_WHEEL"), reason="set ROBOCODER_TEST_WHEEL=1 to build a wheel")
def test_built_wheel_contains_audit_files(tmp_path):
    subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "-w", str(tmp_path), str(ROOT)], check=True,
                   capture_output=True)
    names = set(zipfile.ZipFile(next(tmp_path.glob("*.whl"))).namelist())
    for d in AUDIT.iterdir():
        if d.is_dir() and d.name != "__pycache__":
            for f in FILES:
                assert f"robocoder/audit/{d.name}/{f}" in names
