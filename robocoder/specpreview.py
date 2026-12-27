"""Preview of a custom task before anyone approves it (docs/TASKGEN.md, TG7).

render_preview() gates a spec, simulates the first seconds with nobody at the controls and draws three files into a temp
dir: still.png (the start), do_nothing.gif and contact_sheet.png. A PreviewCache owns those dirs and deletes the least
recently used one when it is full. Rendering uses process-wide EGL, so call render_preview() from one thread at a time.
"""

from __future__ import annotations

import secrets
import shutil
import tempfile
import threading
import time
import weakref
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator

import imageio.v3 as iio
import numpy as np

from robocoder import render
from robocoder.backend import MujocoBackend
from robocoder.spec import _BLOWN_UP, GATE_SEEDS, CustomTaskSpec, SpecError, compile_task, validate_gate

STILL, GIF, SHEET = FILES = ("still.png", "do_nothing.gif", "contact_sheet.png")
PREVIEW_S = 2.5  # simulated seconds, or the task's time limit if that is shorter
WALL_S = 60.0  # wall seconds for simulating and drawing, after the gate
MAX_PREVIEWS = 16
_now = time.monotonic


class PreviewError(RuntimeError):
    """The spec may be fine, but its preview could not be drawn (no GL, disk full, out of time)."""


class Stopped(Exception):
    """Whoever asked for the work does not want its result any more."""


@dataclass(frozen=True)
class Preview:
    token: str  # unguessable; names this preview in PreviewCache.read()
    dir: Path  # holds FILES until the cache evicts it
    gate: dict[str, int]  # do-nothing episodes run, and how many of them passed (always 0: the gate refuses others)


def _remove(previews: OrderedDict[str, Preview]) -> None:
    while previews:
        shutil.rmtree(previews.popitem()[1].dir, ignore_errors=True)


class PreviewCache:
    """At most `max_items` previews. Their dirs go when evicted, on clear(), and with the cache or the process."""

    def __init__(self, max_items: int = MAX_PREVIEWS) -> None:
        self.max_items = max_items
        self._previews: OrderedDict[str, Preview] = OrderedDict()
        self._lock = threading.Lock()
        weakref.finalize(self, _remove, self._previews)

    def __len__(self) -> int:
        return len(self._previews)

    def add(self, directory: Path, gate: dict[str, int]) -> Preview:
        """Take ownership of a finished preview dir."""
        preview = Preview(secrets.token_hex(24), directory, gate)
        with self._lock:
            self._previews[preview.token] = preview
            while len(self._previews) > max(1, self.max_items):
                shutil.rmtree(self._previews.popitem(last=False)[1].dir, ignore_errors=True)
        return preview

    def read(self, token: str, name: str) -> bytes | None:
        """Content of one of FILES, or None if the name is not allowed or the preview is unknown or evicted.

        Bytes, not a path: another thread's add() could delete the file before the caller opens it."""
        with self._lock:
            preview = self._previews.get(token)
            if preview is None or name not in FILES:
                return None
            self._previews.move_to_end(token)
            path = preview.dir / name
            return path.read_bytes() if path.is_file() else None

    def clear(self) -> None:
        with self._lock:
            _remove(self._previews)


PREVIEWS = PreviewCache()


def _in_time(items: Iterable[int], stop: float, check: Callable[[], None]) -> Iterator[int]:
    """`items`, until the wall clock passes `stop` or check() raises. Checked between items: one step or frame is never interrupted."""
    for i in items:
        check()
        if _now() > stop:
            raise PreviewError("too slow to preview: simulating and drawing ran out of time")
        yield i


def _do_nothing(backend: MujocoBackend, seconds: float, stop: float, check: Callable[[], None]) -> list[render.Snapshot]:
    """Hold the reset command, as the gate does, and take one snapshot per GIF frame."""
    data, hz = backend.data, backend.task.control_hz
    backend.reset(GATE_SEEDS[0])
    neutral = data.ctrl.copy()
    frames = max(1, round(seconds * 1000 / render.GIF_FRAME_MS))
    wanted = {round(i * render.GIF_FRAME_MS / 1000 * hz) for i in range(frames)}
    snaps = []
    for k in _in_time(range(max(wanted) + 1), stop, check):
        # MuJoCo resets a diverged simulation by itself, so look at its warnings as well as at the state.
        if any(data.warning[w].number for w in _BLOWN_UP) or not (np.isfinite(data.qpos).all() and np.isfinite(data.qvel).all()):
            raise SpecError(f"unstable scene: the simulation diverges by step {k} with a do-nothing controller")
        if k in wanted:
            snaps.append(backend.snapshot(k / hz))
        backend.apply(neutral)
        backend.step()
    return snaps


def _draw(backend: MujocoBackend, snaps: list[render.Snapshot], out: Path, stop: float, check: Callable[[], None]) -> None:
    images = render.draw_frames(backend.render_model, snaps, _in_time(range(len(snaps)), stop, check))
    render.Image.fromarray(images[0]).save(out / STILL)
    picks = render.evenly_spaced(len(snaps), render.SHEET_FRAMES)
    render.contact_sheet([render.label(images[i], f"t={snaps[i].t:.2f}s") for i in picks]).save(out / SHEET)
    iio.imwrite(out / GIF, np.stack(images), duration=render.GIF_FRAME_MS, loop=0)


def render_preview(spec: CustomTaskSpec, cache: PreviewCache = PREVIEWS, check: Callable[[], None] = lambda: None) -> Preview:
    """Gate `spec`, draw its preview and hand it to `cache`. check() may raise Stopped between steps and frames, not in the gate.

    Raises SpecError for a spec the gate refuses or whose simulation diverges, PreviewError when drawing fails."""
    validate_gate(spec)
    stop = _now() + WALL_S
    backend = MujocoBackend(compile_task(spec))
    snaps = _do_nothing(backend, min(PREVIEW_S, spec.time_limit), stop, check)
    out = None
    try:
        out = Path(tempfile.mkdtemp(prefix="robocoder_preview_"))
        _draw(backend, snaps, out, stop, check)
        check()
    except BaseException as exc:
        if out is not None:
            shutil.rmtree(out, ignore_errors=True)
        if isinstance(exc, (PreviewError, Stopped)) or not isinstance(exc, Exception):
            raise
        raise PreviewError(f"preview could not be drawn: {type(exc).__name__}: {exc}") from exc
    return cache.add(out, {"seeds": len(GATE_SEEDS), "passed_zero": 0})
