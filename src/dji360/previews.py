"""Agent-facing preview images in DJI Studio's coordinate frame.

Frames come from the LRF proxy (fast) when it exists, are levelled and heading-locked with the
camera quaternions from the djmd metadata, so yaw/pitch read off these images are the numbers
DJI Studio's 自由视角 uses (yaw 0 = aircraft heading at the start of the file, + = left).
"""
from __future__ import annotations

import io
import math
import os

import cv2
import numpy as np
from PIL import Image as PILImage, ImageDraw, ImageFont

from . import color, media, projection as P, telemetry

_FONT_CACHE: dict[int, ImageFont.ImageFont] = {}


def font(size: int) -> ImageFont.ImageFont:
    if size not in _FONT_CACHE:
        fonts = os.path.join(os.environ.get("SystemRoot") or os.environ.get("WINDIR") or "C:/Windows", "Fonts")
        for name in ("msyh.ttc", "segoeui.ttf", "arial.ttf"):
            try:  # by full path too: an MCP client may start the server without WINDIR, where Pillow looks
                _FONT_CACHE[size] = ImageFont.truetype(os.path.join(fonts, name), size) \
                    if os.path.exists(os.path.join(fonts, name)) else ImageFont.truetype(name, size)
                break
            except OSError:
                continue
        else:
            _FONT_CACHE[size] = ImageFont.load_default()
    return _FONT_CACHE[size]


