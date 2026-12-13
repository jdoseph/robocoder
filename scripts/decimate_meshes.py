#!/usr/bin/env python3
"""Shrink STL meshes in place by vertex clustering (pure numpy).

Usage: python scripts/decimate_meshes.py [--target N] [--skip NAME ...] DIR_OR_FILE...

Reads binary or ASCII STL, snaps vertices to a uniform grid, merges the vertices of each
occupied cell into their mean, drops faces that collapse (degenerate), and writes binary
STL. The grid cell size is found per mesh by bisection so the result has roughly --target
triangles; meshes already at or below the target are left byte-for-byte untouched.
Run once on the vendored so101_reach assets (the originals live in Menagerie).
"""
from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

import numpy as np


def read_stl(path: Path) -> np.ndarray:
    """Return triangles as float64 array (n, 3, 3)."""
    data = path.read_bytes()
    if len(data) >= 84:
        n = struct.unpack_from("<I", data, 80)[0]
        if 84 + 50 * n == len(data):
            rec = np.frombuffer(data, dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]), offset=84, count=n)
            return rec["v"].astype(np.float64)
    toks = data.decode("ascii", errors="replace").split()
    verts = [float(toks[i + 1 : i + 4][j]) for i, t in enumerate(toks) if t == "vertex" for j in range(3)]
    return np.asarray(verts, dtype=np.float64).reshape(-1, 3, 3)


def write_stl(path: Path, tris: np.ndarray) -> None:
    n = len(tris)
    rec = np.zeros(n, dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
    nrm = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    ln = np.linalg.norm(nrm, axis=1, keepdims=True)
    rec["n"] = nrm / np.where(ln > 0, ln, 1)
    rec["v"] = tris
    path.write_bytes(b"decimated by scripts/decimate_meshes.py".ljust(80, b" ") + struct.pack("<I", n) + rec.tobytes())


def cluster(tris: np.ndarray, cell: float) -> np.ndarray:
    pts = tris.reshape(-1, 3)
    uniq, inv = np.unique(pts, axis=0, return_inverse=True)  # weld identical vertices first
    inv = inv.reshape(-1)
    key = np.floor((uniq - uniq.min(axis=0)) / cell).astype(np.int64)
    _, cid = np.unique(key, axis=0, return_inverse=True)
    cid = cid.reshape(-1)
    k = cid.max() + 1
    cnt = np.bincount(cid, minlength=k)[:, None]
    mean = np.stack([np.bincount(cid, weights=uniq[:, d], minlength=k) for d in range(3)], axis=1) / cnt
    f = cid[inv].reshape(-1, 3)
    ok = (f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])  # drop collapsed faces
    f = f[ok]
    # drop duplicate faces (same vertex triple, any order)
    _, first = np.unique(np.sort(f, axis=1), axis=0, return_index=True)
    f = f[np.sort(first)]
    out = mean[f]
    area2 = np.linalg.norm(np.cross(out[:, 1] - out[:, 0], out[:, 2] - out[:, 0]), axis=1)
    out = out.astype(np.float32)  # what write_stl stores: filter after the cast so no zero-area triangle appears
    area2 = np.linalg.norm(np.cross(out[:, 1] - out[:, 0], out[:, 2] - out[:, 0]), axis=1)
    return out[area2 > 0].astype(np.float64)


def decimate(tris: np.ndarray, target: int) -> np.ndarray:
    diag = float(np.linalg.norm(tris.reshape(-1, 3).max(0) - tris.reshape(-1, 3).min(0)))
    lo, hi = diag / 4000, diag / 2  # lo = fine (many tris), hi = coarse
    best = tris
    for _ in range(24):
        mid = (lo * hi) ** 0.5
        out = cluster(tris, mid)
        if len(out) > target:
            lo = mid
        else:
            hi, best = mid, out
        if best is not tris and abs(len(best) - target) < 0.03 * target:
            break
    return best


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", type=Path)
    ap.add_argument("--target", type=int, default=3000, help="approximate triangle budget per mesh")
    ap.add_argument("--skip", nargs="*", default=[], help="file names to leave untouched (e.g. collision meshes)")
    a = ap.parse_args()
    files = sorted(f for p in a.paths for f in ([p] if p.is_file() else p.glob("*.stl")))
    for f in files:
        if f.name in a.skip:
            print(f"{f.name}: skipped")
            continue
        tris = read_stl(f)
        if len(tris) <= a.target:
            print(f"{f.name}: {len(tris)} tris, unchanged")
            continue
        out = decimate(tris, a.target)
        write_stl(f, out)
        print(f"{f.name}: {len(tris)} -> {len(out)} tris")
    return 0


if __name__ == "__main__":
    sys.exit(main())
