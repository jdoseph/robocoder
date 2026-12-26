"""Registry hardening: symlinked ancestors, check-then-use swaps, concurrent registration."""

from __future__ import annotations

import json
import multiprocessing as mp
import os
from pathlib import Path

import pytest

from robocoder import customtasks
from robocoder.customtasks import CustomTaskError, load_registered, register_spec
from robocoder.spec import CustomTaskSpec

SPEC = CustomTaskSpec.from_json(json.dumps({"rig": "arm_reach", "goal": "reach", "target": [0.4, 0.0, 0.5], "tolerance": 0.04, "time_limit": 6.0}))


def test_symlinked_grandparent_refused(tmp_path):
    real = tmp_path / "real"
    (real / "results").mkdir(parents=True)
    (tmp_path / "link").symlink_to(real)
    with pytest.raises(CustomTaskError, match="symlink"):
        register_spec(SPEC, tmp_path / "link" / "results" / "custom_specs")
    assert not (real / "results" / "custom_specs").exists()


def test_symlinked_ancestor_refused_on_load(tmp_path):
    reg = tmp_path / "a" / "b" / "reg"
    _, p = register_spec(SPEC, reg)
    (tmp_path / "x").symlink_to(tmp_path / "a")
    with pytest.raises(CustomTaskError, match="symlink"):
        load_registered(p.stem, tmp_path / "x" / "b" / "reg")


def test_symlinked_registry_dir_refused(tmp_path):
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "reg").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(CustomTaskError, match="symlink"):
        register_spec(SPEC, tmp_path / "reg")
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_entry_symlink_refused_and_not_followed(tmp_path):
    reg = tmp_path / "reg"
    _, p = register_spec(SPEC, reg)
    victim = tmp_path / "victim.json"
    victim.write_text("keep")
    p.unlink()
    p.symlink_to(victim)
    with pytest.raises(CustomTaskError, match="symlink"):
        register_spec(SPEC, reg)
    assert victim.read_text() == "keep"


def test_swap_after_check_is_not_followed(tmp_path, monkeypatch):
    """Swap the registry dir for a symlink right after it is opened: writes still land in the opened directory."""
    reg = tmp_path / "reg"
    reg.mkdir()
    evil = tmp_path / "evil"
    evil.mkdir()
    orig = customtasks._open_registry_dir

    def swapping(r, *, create):
        fd = orig(r, create=create)
        reg.rename(tmp_path / "moved")
        reg.symlink_to(evil)
        return fd

    monkeypatch.setattr(customtasks, "_open_registry_dir", swapping)
    register_spec(SPEC, reg)
    assert list(evil.iterdir()) == []
    assert any(f.suffix == ".json" for f in (tmp_path / "moved").iterdir())


def _reg(args):
    reg, = args
    _, p = register_spec(SPEC, Path(reg))
    return p.name


def test_concurrent_registration_same_spec(tmp_path):
    reg = tmp_path / "reg"
    with mp.get_context("fork").Pool(8) as pool:
        names = pool.map(_reg, [(str(reg),)] * 32)
    assert len(set(names)) == 1
    files = sorted(os.listdir(reg))
    assert files == [names[0]]  # no stray temp files
    assert (reg / names[0]).read_text() == SPEC.to_json()
    load_registered(names[0][:-5], reg)


def test_concurrent_registration_against_tamper(tmp_path):
    reg = tmp_path / "reg"
    _, p = register_spec(SPEC, reg)
    p.write_text("garbage")
    with mp.get_context("fork").Pool(4) as pool:
        pool.map(_reg, [(str(reg),)] * 12)
    assert p.read_text() == SPEC.to_json()


def test_directory_at_entry_path_is_a_clean_error(tmp_path):
    from robocoder.customtasks import custom_name

    reg = tmp_path / "reg"
    reg.mkdir()
    (reg / f"{custom_name(SPEC)}.json").mkdir()
    with pytest.raises(CustomTaskError):
        register_spec(SPEC, reg)


@pytest.mark.parametrize("kind, what", [("file", "a regular file"), ("fifo", "a FIFO")])
@pytest.mark.parametrize("below", ["", "custom_specs"])
def test_a_registry_path_that_is_not_a_directory_is_named_as_what_it_is(tmp_path, kind, what, below):
    path = tmp_path / "reg"
    path.write_text("x") if kind == "file" else os.mkfifo(path)
    for create in (False, True):
        with pytest.raises(CustomTaskError) as exc:
            customtasks._open_registry_dir(path / below, create=create)
        assert str(exc.value) == f"{path}: registry directory (or an ancestor) is {what}, not a directory"
