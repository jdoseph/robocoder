from __future__ import annotations

import json
from pathlib import Path

import pytest

from robocoder.cli import main


def test_parse_lock_valid_comments_blanks_and_inline_comments(tmp_path: Path):
    from robocoder.envlock import parse_lock

    lock = tmp_path / "requirements.lock"
    lock.write_text(
        "# header comment\n"
        "\n"
        "   # indented comment\n"
        "mujoco==4.1.0\n"
        "ImageIO == 2.38.2  # inline comment\n"
        "my_pkg==1.2.3\n"
        "other-pkg==0.9.1+local\n"
    )
    assert parse_lock(lock) == [
        ("mujoco", "4.1.0"),
        ("ImageIO", "2.38.2"),
        ("my_pkg", "1.2.3"),
        ("other-pkg", "0.9.1+local"),
    ]


@pytest.mark.parametrize(
    "bad_line",
    [
        "numpy>=2.5.5",
        "numpy~=2.5",
        "numpy!=2.0",
        "numpy",
        "==1.0.0",
        "numpy==",
        "-r other.txt",
        "-e .",
        "not a valid line",
        "other_pkg==foobar",
        "numpy==---",
        "numpy==...",
        "numpy==!+-",
        "numpy==1.2.",
        "numpy==.1.2",
        "numpy==1.2+",
        "numpy==1.2++a",
        "other_pkg==4.1.0#bad",
        "other_pkg==4.1.0#egg=foo",
        "imageio[]==2.38.2",
        "imageio[ffmpeg,]==2.38.2",
    ],
)
def test_parse_lock_rejects_unparsable_lines(tmp_path: Path, bad_line: str):
    from robocoder.envlock import LockFileError, parse_lock

    lock = tmp_path / "bad.lock"
    lock.write_text(f"mujoco==4.1.0\n{bad_line}\n")
    with pytest.raises(LockFileError):
        parse_lock(lock)


def test_parse_lock_accepts_pep440_versions_and_extras(tmp_path: Path):
    from robocoder.envlock import parse_lock

    lock = tmp_path / "pep440.lock"
    lock.write_text(
        "imageio[ffmpeg]==2.38.2\n"
        "multi-extra[foo, bar_1]==1!2.0.post1.dev0+local.1\n"
        "pre_pkg==1.2.3a1\n"
        "v_pkg==v1.0.0\n"
        "post_dash==1.0-1\n"
    )
    assert parse_lock(lock) == [
        ("imageio", "2.38.2"),
        ("multi-extra", "1!2.0.post1.dev0+local.1"),
        ("pre_pkg", "1.2.3a1"),
        ("v_pkg", "v1.0.0"),
        ("post_dash", "1.0-1"),
    ]


def test_parse_lock_rejects_duplicate_with_extras(tmp_path: Path):
    from robocoder.envlock import LockFileError, parse_lock

    lock = tmp_path / "dup_extra.lock"
    lock.write_text("imageio==2.38.2\nimageio[ffmpeg]==2.38.2\n")
    with pytest.raises(LockFileError, match="duplicate"):
        parse_lock(lock)


def test_parse_lock_rejects_environment_markers_with_clear_error(tmp_path: Path, capsys):
    from robocoder.envlock import LockFileError, parse_lock

    lock = tmp_path / "marker.lock"
    lock.write_text('colorama==0.4.6 ; sys_platform == "win32"\n')
    with pytest.raises(LockFileError, match="(?i)marker"):
        parse_lock(lock)
    assert main(["env-check", "--lock", str(lock)]) == 2
    assert "marker" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("content", ["", "   \n\t\n", "# only comments\n  # another comment\n"])
def test_parse_lock_rejects_empty_or_comment_only_lock(tmp_path: Path, content: str, capsys):
    from robocoder.envlock import LockFileError, parse_lock

    lock = tmp_path / "empty.lock"
    lock.write_text(content)
    with pytest.raises(LockFileError, match="(?i)no package pins"):
        parse_lock(lock)
    assert main(["env-check", "--lock", str(lock)]) == 2
    assert "no package pins" in capsys.readouterr().err.lower()


