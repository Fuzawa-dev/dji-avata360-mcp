"""D-Log M footage -> normal colours for previews and drafts.

Uses the LUT that ships with DJI Studio, so previews look like its export. Without DJI Studio, a rough
contrast stretch.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from . import install, media

_N = 128  # 8-bit colours are looked up in a 128-step cube


def is_log(path: str) -> bool:
    return (media.color_mode(media.sidecar(path, ".SRT")) or "").lower().startswith("dlog")


def _read_cube(path: Path) -> np.ndarray:
    """.cube file -> array indexed [b, g, r] -> rgb in 0..1"""
    size, rows = 0, []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split()
        if not parts or parts[0].startswith("#"):
            continue
        if parts[0] == "LUT_3D_SIZE":
            size = int(parts[1])
        elif len(parts) == 3 and parts[0][0] in "0123456789.-":
            rows.append([float(x) for x in parts])
    if size < 2 or len(rows) != size ** 3:
        raise ValueError(f"not a 3D LUT: {path}")
    return np.array(rows, np.float32).reshape(size, size, size, 3)


def _upsample(cube: np.ndarray, axis: int) -> np.ndarray:
    n = cube.shape[axis]
    x = (np.arange(_N) * 2 + 0.5) / 255 * (n - 1)
    i = np.minimum(x.astype(int), n - 2)
    f = (x - i).reshape([-1 if a == axis else 1 for a in range(4)]).astype(np.float32)
    return np.take(cube, i, axis) * (1 - f) + np.take(cube, i + 1, axis) * f


def _table() -> np.ndarray | None:
    path = install.dlogm_lut()
    if path is None:
        return None
    try:
        return _read_table(media.file_stamp(str(path)))
    except OSError:
        return None


@lru_cache(maxsize=2)
def _read_table(stamp: tuple[str, int, int]) -> np.ndarray | None:
    """Reload a LUT replaced in place during a workbench session."""
    try:
        cube = _read_cube(Path(stamp[0]))
        for axis in range(3):
            cube = _upsample(cube, axis)
        rgba = np.full((_N ** 3, 4), 255, np.uint8)
        rgba[:, :3] = np.clip(cube * 255 + 0.5, 0, 255).astype(np.uint8).reshape(-1, 3)
        return rgba.reshape(-1).view(np.uint32)
    except (OSError, ValueError):
        return None


def has_lut() -> bool:
    return _table() is not None


def log_levels(img: np.ndarray) -> tuple[float, float]:
    """Black and white point of a D-Log M frame (0..255), for the rough look."""
    small = img[::4, ::4]
    return float(np.percentile(small, 1)), float(np.percentile(small, 99.5))


def _rough(img: np.ndarray, levels: tuple[float, float] | None = None) -> np.ndarray:
    lo, hi = levels or log_levels(img)
    x = np.clip((np.arange(256) - lo) / max(1.0, hi - lo), 0, 1) ** 0.8  # stretch, then lift the shadows
    img = cv2.LUT(img, (x * 255 + 0.5).astype(np.uint8))
    saturate = 1.35 * np.eye(3) - 0.35 / 3
    return cv2.transform(img, saturate)


def grade(img: np.ndarray, levels: tuple[float, float] | None = None) -> np.ndarray:
    """D-Log M RGB frame -> display RGB. `levels` (fixed, so video does not flicker) only matter without the LUT."""
    table = _table()
    if table is None:
        return _rough(img, levels)
    q = img >> 1
    idx = (q[..., 2].astype(np.int32) * _N + q[..., 1]) * _N + q[..., 0]
    return np.take(table, idx).view(np.uint8).reshape(*img.shape[:2], 4)[..., :3].copy()
