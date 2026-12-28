"""Sphere maths shared by previews and the ffmpeg fallback renderer.

Angle conventions follow DJI Studio's 自由视角 panel, so numbers can be copied
between the agent, previews and DJI Studio projects:

  yaw   (水平角度)  degrees, positive turns the view LEFT (counter-clockwise from above)
  pitch (垂直角度)  degrees, positive looks UP
  roll             degrees
  fov   (视场角)    degrees; the frame's half-height on the image plane is tan(fov/2)
  distortion (畸变控制) 0..1; 0 = rectilinear, 1 = stereographic (DJI default 1.0)

DJI's projection is the "general perspective" family r = sin(t) / (cos(t) + d).
Verified against DJI Studio's 画面缩放 readout (horizontal angle of a 16:9 frame):
fov 59.4 / d 1 -> 181.5 deg, fov 80 / d 1 -> 224.7 deg.

Keyframe easing codes, measured on DJI Studio exports: 0 holds the view until the next keyframe,
1 is constant speed, 2 is halfway between 1 and 3, 3 is smoothstep 3t^2 - 2t^3 (DJI's default,
it stops at every keyframe), 4 accelerates (t^2).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import pairwise

import cv2
import numpy as np


LINEAR = 1  # DJI easing code for constant speed


@dataclass
class View:
    yaw: float = 0.0
    pitch: float = 0.0
    roll: float = 0.0
    fov: float = 60.0
    distortion: float = 1.0

    def as_dict(self) -> dict:
        return {k: round(v, 3) for k, v in self.__dict__.items()}


@dataclass
class Keyframe:
    t: float  # seconds, relative to the clip's in point
    view: View = field(default_factory=View)
    ease: int = 3


def ease_value(e: int, x: float) -> float:
    x = min(1.0, max(0.0, x))
    smooth = x * x * (3 - 2 * x)
    if x < 1 and e == 0:
        return 0.0
    return {2: (x + smooth) / 2, 3: smooth, 4: x * x}.get(e, x)  # higher codes are not mapped; treated as linear


def view_at(keyframes: list[Keyframe], t: float) -> View:
    """Interpolate the way DJI Studio does: per-channel, eased by the earlier keyframe."""
    if not keyframes:
        return View()
    ks = sorted(keyframes, key=lambda k: k.t)
    if t <= ks[0].t:
        return ks[0].view
    if t >= ks[-1].t:
        return ks[-1].view
    for a, b in zip(ks, ks[1:]):
        if t == b.t:
            return b.view
        if a.t < t < b.t:
            w = ease_value(a.ease, (t - a.t) / (b.t - a.t))
            va, vb = a.view, b.view
            return View(*(getattr(va, f) + (getattr(vb, f) - getattr(va, f)) * w
                          for f in ("yaw", "pitch", "roll", "fov", "distortion")))
    return ks[-1].view


def glide(x: np.ndarray, y: np.ndarray, at: np.ndarray, flat_ends: bool = False) -> np.ndarray:
    """Smooth curve through the points that never overshoots (monotone cubic); constant outside them."""
    x, y, at = (np.asarray(a, float) for a in (x, y, at))
    if len(x) == 1:
        return np.full_like(at, y[0])
    h, d = np.diff(x), np.diff(y) / np.diff(x)
    m = np.zeros_like(y)
    if len(x) > 2:
        same = d[:-1] * d[1:] > 0
        w1, w2 = 2 * h[1:] + h[:-1], h[1:] + 2 * h[:-1]
        with np.errstate(divide="ignore", invalid="ignore"):
            m[1:-1] = np.where(same, (w1 + w2) / (w1 / d[:-1] + w2 / d[1:]), 0.0)
    if not flat_ends:
        m[0], m[-1] = d[0], d[-1]
    q = np.clip(at, x[0], x[-1])
    i = np.clip(np.searchsorted(x, q, side="right") - 1, 0, len(h) - 1)
    s = (q - x[i]) / h[i]
    return ((1 + 2 * s) * (1 - s) ** 2 * y[i] + s * (1 - s) ** 2 * h[i] * m[i]
            + s * s * (3 - 2 * s) * y[i + 1] + s * s * (s - 1) * h[i] * m[i + 1])


def linear_keyframes(t, yaw, pitch, roll, fov, distortion, tolerance: float = 0.05, *,
                     anchors: list[Keyframe] | None = None) -> list[Keyframe]:
    """Simplify within `tolerance` degrees, passing through each anchor at its original time."""
    t = np.asarray(t, float)
    values = np.column_stack([yaw, pitch, roll, fov, distortion])
    fixed = {}
    if anchors:
        # Only generated samples use the 0.0001 s grid. An anchor replaces samples in its
        # tick, but two distinct anchors in the same tick must both survive simplification.
        def ticks(times):
            # Match key() exactly, including halfway cases where np.round differs.
            return np.fromiter((round(float(s), 4) for s in times), dtype=float, count=len(times))

        exact = np.array([k.t for k in anchors])
        extra = ~np.isin(ticks(t), ticks(exact))
        views = [[k.view.yaw, k.view.pitch, k.view.roll, k.view.fov, k.view.distortion] for k in anchors]
        t = np.concatenate((t[extra], exact))
        order = np.argsort(t)
        t, values = t[order], np.vstack((values[extra], views))[order]
        fixed = {int(i): k.view for i, k in zip(np.searchsorted(t, exact), anchors)}
    path = values * [1, 1, 1, 1, 50.0]
    keep = {0, len(t) - 1, *fixed}
    todo = list(pairwise(sorted(keep)))
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        w = ((t[a + 1:b] - t[a]) / (t[b] - t[a]))[:, None]
        off = np.abs(path[a + 1:b] - (path[a] + (path[b] - path[a]) * w)).max(axis=1)
        if off.max() > tolerance:
            c = a + 1 + int(off.argmax())
            keep.add(c)
            todo += [(a, c), (c, b)]

    def key(i):
        if i in fixed:
            return Keyframe(float(t[i]), fixed[i], LINEAR)
        view = View(*(round(float(v), 3) for v in values[i, :4]), round(float(values[i, 4]), 4))
        return Keyframe(round(float(t[i]), 4), view, LINEAR)

    return [key(i) for i in sorted(keep)]


def smooth_path(keyframes: list[Keyframe], step: float = 0.1, *, tolerance: float = 0.05) -> list[Keyframe]:
    """The same move without stopping at the keyframes in the middle; starts and ends gently."""
    ks = sorted(keyframes, key=lambda k: k.t)
    if len(ks) < 3:
        return ks
    x = np.array([k.t for k in ks])
    t = np.linspace(x[0], x[-1], max(2, int(math.ceil((x[-1] - x[0]) / step)) + 1))
    # Passing through every input also makes changing a lock alone visually neutral.
    return linear_keyframes(t, *(glide(x, [getattr(k.view, f) for k in ks], t, flat_ends=True)
                                 for f in ("yaw", "pitch", "roll", "fov", "distortion")), tolerance, anchors=ks)


def locate(view: View, yaw: float, pitch: float, w: int, h: int) -> tuple[float, float] | None:
    """Pixel where a direction shows up in a view, or None if it is outside the frame."""
    y, p = math.radians(-yaw), math.radians(pitch)
    d = np.array([math.cos(p) * math.sin(y), math.sin(p), math.cos(p) * math.cos(y)]) @ _rot(view.yaw, view.pitch, view.roll)
    s = math.hypot(d[0], d[1])
    r = s / max(1e-6, d[2] + view.distortion)
    half = math.tan(math.radians(view.fov) / 2)
    px, py = (r * d[0] / s, r * d[1] / s) if s > 1e-9 else (0.0, 0.0)
    px, py = w / 2 + px / half * h / 2, h / 2 - py / half * h / 2
    return (px, py) if 0 <= px < w and 0 <= py < h and d[2] + view.distortion > 1e-6 else None


def horizontal_angle(fov: float, distortion: float, aspect: float = 16 / 9) -> float:
    """DJI's 画面缩放 readout: horizontal angle the frame covers."""
    w = math.tan(math.radians(fov) / 2) * aspect
    return 2 * math.degrees(_theta(np.array([w]), distortion)[0])