def test_cli_env_check_invalid_version_and_unspaced_comment_exit_2(tmp_path: Path, capsys):
    for content in ("mujoco==foobar\n", "mujoco==4.1.0#bad\n"):
        lock = tmp_path / "invalid.lock"
        lock.write_text(content)
        assert main(["env-check", "--lock", str(lock)]) == 2
        err = capsys.readouterr().err
        assert "invalid.lock" in err or "line 1" in err


def test_parse_lock_rejects_duplicate_normalized_names(tmp_path: Path):
    from robocoder.envlock import LockFileError, parse_lock

    lock = tmp_path / "dup.lock"
    lock.write_text("my_pkg==1.0.0\nMy-Pkg==2.0.0\n")
    with pytest.raises(LockFileError, match="duplicate"):
        parse_lock(lock)

    dot_lock = tmp_path / "dup_dot.lock"
    dot_lock.write_text("a.b==1.0.0\na-b==2.0.0\n")
    with pytest.raises(LockFileError, match="duplicate"):
        parse_lock(dot_lock)


def test_installed_versions_preserves_sys_path_precedence(monkeypatch):
    import importlib.metadata
    from robocoder.envlock import installed_versions

    class FakeDist:
        def __init__(self, name: str, version: str):
            self.metadata = {"Name": name}
            self.name = name
            self.version = version

    monkeypatch.setattr(
        importlib.metadata,
        "distributions",
        lambda: [FakeDist("My_Pkg", "2.0.0"), FakeDist("my-pkg", "1.0.0"), FakeDist("a.b", "3.0.0")],
    )
    versions = installed_versions()
    assert versions["my-pkg"] == "2.0.0"
    assert versions["a-b"] == "3.0.0"


def test_compare_lock_preserves_first_installed_precedence():
    from robocoder.envlock import compare_lock

    results = compare_lock(
        [("my-pkg", "2.0.0"), ("a.b", "1.0.0")],
        installed={"My_Pkg": "2.0.0", "my-pkg": "1.0.0", "a-b": "1.0.0"},
        tracked=(),
    )
    assert [(r.package, r.installed, r.status) for r in results] == [
        ("my-pkg", "2.0.0", "ok"),
        ("a.b", "1.0.0", "ok"),
    ]


def test_compare_lock_statuses_and_name_normalization():
    from robocoder.envlock import compare_lock

    locked = [
        ("ImageIO", "2.38.2"),
        ("my_pkg", "1.0.0"),
        ("missing-pkg", "3.0.0"),
    ]
    installed = {
        "imageio": "2.38.2",
        "My-Pkg": "1.1.0",
        "pillow": "13.0.0",  # core package installed but not in lock -> unlocked
    }
    results = compare_lock(locked, installed=installed)
    by_pkg = {r.package: r for r in results}

    assert by_pkg["ImageIO"].to_dict() == {
        "package": "ImageIO",
        "locked": "2.38.2",
        "installed": "2.38.2",
        "status": "ok",
    }
    assert by_pkg["my_pkg"].to_dict() == {
        "package": "my_pkg",
        "locked": "1.0.0",
        "installed": "1.1.0",
        "status": "mismatch",
    }
    assert by_pkg["missing-pkg"].to_dict() == {
        "package": "missing-pkg",
        "locked": "3.0.0",
        "installed": None,
        "status": "missing",
    }
    assert by_pkg["pillow"].to_dict() == {
        "package": "pillow",
        "locked": None,
        "installed": "13.0.0",
        "status": "unlocked",
    }


def test_compare_lock_include_unlocked():
    from robocoder.envlock import compare_lock

    results = compare_lock(
        [("alpha", "1.0")],
        installed={"alpha": "1.0", "extra_tool": "2.0"},
        tracked=(),
        include_unlocked=True,
    )
    assert [r.to_dict() for r in results] == [
        {"package": "alpha", "locked": "1.0", "installed": "1.0", "status": "ok"},
        {"package": "extra_tool", "locked": None, "installed": "2.0", "status": "unlocked"},
    ]


