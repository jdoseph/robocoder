"""Tests for install guards: Python >=3.12 check, platform-aware MUJOCO_GL default, and Quickstart docs."""

from __future__ import annotations

import ast
import importlib
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet
from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parent.parent


def _quickstart_section() -> str:
    text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    m = re.search(r"^## Quickstart\s*\n(.*?)(?=^## |\Z)", text, flags=re.MULTILINE | re.DOTALL)
    assert m, "README.md must have a ## Quickstart section"
    return m.group(1)


def _run_cold_import(code: str, *, env_overrides: dict[str, str | None]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)
    for k, v in env_overrides.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
        timeout=30,
    )


@pytest.mark.parametrize("platform", ["linux", "linux2"])
def test_linux_defaults_mujoco_gl_to_egl(monkeypatch, platform):
    import robocoder

    monkeypatch.delenv("MUJOCO_GL", raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    importlib.reload(robocoder)
    assert os.environ.get("MUJOCO_GL") == "egl"


def test_darwin_defaults_mujoco_gl_to_cgl(monkeypatch):
    import robocoder

    monkeypatch.delenv("MUJOCO_GL", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    importlib.reload(robocoder)
    assert os.environ.get("MUJOCO_GL") == "cgl"


@pytest.mark.parametrize("platform", ["win32", "cygwin", "freebsd14"])
def test_other_platforms_do_not_default_mujoco_gl_to_egl(monkeypatch, platform):
    import robocoder

    monkeypatch.delenv("MUJOCO_GL", raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    importlib.reload(robocoder)
    assert "MUJOCO_GL" not in os.environ


@pytest.mark.parametrize(
    ("platform", "blank", "expected"),
    [
        ("linux", "", "egl"),
        ("linux", "   ", "egl"),
        ("darwin", "", "cgl"),
        ("darwin", "\t ", "cgl"),
    ],
)
def test_empty_or_whitespace_mujoco_gl_uses_platform_default(monkeypatch, platform, blank, expected):
    import robocoder

    monkeypatch.setenv("MUJOCO_GL", blank)
    monkeypatch.setattr(sys, "platform", platform)
    importlib.reload(robocoder)
    assert os.environ.get("MUJOCO_GL") == expected


def test_empty_mujoco_gl_on_other_platform_not_forced_to_egl(monkeypatch):
    import robocoder

    monkeypatch.setenv("MUJOCO_GL", "")
    monkeypatch.setattr(sys, "platform", "win32")
    importlib.reload(robocoder)
    assert os.environ.get("MUJOCO_GL") == ""


@pytest.mark.parametrize(
    ("platform", "preset"),
    [
        ("linux", "osmesa"),
        ("linux", "glfw"),
        ("linux", "disable"),
        ("linux", "0"),
        ("darwin", "glfw"),
        ("darwin", "cgl"),
        ("darwin", "disable"),
        ("win32", "wgl"),
    ],
)
def test_user_set_mujoco_gl_is_never_overridden(monkeypatch, platform, preset):
    import robocoder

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
    import robocoder

    monkeypatch.delenv("MUJOCO_GL", raising=False)
    monkeypatch.setattr(sys, "version_info", fake_version)
    with pytest.raises(RuntimeError) as exc_info:
        importlib.reload(robocoder)
    msg = str(exc_info.value)
    assert "3.12" in msg
    assert f"{fake_version[0]}.{fake_version[1]}.{fake_version[2]}" in msg
    assert "MUJOCO_GL" not in os.environ


def test_python_older_than_3_12_does_not_alter_preset_mujoco_gl(monkeypatch):
    import robocoder

    monkeypatch.setenv("MUJOCO_GL", "osmesa")
    monkeypatch.setattr(sys, "version_info", (3, 11, 5, "final", 0))
    with pytest.raises(RuntimeError, match=r"3\.12"):
        importlib.reload(robocoder)
    assert os.environ["MUJOCO_GL"] == "osmesa"


@pytest.mark.parametrize(
    "fake_version",
    [
        (3, 12, 0, "final", 0),
        (3, 13, 5, "final", 0),
    ],
)
def test_python_3_12_or_newer_imports_cleanly(monkeypatch, fake_version):
    import robocoder

    monkeypatch.delenv("MUJOCO_GL", raising=False)
    monkeypatch.setattr(sys, "version_info", fake_version)
    monkeypatch.setattr(sys, "platform", "linux")
    importlib.reload(robocoder)
    assert os.environ.get("MUJOCO_GL") == "egl"
    assert robocoder.__version__ == "0.1.0"


def test_cold_subprocess_import_sets_default_and_preserves_override():
    proc = _run_cold_import(
        "import os, robocoder; print(os.environ.get('MUJOCO_GL'), robocoder.__version__)",
        env_overrides={"MUJOCO_GL": None},
    )
    assert proc.returncode == 0, proc.stderr
    expected = "egl" if sys.platform.startswith("linux") else ("cgl" if sys.platform == "darwin" else "None")
    assert proc.stdout.strip() == f"{expected} 0.1.0"

    proc_override = _run_cold_import(
        "import os, robocoder; print(os.environ.get('MUJOCO_GL'))",
        env_overrides={"MUJOCO_GL": "osmesa"},
    )
    assert proc_override.returncode == 0, proc_override.stderr
    assert proc_override.stdout.strip() == "osmesa"

    proc_blank = _run_cold_import(
        "import os, robocoder; print(os.environ.get('MUJOCO_GL'))",
        env_overrides={"MUJOCO_GL": "   "},
    )
    assert proc_blank.returncode == 0, proc_blank.stderr
    if sys.platform.startswith("linux"):
        assert proc_blank.stdout.strip() == "egl"
    elif sys.platform == "darwin":
        assert proc_blank.stdout.strip() == "cgl"


def test_cold_subprocess_import_rejects_old_python_and_simulates_darwin():
    proc_old = _run_cold_import(
        "import os, sys; sys.version_info = (3, 11, 9, 'final', 0); import robocoder",
        env_overrides={"MUJOCO_GL": None},
    )
    assert proc_old.returncode != 0
    assert "RuntimeError" in proc_old.stderr
    assert "3.12" in proc_old.stderr
    assert "3.11.9" in proc_old.stderr

    proc_darwin = _run_cold_import(
        "import os, sys; sys.platform = 'darwin'; import robocoder; print(os.environ.get('MUJOCO_GL'), robocoder.__version__)",
        env_overrides={"MUJOCO_GL": None},
    )
    assert proc_darwin.returncode == 0, proc_darwin.stderr
    assert proc_darwin.stdout.strip() == "cgl 0.1.0"


def test_init_namespace_is_clean():
    proc = _run_cold_import(
        "import robocoder; print(','.join(sorted(k for k in dir(robocoder) if not k.startswith('_'))))",
        env_overrides={"MUJOCO_GL": None},
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == ""


def test_init_parses_under_older_python_syntax_without_runtime_annotations():
    src = (REPO_ROOT / "robocoder" / "__init__.py").read_text(encoding="utf-8")
    tree = ast.parse(src, feature_version=(3, 8))
    # Must not import heavy/third-party modules before the version guard can run,
    # and must avoid annotations (which could use Python 3.9/3.10+ runtime types).
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
        elif isinstance(node, ast.AnnAssign):
            raise AssertionError("robocoder/__init__.py must not use variable annotations")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert node.returns is None, "robocoder/__init__.py must not use return annotations"
            for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                assert arg.annotation is None, "robocoder/__init__.py must not use argument annotations"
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
    assert re.search(r"`MUJOCO_GL=egl`\s+on\s+Linux", qs), "Quickstart must pair MUJOCO_GL=egl with Linux"
    assert re.search(r"`MUJOCO_GL=cgl`\s+on\s+macOS", qs), "Quickstart must pair MUJOCO_GL=cgl with macOS"
    assert "conda" in qs.lower()
    # Ensure conda note does not tell the user to deactivate after activating the new 3.12 env.
    act_idx = qs.find("conda activate")
    deact_idx = qs.find("conda deactivate")
    if act_idx != -1 and deact_idx != -1:
        assert deact_idx < act_idx, "conda deactivate should appear as the alternative before conda activate"