def _theta(r: np.ndarray, d: float) -> np.ndarray:
    # solve sin t / (cos t + d) = r  ->  t = atan(r) + asin(r d / sqrt(1 + r^2))
    return np.arctan(r) + np.arcsin(np.clip(r * d / np.sqrt(1 + r * r), -1, 1))


def _rot(yaw_deg: float, pitch_deg: float, roll_deg: float) -> np.ndarray:
    """Camera->world rotation. World: x right, y up, z forward (equirect centre)."""
    # DJI yaw positive = turn left, i.e. towards -x
    y = math.radians(-yaw_deg)
    p = math.radians(pitch_deg)
    r = math.radians(roll_deg)
    ry = np.array([[math.cos(y), 0, math.sin(y)], [0, 1, 0], [-math.sin(y), 0, math.cos(y)]])
    rx = np.array([[1, 0, 0], [0, math.cos(p), math.sin(p)], [0, -math.sin(p), math.cos(p)]])
    rz = np.array([[math.cos(r), -math.sin(r), 0], [math.sin(r), math.cos(r), 0], [0, 0, 1]])
    return ry @ rx @ rz


def view_maps(view: View, out_w: int, out_h: int, eq_w: int, eq_h: int,
              yaw_offset: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """cv2.remap maps that sample an equirect image for one DJI-style view."""
    half_h = math.tan(math.radians(view.fov) / 2)
    half_w = half_h * out_w / out_h
    xs = (np.arange(out_w, dtype=np.float64) + 0.5) / out_w * 2 - 1
    ys = 1 - (np.arange(out_h, dtype=np.float64) + 0.5) / out_h * 2
    a, b = np.meshgrid(xs * half_w, ys * half_h)
    r = np.sqrt(a * a + b * b)
    th = _theta(r, view.distortion)
    with np.errstate(invalid="ignore", divide="ignore"):
        s = np.where(r > 1e-12, np.sin(th) / r, 1.0)
    cam = np.stack([a * s, b * s, np.cos(th)], axis=-1)
    world = cam @ _rot(view.yaw + yaw_offset, view.pitch, view.roll).T
    lon = np.arctan2(world[..., 0], world[..., 2])
    lat = np.arcsin(np.clip(world[..., 1], -1, 1))
    mx = ((lon / (2 * math.pi) + 0.5) * eq_w - 0.5).astype(np.float32)
    my = ((0.5 - lat / math.pi) * eq_h - 0.5).astype(np.float32)
    return mx, my


def render_view(equirect: np.ndarray, view: View, out_w: int, out_h: int,
                yaw_offset: float = 0.0) -> np.ndarray:
    eh, ew = equirect.shape[:2]
    mx, my = view_maps(view, out_w, out_h, ew, eh, yaw_offset)
    return cv2.remap(equirect, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)


def equirect_x_for_yaw(yaw: float, eq_w: int, yaw_offset: float = 0.0) -> float:
    lon = math.radians(-(yaw + yaw_offset))
    lon = (lon + math.pi) % (2 * math.pi) - math.pi
    return (lon / (2 * math.pi) + 0.5) * eq_w


def _ned_from_eqworld(v: np.ndarray, ref_heading_deg: float) -> np.ndarray:
    """eq-world (x right, y up, z = ref heading) -> NED."""
    c, s_ = math.cos(math.radians(ref_heading_deg)), math.sin(math.radians(ref_heading_deg))
    x, y, z = v[..., 0], v[..., 1], v[..., 2]
    return np.stack([z * c - x * s_, z * s_ + x * c, -y], axis=-1)


READOUT = 0.0164  # seconds from the first to the last row of a frame, measured against DJI Studio's panoramas
MID_FRAME = 0.0088  # seconds from a frame's first attitude sample to its middle row


@dataclass(frozen=True)
class Lens:
    """One fisheye lens as calibrated at the factory: Kannala-Brandt, the model of OpenCV's fisheye module, with a
    fifth radial term and tangential terms. Pixels are those of the full size x size picture."""
    f: tuple[float, float]
    c: tuple[float, float]
    k: tuple[float, float, float, float, float]
    p: tuple[float, float]
    mount: np.ndarray  # lens axes in the camera body, as columns: optical axis, right, down
    size: float = 3840.0

    def project(self, d: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Pixel of directions given in the lens's own axes (optical axis, right, down)."""
        hyp = np.hypot(d[..., 1], d[..., 2])
        th = np.minimum(np.arctan2(hyp, d[..., 0]), 1.85)  # nothing is recorded beyond 106 degrees
        t2 = th * th
        k1, k2, k3, k4, k5 = self.k
        s = th * (1 + t2 * (k1 + t2 * (k2 + t2 * (k3 + t2 * (k4 + t2 * k5))))) / np.maximum(hyp, 1e-9)
        x, y = d[..., 1] * s, d[..., 2] * s
        (a, b), rr = self.p, x * x + y * y
        return (self.f[0] * (x + 2 * a * x * y + b * (rr + 2 * x * x)) + self.c[0],
                self.f[1] * (y + a * (rr + 2 * y * y) + 2 * b * x * y) + self.c[1])


@dataclass(frozen=True)
class Rig:
    front: Lens
    back: Lens


def lens_maps(body: np.ndarray, src_w: int, src_h: int, rig: Rig | None = None, rate: np.ndarray | None = None,
              feather: float = 4.0):
    """Front/back lens sample maps + front weight for directions in the camera body (x along the front lens, y right,
    z down), for a raw frame with the front lens on the left and the back lens on the right.

    `rate` is how fast the camera turned while the frame was read (radians a second, body axes): the rows are read
    one after the other, so in a fast turn each row looks in a slightly different direction.
    Without a calibration both lenses are taken as perfect 200 degree fisheyes.
    """
    if rig is None:
        return _ideal_lens_maps(body, src_w, src_h, feather)
    f32, ew, out = np.float32, src_w / 2, []
    body = body.astype(f32)
    for i, lens in enumerate((rig.front, rig.back)):
        d = body @ lens.mount.astype(f32)
        if rate is not None and np.abs(rate).max() > 0.03:
            wx, wy, wz = (np.asarray(rate) @ lens.mount).astype(f32)
            row = lens.project(d)[1].astype(f32)
            t = np.clip(row / f32(lens.size) - f32(0.5), -0.5, 0.5) * f32(READOUT)
            x, y, z = d[..., 0], d[..., 1], d[..., 2]
            d = np.stack([x - t * (wy * z - wz * y), y - t * (wz * x - wx * z), z - t * (wx * y - wy * x)], axis=-1)
        px, py = lens.project(d)
        sx, sy = ew / lens.size, src_h / lens.size
        # stay inside this lens's half of the frame, whose edge is black anyway
        out += [(np.clip((px + 0.5) * sx - 0.5, 0, ew - 1) + i * ew).astype(f32), ((py + 0.5) * sy - 0.5).astype(f32)]
    th_f = np.degrees(np.arccos(np.clip(body[..., 0], -1, 1)))
    w = np.clip((90.0 + feather - th_f) / (2 * feather), 0, 1)
    return (*out, (w * w * (3 - 2 * w)).astype(f32))


def _ideal_lens_maps(body: np.ndarray, src_w: int, src_h: int, feather: float, fisheye_fov: float = 200.0):
    x, y, z = body[..., 1], body[..., 2], body[..., 0]
    hyp = np.hypot(x, y)
    hyp = np.where(hyp > 1e-9, hyp, 1.0)
    cx, cy = x / hyp, y / hyp
    half = fisheye_fov / 2
    th_f = np.degrees(np.arccos(np.clip(z, -1, 1)))
    th_b = 180.0 - th_f
    ew = src_w / 2
    rf = np.minimum(th_f, half) / half
    rb = np.minimum(th_b, half) / half
    fx = (rf * cx * 0.5 + 0.5) * ew - 0.5
    fy = (rf * cy * 0.5 + 0.5) * src_h - 0.5
    bx = ew + (0.5 - rb * cx * 0.5) * ew - 0.5
    by = (rb * cy * 0.5 + 0.5) * src_h - 0.5
    w = np.clip((90.0 + feather - th_f) / (2 * feather), 0, 1)
    w = w * w * (3 - 2 * w)
    f32 = np.float32
    return fx.astype(f32), fy.astype(f32), bx.astype(f32), by.astype(f32), w.astype(f32)


def remap_dual(raw: np.ndarray, maps) -> np.ndarray:
    fx, fy, bx, by, w = maps
    a = cv2.remap(raw, fx, fy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    b = cv2.remap(raw, bx, by, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return cv2.blendLinear(a, b, w, 1 - w)


CELL = math.radians(1.5)  # lens maps are worked out this far apart and filled in linearly


def _fill(maps_at, out_w: int, out_h: int, per_pixel: float) -> tuple[np.ndarray, ...]:
    """maps_at(x, y) for every pixel of the output, `per_pixel` radians apart: worked out on a coarser grid (with one
    cell of margin all round) and filled in, since the maps are smooth and slow to work out."""
    n = int(np.clip(CELL / per_pixel, 2 if per_pixel < CELL else 1, 16))
    if n == 1:
        return maps_at(np.arange(out_w), np.arange(out_h))
    gw, gh = -(-out_w // n) + 2, -(-out_h // n) + 2
    first = (n - 1) / 2 - n  # where cv2.resize puts the first cell's centre
    maps = maps_at(first + n * np.arange(gw), first + n * np.arange(gh))
    return tuple(cv2.resize(m, (gw * n, gh * n), interpolation=cv2.INTER_LINEAR)[n:n + out_h, n:n + out_w] for m in maps)


def world_equirect_maps(R_body_to_ned: np.ndarray, ref_heading_deg: float, out_w: int,
                        src_w: int, src_h: int, rig: Rig | None = None, rate: np.ndarray | None = None):
    """Maps from a raw side-by-side dual-fisheye frame to a level, heading-locked equirect
    (lon 0 = ref heading, + = right; lat + = up)."""
    out_h = out_w // 2

    def at(x, y):
        lon, lat = np.meshgrid(((x + 0.5) / out_w - 0.5) * 2 * math.pi, (0.5 - (y + 0.5) / out_h) * math.pi)
        eqw = np.stack([np.cos(lat) * np.sin(lon), np.sin(lat), np.cos(lat) * np.cos(lon)], axis=-1)
        return lens_maps(_ned_from_eqworld(eqw, ref_heading_deg) @ R_body_to_ned, src_w, src_h, rig, rate)

    return _fill(at, out_w, out_h, 2 * math.pi / out_w)


def view_cam_dirs(view: View, out_w: int, out_h: int, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """eq-world directions for the pixels in columns x and rows y of a DJI-style view."""
    half_h = math.tan(math.radians(view.fov) / 2)
    half_w = half_h * out_w / out_h
    xs = (x.astype(np.float32) + 0.5) / out_w * 2 - 1
    ys = 1 - (y.astype(np.float32) + 0.5) / out_h * 2
    a, b = np.meshgrid(xs * half_w, ys * half_h)
    r = np.sqrt(a * a + b * b)
    th = _theta(r, view.distortion)
    with np.errstate(invalid="ignore", divide="ignore"):
        s = np.where(r > 1e-12, np.sin(th) / r, 1.0)
    cam = np.stack([a * s, b * s, np.cos(th)], axis=-1)
    return cam @ _rot(view.yaw, view.pitch, view.roll).T.astype(np.float32)


def view_lens_maps(view: View, R_body_to_ned: np.ndarray, ref_heading_deg: float, out_w: int, out_h: int,
                   src_w: int, src_h: int, rig: Rig | None = None, rate: np.ndarray | None = None):
    """Maps straight from the raw dual fisheye to one DJI-style view (no equirect in between)."""
    R = R_body_to_ned.astype(np.float32)

    def at(x, y):
        return lens_maps(_ned_from_eqworld(view_cam_dirs(view, out_w, out_h, x, y), ref_heading_deg) @ R,
                         src_w, src_h, rig, rate)

    centre = (1 + view.distortion) * 2 * math.tan(math.radians(view.fov) / 2) / out_h  # where pixels are widest apart
    return _fill(at, out_w, out_h, centre)
