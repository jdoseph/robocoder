from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import imageio.v3 as iio
import mujoco
import numpy as np
from PIL import Image, ImageDraw

WIDTH, HEIGHT = 320, 240
SHEET_FRAMES = 6
GIF_FRAMES = 40
GIF_FRAME_MS = 100
CAMERA = "main"


@dataclass(frozen=True)
class Snapshot:
    t: float
    qpos: np.ndarray
    mocap_pos: np.ndarray


@dataclass(frozen=True)
class RenderOutput:
    frames: list[str] = field(default_factory=list)
    contact_sheet: str | None = None
    gif: str | None = None
    error: str | None = None


def snapshot(data: mujoco.MjData, t: float) -> Snapshot:
    return Snapshot(t, data.qpos.copy(), data.mocap_pos.copy())


def evenly_spaced(n: int, count: int) -> list[int]:
    return sorted({int(i) for i in np.linspace(0, n - 1, min(n, count)).round()})


def draw_frames(model: mujoco.MjModel, snaps: list[Snapshot], indices: list[int]) -> list[np.ndarray]:
    data = mujoco.MjData(model)
    with mujoco.Renderer(model, HEIGHT, WIDTH) as renderer:
        images = []
        for i in indices:
            data.qpos[:] = snaps[i].qpos
            data.mocap_pos[:] = snaps[i].mocap_pos
            mujoco.mj_forward(model, data)
            renderer.update_scene(data, camera=CAMERA)
            images.append(renderer.render().copy())
    return images


def label(image: np.ndarray, text: str) -> Image.Image:
    img = Image.fromarray(image)
    ImageDraw.Draw(img).text((6, 4), text, fill=(0, 0, 0))
    return img


def contact_sheet(images: list[Image.Image], columns: int = 3) -> Image.Image:
    rows = -(-len(images) // columns)
    sheet = Image.new("RGB", (columns * WIDTH, rows * HEIGHT), "white")
    for k, img in enumerate(images):
        sheet.paste(img, ((k % columns) * WIDTH, (k // columns) * HEIGHT))
    return sheet


def choose_frames(n: int, events: list[dict] | None) -> dict[int, str]:
    """Frame index -> label. Event frames come first (bounded by the caller), then evenly spaced fill up to SHEET_FRAMES."""
    chosen: dict[int, str] = {}
    for e in events or []:
        i = min(max(int(e["step"]), 0), n - 1)
        chosen.setdefault(i, e["kind"])
    for i in evenly_spaced(n, SHEET_FRAMES):
        if len(chosen) >= min(n, SHEET_FRAMES):
            break
        chosen.setdefault(i, "")
    return dict(sorted(chosen.items()))


def render_episode(model: mujoco.MjModel, snaps: list[Snapshot], out_dir: Path, events: list[dict] | None = None) -> RenderOutput:
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        names = choose_frames(len(snaps), events)
        frame_idx = list(names)
        gif_idx = evenly_spaced(len(snaps), GIF_FRAMES)
        images = draw_frames(model, snaps, sorted(set(frame_idx) | set(gif_idx)))
        by_index = dict(zip(sorted(set(frame_idx) | set(gif_idx)), images))

        labelled = [label(by_index[i], f"t={snaps[i].t:.2f}s" + (f" {names[i]}" if names[i] else "")) for i in frame_idx]
        paths = []
        for i, img in zip(frame_idx, labelled):
            path = out_dir / (f"event_{names[i]}_{i:04d}.png" if names[i] else f"frame_{i:04d}.png")
            img.save(path)
            paths.append(str(path))
        sheet_path = out_dir / "contact_sheet.png"
        contact_sheet(labelled).save(sheet_path)
        gif_path = out_dir / "episode.gif"
        iio.imwrite(gif_path, np.stack([by_index[i] for i in gif_idx]), duration=GIF_FRAME_MS, loop=0)
        return RenderOutput(paths, str(sheet_path), str(gif_path))
    except Exception as exc:
        return RenderOutput(error=f"{type(exc).__name__}: {exc}")
