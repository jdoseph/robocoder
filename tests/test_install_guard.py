"""Tests for install guards: Python >=3.12 check, platform-aware MUJOCO_GL default, and Quickstart docs."""

from __future__ import annotations

import ast
import importlib
import os
import re
import sys
import tomllib
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet
from packaging.version import Version

import robocoder

REPO_ROOT = Path(__file__).resolve().parent.parent


def _quickstart_section() -> str:
    text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    m = re.search(r"^## Quickstart\s*\n(.*?)(?=^## |\Z)", text, flags=re.MULTILINE | re.DOTALL)
    assert m, "README.md must have a ## Quickstart section"
    return m.group(1)


def test_linux_defaults_mujoco_gl_to_egl(monkeypatch):
    monkeypatch.delenv("MUJOCO_GL", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    importlib.reload(robocoder)
    assert os.environ.get("MUJOCO_GL") == "egl"


def test_darwin_defaults_mujoco_gl_to_cgl(monkeypatch):
    monkeypatch.delenv("MUJOCO_GL", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    importlib.reload(robocoder)
    assert os.environ.get("MUJOCO_GL") == "cgl"


@pytest.mark.parametrize("platform", ["win32", "cygwin", "freebsd14"])
def test_other_platforms_do_not_default_mujoco_gl_to_egl(monkeypatch, platform):
    monkeypatch.delenv("MUJOCO_GL", raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    importlib.reload(robocoder)
    assert "MUJOCO_GL" not in os.environ


@pytest.mark.parametrize(
    ("platform", "preset"),
    [
        ("linux", "osmesa"),
        ("linux", "glfw"),
        ("linux", "disable"),
        ("linux", ""),
        ("darwin", "glfw"),
        ("darwin", "cgl"),
        ("darwin", "disable"),
        ("darwin", ""),
        ("win32", "wgl"),
    ],
)
def test_user_set_mujoco_gl_is_never_overridden(monkeypatch, platform, preset):
    monkeypatch.setenv("MUJOCO_GL", preset)
    monkeypatch.setattr(sys, "platform", platform)
    importlib.reload(robocoder)
    assert os.environ["MUJOCO_GL"] == preset


@pytest.mark.parametrize(
    "fake_version",
    [
        (3, 11, 9, "final", 0),
        (3, 11, 0, "final", 0),
        (3, 10, 14, "final", 0),
        (3, 9, 18, "final", 0),
    ],
)
def test_python_older_than_3_12_fails_fast_and_clearly(monkeypatch, fake_version):
    monkeypatch.delenv("MUJOCO_GL", raising=False)
    monkeypatch.setattr(sys, "version_info", fake_version)
    with pytest.raises(RuntimeError) as exc_info:
        importlib.reload(robocoder)
    msg = str(exc_info.value)
    assert "3.12" in msg
    assert f"{fake_version[0]}.{fake_version[1]}" in msg
    assert "MUJOCO_GL" not in os.environ


@pytest.mark.parametrize(
    "fake_version",
    [
        (3, 12, 0, "final", 0),
        (3, 13, 5, "final", 0),
    ],
)
def test_python_3_12_or_newer_imports_cleanly(monkeypatch, fake_version):
    monkeypatch.delenv("MUJOCO_GL", raising=False)
    monkeypatch.setattr(sys, "version_info", fake_version)
    monkeypatch.setattr(sys, "platform", "linux")
    importlib.reload(robocoder)
    assert os.environ.get("MUJOCO_GL") == "egl"


def test_init_parses_under_older_python_syntax():
    src = (REPO_ROOT / "robocoder" / "__init__.py").read_text(encoding="utf-8")
    tree = ast.parse(src, feature_version=(3, 8))
    # Must not import heavy/third-party modules before the version guard can run.
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"os", "sys"}


def test_pyproject_requires_python_ge_3_12():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    req = pyproject["project"]["requires-python"]
    spec = SpecifierSet(req)
    assert Version("3.11.9") not in spec
    assert Version("3.10.0") not in spec
    assert Version("3.12.0") in spec
    assert Version("3.13.0") in spec


def test_readme_quickstart_install_guard_guidance():
    qs = _quickstart_section()
    assert "python3.12 -m venv .venv" in qs
    upgrade_idx = qs.find("pip install --upgrade pip")
    lock_idx = qs.find("pip install -r requirements.lock")
    assert upgrade_idx != -1, "Quickstart must upgrade pip before installing requirements.lock"
    assert lock_idx != -1 and upgrade_idx < lock_idx
    assert "Rendering uses EGL" not in qs
    assert "egl" in qs.lower() and "linux" in qs.lower()
    assert "cgl" in qs.lower() and "macos" in qs.lower()
    assert "conda" in qs.lower()