def test_cli_env_check_ok_table_and_json(tmp_path: Path, monkeypatch, capsys):
    import robocoder.envlock as envlock

    lock = tmp_path / "req.lock"
    lock.write_text("my_pkg==1.0.0\nOther-Pkg==2.3.4\n")
    monkeypatch.setattr(envlock, "installed_versions", lambda: {"my-pkg": "1.0.0", "other-pkg": "2.3.4"})

    assert main(["env-check", "--lock", str(lock)]) == 0
    out = capsys.readouterr().out
    assert "my_pkg" in out and "1.0.0" in out and "ok" in out

    assert main(["env-check", "--lock", str(lock), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data == [
        {"package": "my_pkg", "locked": "1.0.0", "installed": "1.0.0", "status": "ok"},
        {"package": "Other-Pkg", "locked": "2.3.4", "installed": "2.3.4", "status": "ok"},
    ]


def test_cli_env_check_mismatch_and_missing_exit_1(tmp_path: Path, monkeypatch, capsys):
    import robocoder.envlock as envlock

    lock = tmp_path / "req.lock"
    lock.write_text("pkg_a==1.0.0\npkg_b==2.0.0\n")

    monkeypatch.setattr(envlock, "installed_versions", lambda: {"pkg-a": "9.9.9", "pkg-b": "2.0.0"})
    assert main(["env-check", "--lock", str(lock), "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert {r["package"]: r["status"] for r in data} == {"pkg_a": "mismatch", "pkg_b": "ok"}

    monkeypatch.setattr(envlock, "installed_versions", lambda: {"pkg-a": "1.0.0"})
    assert main(["env-check", "--lock", str(lock), "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert {r["package"]: r["status"] for r in data} == {"pkg_a": "ok", "pkg_b": "missing"}


def test_cli_env_check_unlocked_core_exits_1(tmp_path: Path, monkeypatch, capsys):
    import robocoder.envlock as envlock

    lock = tmp_path / "req.lock"
    lock.write_text("mujoco==4.1.0\n")
    monkeypatch.setattr(envlock, "installed_versions", lambda: {"mujoco": "4.1.0", "pillow": "13.0.0"})

    assert main(["env-check", "--lock", str(lock), "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert {r["package"]: r["status"] for r in data} == {"mujoco": "ok", "pillow": "unlocked"}


def test_cli_env_check_missing_and_unparsable_lock_exit_2(tmp_path: Path, capsys):
    assert main(["env-check", "--lock", str(tmp_path / "missing.lock")]) == 2
    err = capsys.readouterr().err
    assert "not found" in err.lower() or "missing" in err.lower()

    bad = tmp_path / "bad.lock"
    bad.write_text("numpy>=2.0\n")
    assert main(["env-check", "--lock", str(bad)]) == 2
    err = capsys.readouterr().err
    assert "bad.lock" in err or "line 1" in err

    lock_dir = tmp_path / "dir.lock"
    lock_dir.mkdir()
    assert main(["env-check", "--lock", str(lock_dir)]) == 2
    err = capsys.readouterr().err
    assert "not a regular file" in err.lower()


def test_default_lock_path_and_cli_without_lock_flag(tmp_path: Path, monkeypatch, capsys):
    import robocoder.envlock as envlock

    # 1. CWD has requirements.lock -> prefers cwd lock
    monkeypatch.chdir(tmp_path)
    cwd_lock = tmp_path / "requirements.lock"
    cwd_lock.write_text("custom_pkg==1.2.3\n")
    assert envlock.default_lock_path() == Path("requirements.lock")
    monkeypatch.setattr(envlock, "installed_versions", lambda: {"custom-pkg": "1.2.3"})
    assert main(["env-check", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == [
        {"package": "custom_pkg", "locked": "1.2.3", "installed": "1.2.3", "status": "ok"}
    ]

    # 2. CWD has a directory named requirements.lock -> returns cwd path (fails with exit 2, does not fall back)
    cwd_lock.unlink()
    cwd_lock.mkdir()
    assert envlock.default_lock_path() == Path("requirements.lock")
    assert main(["env-check"]) == 2
    assert "not a regular file" in capsys.readouterr().err.lower()

    # 3. CWD has no requirements.lock -> falls back to repo root lock
    cwd_lock.rmdir()
    repo_lock = Path(envlock.__file__).resolve().parent.parent / "requirements.lock"
    assert envlock.default_lock_path() == repo_lock


def test_repo_requirements_lock_matches_current_venv(capsys):
    from robocoder.envlock import CORE_PACKAGES, check_lock, normalize_name

    repo_root = Path(__file__).resolve().parent.parent
    lock_path = repo_root / "requirements.lock"
    assert lock_path.is_file(), "requirements.lock missing at repo root"

    entries = check_lock(lock_path)
    by_norm = {normalize_name(e.package): e for e in entries}
    for pkg in CORE_PACKAGES:
        assert pkg in by_norm and by_norm[pkg].locked is not None, f"{pkg} not pinned in requirements.lock"
    assert entries
    assert all(e.status == "ok" for e in entries), [e.to_dict() for e in entries if e.status != "ok"]

    assert main(["env-check", "--lock", str(lock_path), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert all(r["status"] == "ok" for r in data)


def test_pyproject_lower_bounds_consistent_with_lock():
    import re
    import tomllib
    from packaging.version import Version
    from robocoder.envlock import CORE_PACKAGES, normalize_name, parse_lock

    repo_root = Path(__file__).resolve().parent.parent
    locked = {normalize_name(pkg): ver for pkg, ver in parse_lock(repo_root / "requirements.lock")}
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    deps = pyproject["project"]["dependencies"]

    parsed_bounds: dict[str, str] = {}
    for dep in deps:
        assert "==" not in dep, f"pyproject.toml should keep loose ranges, not exact pin: {dep}"
        m = re.match(r"^([A-Za-z0-9._-]+)\s*>=\s*([A-Za-z0-9._!+-]+)$", dep.strip())
        assert m, f"expected lower bound >= on {dep!r}"
        parsed_bounds[normalize_name(m.group(1))] = m.group(2)

    for pkg in CORE_PACKAGES:
        assert pkg in parsed_bounds, f"{pkg} missing from pyproject.toml dependencies"
    for pkg, min_ver in parsed_bounds.items():
        assert pkg in locked, f"{pkg} in pyproject.toml is missing from requirements.lock"
        assert Version(locked[pkg]) >= Version(min_ver), f"{pkg}: locked {locked[pkg]} < pyproject >={min_ver}"


def test_ci_workflow_installs_from_requirements_lock():
    repo_root = Path(__file__).resolve().parent.parent
    ci_text = (repo_root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    idx_lock = ci_text.find("pip install -r requirements.lock")
    idx_editable = ci_text.find("pip install -e . --no-deps")
    idx_pytest = ci_text.find("pip install -c requirements.lock pytest")
    idx_check = ci_text.find("pip check")
    idx_env_check = ci_text.find("robocoder env-check")
    assert idx_lock != -1, "CI must install -r requirements.lock"
    assert idx_editable != -1 and idx_lock < idx_editable, "CI must install requirements.lock before -e . --no-deps"
    assert idx_pytest != -1 and idx_editable < idx_pytest, "CI must constrain pytest install with -c requirements.lock"
    assert idx_check != -1 and idx_pytest < idx_check, "CI must run pip check"
    assert idx_env_check != -1 and idx_check < idx_env_check, "CI must run robocoder env-check"


def test_requirements_lock_regen_header_strips_direct_url():
    repo_root = Path(__file__).resolve().parent.parent
    header = (repo_root / "requirements.lock").read_text(encoding="utf-8")
    assert "grep -v '^robocoder=='" not in header
    assert "robocoder(==| @)" in header or "pip install -e ." in header


def test_pyproject_requires_python_agrees_with_lock_and_ci():
    import importlib.metadata
    import re
    import tomllib
    from packaging.specifiers import SpecifierSet
    from packaging.version import Version
    from robocoder.envlock import normalize_name, parse_lock

    repo_root = Path(__file__).resolve().parent.parent
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    req_py = pyproject["project"]["requires-python"]
    m = re.match(r"^>=\s*([0-9]+(?:\.[0-9]+)*)$", req_py.strip())
    assert m, f"expected >=X.Y requires-python in pyproject.toml, got {req_py!r}"
    min_py = Version(m.group(1))
    proj_spec = SpecifierSet(req_py)

    for pkg, _ver in parse_lock(repo_root / "requirements.lock"):
        dist = importlib.metadata.distribution(normalize_name(pkg))
        pkg_req = dist.metadata.get("Requires-Python")
        if pkg_req:
            assert min_py in SpecifierSet(pkg_req), (
                f"locked {pkg} requires Python {pkg_req!r}, incompatible with pyproject.toml "
                f"requires-python={req_py!r} (fails on Python {min_py})"
            )

    for clf in pyproject["project"].get("classifiers", []):
        cm = re.match(r"^Programming Language :: Python :: ([0-9]+\.[0-9]+)$", clf)
        if cm:
            assert Version(cm.group(1)) in proj_spec, f"classifier {clf!r} conflicts with {req_py!r}"

    ci_text = (repo_root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    ci_versions = re.search(r"python-version:\s*\[([^\]]+)\]", ci_text)
    assert ci_versions, "python-version matrix not found in .github/workflows/ci.yml"
    versions = [Version(v.strip().strip("\"'")) for v in ci_versions.group(1).split(",")]
    assert versions, "empty python-version matrix"
    for v in versions:
        assert v in proj_spec
    # every Python the project classifies as supported is exercised in CI
    for clf in pyproject["project"].get("classifiers", []):
        cm = re.match(r"^Programming Language :: Python :: ([0-9]+\.[0-9]+)$", clf)
        if cm:
            assert Version(cm.group(1)) in versions, f"{clf!r} is classified but not in the CI matrix"


def test_core_package_missing_from_lock_fails():
    from robocoder.envlock import all_locked_ok, compare_lock

    res = compare_lock([("mujoco", "1.0")], {"mujoco": "1.0", "numpy": "2.0"})
    assert {e.package: e.status for e in res} == {"mujoco": "ok", "numpy": "unlocked"}
    assert not all_locked_ok(res)


def test_extra_unlocked_does_not_fail():
    from robocoder.envlock import all_locked_ok, compare_lock

    res = compare_lock([("mujoco", "1.0")], {"mujoco": "1.0", "zzz": "2.0"}, include_unlocked=True)
    assert any(e.package == "zzz" and e.status == "unlocked" for e in res)
    assert all_locked_ok(res)


def test_cli_core_package_missing_from_lock_exit_1(tmp_path: Path, monkeypatch, capsys):
    import robocoder.envlock as envlock

    lock = tmp_path / "req.lock"
    lock.write_text("mujoco==4.1.0\n")
    monkeypatch.setattr(envlock, "installed_versions", lambda: {"mujoco": "4.1.0", "numpy": "2.5.5"})
    assert main(["env-check", "--lock", str(lock)]) == 1
    out = capsys.readouterr().out
    assert "numpy" in out and "missing from the lock" in out


def test_version_equivalence_compare():
    from robocoder.envlock import compare_lock

    res = compare_lock(
        [("pillow", "v13.0.0"), ("numpy", "2.5.5.0"), ("mujoco", "1.0")],
        {"pillow": "13.0.0", "numpy": "2.5.5", "mujoco": "1.1"},
    )
    assert {e.package: e.status for e in res} == {"pillow": "ok", "numpy": "ok", "mujoco": "mismatch"}


def test_version_compare_falls_back_without_packaging(monkeypatch):
    import builtins

    from robocoder.envlock import compare_lock

    real = builtins.__import__

    def fake(name, *a, **k):
        if name.startswith("packaging"):
            raise ImportError(name)
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    res = compare_lock([("a", "1.0"), ("b", "1.0.0")], {"a": "1.0", "b": "1.0"})
    assert {e.package: e.status for e in res} == {"a": "ok", "b": "mismatch"}
