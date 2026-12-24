"""TG7: preview renderer and bounded LRU cache (docs/TASKGEN.md). Built-in and synthetic robots, no network."""

from __future__ import annotations

import gc
import tempfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from robocoder import specpreview as pv
from robocoder.spec import GATE_SEEDS, SpecError
from test_spec_menagerie import X2, drone_xml, load, robots  # noqa: F401  (robots: autouse synthetic Menagerie)

ARM = {"rig": "arm_reach", "goal": "reach", "target": [0.5, 0.0, 0.3], "tolerance": 0.03, "time_limit": 5.0}


@pytest.fixture(autouse=True)
def temp_root(tmp_path, monkeypatch) -> Path:
    """Every temp dir of the test lands here, so a leaked preview dir is visible."""
    root = tmp_path / "tmp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


@pytest.fixture
def cache():
    c = pv.PreviewCache()
    yield c
    c.clear()


def preview_dirs(root: Path) -> list[Path]:
    return sorted(root.glob("robocoder_preview_*"))


def gif_frames(path: Path) -> tuple[list[np.ndarray], float]:
    frames, ms = [], 0
    with Image.open(path) as gif:
        for i in range(gif.n_frames):
            gif.seek(i)
            frames.append(np.asarray(gif.convert("RGB")).astype(int))
            ms += gif.info["duration"]
    return frames, ms / 1000


# ---- rendering ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("raw", [ARM, X2], ids=["built-in", "menagerie"])
def test_preview_has_still_gif_sheet_and_gate_count(raw, cache):
    p = pv.render_preview(load(raw), cache)
    assert {f.name for f in p.dir.iterdir()} == {"still.png", "do_nothing.gif", "contact_sheet.png"}
    with Image.open(p.dir / "still.png") as still:
        assert still.format == "PNG" and still.size == (320, 240)
        assert np.asarray(still.convert("RGB")).std() > 5  # a scene, not a blank image
    frames, seconds = gif_frames(p.dir / "do_nothing.gif")
    assert seconds == pytest.approx(2.5, abs=0.15)  # plays in real time
    assert np.abs(frames[0] - frames[-1]).max() > 50  # the robot falls while nothing drives it
    assert sum(f.stat().st_size for f in p.dir.iterdir()) < 1_000_000
    assert p.gate == {"seeds": len(GATE_SEEDS), "passed_zero": 0}


def test_gif_is_not_longer_than_the_episode(cache):
    p = pv.render_preview(load(ARM, time_limit=1.0), cache)
    assert gif_frames(p.dir / "do_nothing.gif")[1] == pytest.approx(1.0, abs=0.15)


def test_preview_is_deterministic(cache):
    a, b = (pv.render_preview(load(ARM), cache) for _ in range(2))
    assert a.token != b.token
    for name in pv.FILES:
        assert (a.dir / name).read_bytes() == (b.dir / name).read_bytes()


# ---- rejections leave nothing behind --------------------------------------------------------------------------------
@pytest.mark.parametrize("easy", [
    load(X2, check={"op": "reached", "subject": "base", "at": [0, 0, 0.3], "tol": 0.25}),
    load(ARM, check={"op": "any", "terms": [{"op": "reached", "subject": "ee", "at": "target", "tol": 0.03},
                                            {"op": "within_limit", "subject": "ee", "quantity": "speed", "max": 2.0}]}),
], ids=["menagerie", "built-in"])
def test_trivial_spec_is_rejected(easy, cache, temp_root):
    with pytest.raises(SpecError, match="trivially satisfied"):
        pv.render_preview(easy, cache)
    assert len(cache) == 0 and not preview_dirs(temp_root)


@pytest.mark.parametrize("gate", ["real", "already passed"])
def test_unstable_scene_is_rejected(robots, cache, temp_root, monkeypatch, gate):  # noqa: F811
    xml = drone_xml().replace('<option timestep=".01"/>', '<option timestep=".01" wind="1e9 0 0" density="1e9"/>')
    (robots / "skydio_x2" / "x2.xml").write_text(xml)
    if gate == "already passed":  # the renderer looks for itself, it does not lean on the gate
        monkeypatch.setattr(pv, "validate_gate", lambda spec: None)
    with pytest.raises(SpecError, match="unstable scene"):
        pv.render_preview(load(X2), cache)
    assert len(cache) == 0 and not preview_dirs(temp_root)


