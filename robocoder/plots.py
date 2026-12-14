"""PNG line plots of observation signals and controller actions over time, drawn with Pillow (no matplotlib).

Bounded: at most MAX_PANELS panels per image, MAX_POINTS points per line, fixed pixel size per panel."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from PIL import Image, ImageDraw

from robocoder.diagnostics import _signals

W, PANEL_H, MARGIN_L, MARGIN_R = 640, 110, 150, 12
MAX_PANELS = 6
MAX_POINTS = 400
ERROR_WORDS = ("err", "dist", "gap", "angle", "offset")  # signals that look like tracking error are plotted first


def _downsample(xs: list[float], ys: list[float]) -> tuple[list[float], list[float]]:
    if len(xs) <= MAX_POINTS:
        return xs, ys
    idx = sorted({round(i * (len(xs) - 1) / (MAX_POINTS - 1)) for i in range(MAX_POINTS)})
    return [xs[i] for i in idx], [ys[i] for i in idx]


def _panel(draw: ImageDraw.ImageDraw, top: int, name: str, ts: list[float], vals: list[float | None], t_max: float,
           marks: Sequence[float], hlines: Sequence[float] = (), flags: Sequence[bool] = ()) -> None:
    pts = [(t, v) for t, v in zip(ts, vals) if v is not None]
    left, right, y0, y1 = MARGIN_L, W - MARGIN_R, top + 8, top + PANEL_H - 18
    draw.rectangle([left, y0, right, y1], outline=(180, 180, 180))
    draw.text((6, top + 8), name[:22], fill=(0, 0, 0))
    ys = [v for _, v in pts] + list(hlines)
    if not ys:
        return
    lo, hi = min(ys), max(ys)
    if hi - lo < 1e-9:
        lo, hi = lo - 0.5, hi + 0.5
    px = lambda t: left + (right - left) * (t / t_max if t_max > 0 else 0)  # noqa: E731
    py = lambda v: y1 - (y1 - y0) * (v - lo) / (hi - lo)  # noqa: E731
    draw.text((6, top + 24), f"max {hi:.3g}", fill=(90, 90, 90))
    draw.text((6, top + 38), f"min {lo:.3g}", fill=(90, 90, 90))
    for m in marks:
        draw.line([px(m), y0, px(m), y1], fill=(220, 120, 120))
    for h in hlines:
        draw.line([left, py(h), right, py(h)], fill=(150, 150, 220))
    xs, vs = _downsample([t for t, _ in pts], [v for _, v in pts])
    if len(xs) > 1:
        draw.line([(px(t), py(v)) for t, v in zip(xs, vs)], fill=(20, 80, 160), width=2)
    for t, v, f in zip(ts, vals, flags):
        if f and v is not None:
            draw.ellipse([px(t) - 2, py(v) - 2, px(t) + 2, py(v) + 2], fill=(210, 40, 40))
    draw.text((left, y1 + 3), "0 s", fill=(90, 90, 90))
    draw.text((right - 40, y1 + 3), f"{t_max:.2f} s", fill=(90, 90, 90))


def _save(panels: list[tuple], t_max: float, path: Path) -> str:
    img = Image.new("RGB", (W, PANEL_H * len(panels)), "white")
    draw = ImageDraw.Draw(img)
    for k, (name, ts, vals, marks, hlines, flags) in enumerate(panels):
        _panel(draw, k * PANEL_H, name, ts, vals, t_max, marks, hlines, flags)
    img.save(path, optimize=True)
    return str(path)


def _pick_signals(history: Sequence[Any]) -> list[str]:
    names = sorted({k for s in history for k in _signals(s.obs)})
    names.sort(key=lambda n: (not any(w in n for w in ERROR_WORDS), n))  # stable: error-like first, then alphabetical
    return names[:MAX_PANELS]


def plot_episode(history: Sequence[Any], commands: Sequence[Sequence[float]], action_range: tuple[float, float],
                 events: Sequence[Mapping[str, Any]], out_dir: Path) -> list[str]:
    """Write signals.png (observation signals; error-like names first) and actions.png (red dots = at the limit)."""
    if len(history) < 2:
        return []
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = [float(s.t) for s in history]
    t_max = ts[-1]
    marks = [float(e["t"]) for e in events]
    rows = [_signals(s.obs) for s in history]
    paths = []
    names = _pick_signals(history)
    if names:
        panels = [(n, ts, [r.get(n) for r in rows], marks, (), ()) for n in names]
        paths.append(_save(panels, t_max, out_dir / "signals.png"))
    if commands:
        lo, hi = action_range
        n = min(len(commands[0]), MAX_PANELS)
        cts = ts[: len(commands)]
        panels = []
        for j in range(n):
            col = [float(c[j]) if len(c) > j and math.isfinite(float(c[j])) else None for c in commands]
            flags = [v is not None and (v >= hi - 1e-9 or v <= lo + 1e-9) for v in col]
            panels.append((f"u[{j}]", cts, col, marks, (lo, hi), flags))
        paths.append(_save(panels, t_max, out_dir / "actions.png"))
    return paths