def world_equirect(path: str, t: float, width: int = 2048, boost: bool | None = None,
                   prefer_proxy: bool = True) -> np.ndarray:
    """Level, heading-locked equirect (RGB). Centre column = DJI yaw 0; DJI yaw +90 is a quarter to the left."""
    lens = 960 if prefer_proxy and media.sidecar(path, ".LRF") else min(1920, max(960, width // 2))
    att = telemetry.Attitude.of(path)
    raw, t = media.dual_fisheye_frame(path, t, prefer_proxy=prefer_proxy, lens=lens, lag=att.lag)
    maps = P.world_equirect_maps(att.cam_matrix(t), att.ref_heading, width, raw.shape[1], raw.shape[0], att.rig,
                                 att.body_rate(t))
    eq = P.remap_dual(raw, maps)
    if boost is None:
        boost = color.is_log(path)
    return color.grade(eq) if boost else eq


def to_jpeg(img: np.ndarray | PILImage.Image, quality: int = 82) -> bytes:
    im = PILImage.fromarray(img) if isinstance(img, np.ndarray) else img
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def _label(draw: ImageDraw.ImageDraw, xy, text: str, size: int = 16) -> None:
    f = font(size)
    x, y = xy
    box = draw.textbbox((x, y), text, font=f)
    draw.rectangle((box[0] - 3, box[1] - 2, box[2] + 3, box[3] + 2), fill=(0, 0, 0))
    draw.text((x, y), text, fill=(255, 235, 80), font=f)


def cross(im: PILImage.Image, view: P.View, yaw: float, pitch: float, color=(255, 40, 40)) -> None:
    """Mark a direction in a rendered view."""
    at = P.locate(view, yaw, pitch, im.width, im.height)
    if at:
        d, (x, y) = ImageDraw.Draw(im), at
        for a, b in (((x - 9, y), (x + 9, y)), ((x, y - 9), (x, y + 9))):
            d.line((a, b), fill=color, width=2)


def annotate_equirect(eq: np.ndarray, title: str) -> PILImage.Image:
    im = PILImage.fromarray(eq)
    d = ImageDraw.Draw(im)
    w, h = im.size
    for yaw in (180, 135, 90, 45, 0, -45, -90, -135, -180):
        x = int(P.equirect_x_for_yaw(yaw, w)) if abs(yaw) != 180 else (0 if yaw == 180 else w - 1)
        major = yaw % 90 == 0
        d.line((x, 0, x, h), fill=(255, 255, 0) if major else (200, 200, 200), width=2 if major else 1)
        _label(d, (min(max(x + 3, 2), w - 52), h - 22), f"{yaw:+d}" if yaw else "0", 13)
    for yaw in range(-165, 180, 15):  # ticks to read a subject's yaw by
        x = int(P.equirect_x_for_yaw(yaw, w))
        d.line((x, h // 2 - 7, x, h // 2 + 7), fill=(255, 255, 0), width=2)
    for pitch in (60, 30, 0, -30, -60):
        y = int((0.5 - pitch / 180) * h)
        d.line((0, y, w, y), fill=(0, 255, 255) if pitch == 0 else (140, 140, 140), width=1)
        _label(d, (2, y - 16 if pitch >= 0 else y + 2), f"{pitch:+d}" if pitch else "horizon", 12)
    _label(d, (4, 4), title, 15)
    return im


def grid(images: list[PILImage.Image], cols: int, gap: int = 6) -> PILImage.Image:
    w, h = images[0].size
    rows = math.ceil(len(images) / cols)
    out = PILImage.new("RGB", (cols * w + (cols - 1) * gap, rows * h + (rows - 1) * gap), (24, 24, 24))
    for i, im in enumerate(images):
        out.paste(im, ((i % cols) * (w + gap), (i // cols) * (h + gap)))
    return out


def panorama_sheet(path: str, times: list[float], tile_width: int = 1024) -> PILImage.Image:
    tiles = []
    for t in times:
        eq = world_equirect(path, t, max(1024, tile_width))
        eq = cv2.resize(eq, (tile_width, tile_width // 2), interpolation=cv2.INTER_AREA)
        tiles.append(annotate_equirect(eq, f"t={t:.1f}s  (yaw +left / -right, pitch +up)"))
    return grid(tiles, 1 if tile_width > 1100 else 2)


def aspect_size(aspect: str, long_side: int) -> tuple[int, int]:
    try:
        a, b = (float(x) for x in aspect.replace("/", ":").split(":"))
        if not (0 < a < math.inf and 0 < b < math.inf):
            raise ValueError
    except ValueError:
        raise ValueError("aspect needs two positive numbers, for example 16:9 or 9:16") from None
    short = round(long_side * (min(a, b) / max(a, b)) / 2) * 2
    if short < 2:
        raise ValueError("aspect or long_side produces a frame smaller than two pixels")
    return (long_side, short) if a >= b else (short, long_side)


def reframe(path: str, t: float, view: P.View, w: int, h: int, boost: bool | None = None) -> np.ndarray:
    """Project just the requested view, using the same one-pass sampling as render_draft."""
    att = telemetry.Attitude.of(path)
    lens = 960 if media.sidecar(path, ".LRF") else 1024
    raw, at = media.dual_fisheye_frame(path, t, lens=lens, lag=att.lag)
    rotation, rate = att.cam_matrix(at), att.body_rate(at)
    maps = P.view_lens_maps(view, rotation, att.ref_heading, w, h, raw.shape[1], raw.shape[0], att.rig, rate)
    img = P.remap_dual(raw, maps)
    if boost is None:
        boost = color.is_log(path)
    if not boost:
        return img
    levels = None
    if not color.has_lut():
        # Meter the whole sphere so that looking around at one instant never changes exposure.
        meter = P.world_equirect_maps(rotation, att.ref_heading, 512, raw.shape[1], raw.shape[0], att.rig, rate)
        levels = color.log_levels(P.remap_dual(raw, meter))
    return color.grade(img, levels)


def view_tile(path: str, t: float, view: P.View, aspect: str = "16:9", long_side: int = 640,
              title: str | None = None, *, boost: bool | None = None) -> PILImage.Image:
    w, h = aspect_size(aspect, long_side)
    img = reframe(path, t, view, w, h, boost)
    im = PILImage.fromarray(img)
    d = ImageDraw.Draw(im)
    _label(d, (4, 4), title or f"t={t:.2f}s yaw {view.yaw:.0f} pitch {view.pitch:.0f} fov {view.fov:.0f}", 13)
    return im