def test_nan_state_is_rejected(cache, temp_root, monkeypatch):
    step = pv.MujocoBackend.step

    def broken(self):
        step(self)
        self.data.qpos[0] = np.nan

    monkeypatch.setattr(pv, "validate_gate", lambda spec: None)
    monkeypatch.setattr(pv.MujocoBackend, "step", broken)
    with pytest.raises(SpecError, match="unstable scene"):
        pv.render_preview(load(ARM), cache)
    assert not preview_dirs(temp_root)


def test_render_failure_is_a_clean_error(cache, temp_root, monkeypatch):
    def no_gl(*_a, **_k):
        raise RuntimeError("no EGL display")

    monkeypatch.setattr(pv.render.mujoco, "Renderer", no_gl)
    with pytest.raises(pv.PreviewError, match="no EGL display"):
        pv.render_preview(load(ARM), cache)
    assert len(cache) == 0 and not preview_dirs(temp_root)


@pytest.mark.parametrize("slow", ["simulation", "drawing"])
def test_wall_time_is_bounded(cache, temp_root, monkeypatch, slow):
    """A fake clock that jumps an hour on the third simulation step, or on the third drawn frame."""
    clock, calls = [0.0], []
    owner, name = (pv.MujocoBackend, "step") if slow == "simulation" else (pv.render.mujoco.Renderer, "render")
    real = getattr(owner, name)

    def tick(self, *a, **k):
        calls.append(1)
        if len(calls) == 3:
            clock[0] += 3600
        return real(self, *a, **k)

    monkeypatch.setattr(pv, "validate_gate", lambda spec: None)
    monkeypatch.setattr(owner, name, tick)
    monkeypatch.setattr(pv, "_now", lambda: clock[0])
    with pytest.raises(pv.PreviewError, match="too slow"):
        pv.render_preview(load(ARM), cache)
    assert len(calls) == 3  # stopped at once
    assert len(cache) == 0 and not preview_dirs(temp_root)


# ---- cache ----------------------------------------------------------------------------------------------------------
def fill(cache: pv.PreviewCache, n: int) -> list[pv.Preview]:
    out = []
    for _ in range(n):
        d = Path(tempfile.mkdtemp(prefix="robocoder_preview_"))
        (d / "still.png").write_bytes(b"png")
        out.append(cache.add(d, {"seeds": 5, "passed_zero": 0}))
    return out


def test_eviction_deletes_the_least_recently_used_dir(temp_root):
    cache = pv.PreviewCache(max_items=2)
    a, b = fill(cache, 2)
    assert cache.read(a.token, "still.png") == b"png"  # a is now the most recent
    c, = fill(cache, 1)
    assert len(cache) == 2 and preview_dirs(temp_root) == sorted([a.dir, c.dir])
    assert cache.read(b.token, "still.png") is None
    cache.clear()
    assert len(cache) == 0 and not preview_dirs(temp_root)


def test_render_preview_evicts(temp_root):
    cache = pv.PreviewCache(max_items=1)
    first, second = (pv.render_preview(load(ARM, time_limit=1.0), cache) for _ in range(2))
    assert preview_dirs(temp_root) == [second.dir] and not first.dir.exists()


def test_default_cache_holds_16():
    assert pv.PreviewCache().max_items == pv.PREVIEWS.max_items == 16


def test_only_the_three_preview_files_are_served(cache):
    p, = fill(cache, 1)
    (p.dir / "secret.txt").write_text("x")
    for name in ("secret.txt", "../still.png", "", "STILL.PNG", str(p.dir / "still.png"), "do_nothing.gif"):
        assert cache.read(p.token, name) is None  # do_nothing.gif: allowed, but this dir has none
    assert cache.read("nope", "still.png") is None


def test_dropped_cache_cleans_up(temp_root):
    cache = pv.PreviewCache()
    fill(cache, 2)
    del cache
    gc.collect()
    assert not preview_dirs(temp_root)
