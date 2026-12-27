"""Small, editable camera moves for a rough cut, based on the aircraft's nose."""
from __future__ import annotations

import math
import subprocess

import numpy as np

from . import projection as P, shots, telemetry

# Pitch and field of view at the start, middle and end. The virtual horizon stays level.
_FRAMING = {
    "turn":     ((-12, -19, -12), (72, 82, 72)),
    "dive":     ((-20, -39, -19), (76, 92, 74)),
    "climb":    ((-12, -25, -39), (64, 70, 78)),
    "low_fast": ((-10, -14, -10), (80, 87, 80)),
    "cruise":   ((-15, -12, -9),  (65, 63, 61)),
    "hover":    ((-21, -18, -15), (62, 58, 54)),
    "generic":  ((-14, -12, -10), (68, 68, 68)),
}


def _headings(file: str, at: np.ndarray, notes: list[str]) -> np.ndarray:
    att = telemetry.Attitude.of(file)
    t, q = np.asarray(att.t, float), np.asarray(att.aircraft, float)
    if t.ndim != 1 or q.shape != (len(t), 4) or not np.isfinite(att.ref_heading):
        raise ValueError("missing aircraft attitude")
    # First column of quat_to_mat, up to a common scale. The horizontal projection
    # of the nose has no reliable heading when it points nearly straight up or down.
    finite = np.isfinite(t) & np.all(np.isfinite(q), axis=1)
    t, q = t[finite], q[finite]
    w, x, y, z = q.T
    north, east = w * w + x * x - y * y - z * z, 2 * (x * y + w * z)
    valid = np.hypot(north, east) > 0.01 * np.sum(q * q, axis=1)
    t, i = np.unique(t[valid], return_index=True)
    if not len(t) or t[-1] < at[0] - 0.5 or t[0] > at[-1] + 0.5:
        raise ValueError("no usable aircraft headings in this interval")
    covered = np.clip(t, at[0], at[-1])
    if len(t) < 2 or np.diff(np.r_[at[0], covered, at[-1]]).max() > 1.5:
        notes.append("Gaps in the aircraft heading data. Check the interpolated framing in the preview.")
    # NED heading increases to the right. DJI yaw increases to the left.
    yaw = att.ref_heading - np.degrees(np.unwrap(np.arctan2(east[valid][i], north[valid][i])))
    offsets = np.arange(-9, 10) * 0.1
    sampled = np.interp(at[:, None] + offsets, t, yaw)
    return np.average(sampled, axis=1, weights=np.exp(-0.5 * (offsets / 0.3) ** 2))


def _limited(t: np.ndarray, values: np.ndarray, speed: float) -> np.ndarray:
    """Allow for the extra speed between the keys when Clip.smooth eases each end."""
    delta = min(150.0, speed * (t[1] - t[0]))  # retain the direction through unwrap_yaw

    def cap(x):
        y = x.copy()
        for i in range(1, len(y)):
            y[i] = np.clip(x[i], y[i - 1] - delta, y[i - 1] + delta)
        return y

    # Limit both ways to anticipate a quick turn without always lagging behind it.
    y = (cap(values) + cap(values[::-1])[::-1]) / 2
    samples = np.linspace(0, t[-1], 201)
    peak = np.max(np.abs(np.diff(P.glide(t, y, samples, flat_ends=True)))) / samples[1]
    if peak > speed:
        y = y.mean() + (y - y.mean()) * speed / peak
    return y


def keyframes(file: str, start: float, end: float, kind: str, aspect: str = "16:9") -> tuple[list[dict], list[str]]:
    """Clip-relative keys for specs.Clip(smooth=True) and any framing warnings."""
    if not 0 <= start < end or not math.isfinite(end):
        raise ValueError("expected 0 <= start < end with finite times")
    frame = shots.Frame.of(aspect)
    length = end - start
    # Always include the middle of a dive or turn, where the view is widest.
    t = np.linspace(0, length, min(9, 2 * math.ceil(length / 3) + 1))
    notes = []
    try:
        nose = _headings(file, t + start, notes)
    except (OSError, RuntimeError, ValueError, IndexError, ArithmeticError, subprocess.SubprocessError) as exc:
        notes.append(f"Aircraft heading unavailable ({exc}). Using the recording's initial direction, yaw 0.")
        nose = np.zeros_like(t)

    yaw = _limited(t, nose, frame.limits[0])
    if np.max(np.abs(yaw - nose)) > 5:
        notes.append("Fast aircraft turn. The camera pans more slowly for comfort and may point away from the nose.")
    yaw -= 360 * round(yaw[0] / 360)
    pitch, fov = _FRAMING.get(kind, _FRAMING["generic"])
    u = t / length
    pitch = _limited(t, np.interp(u, [0, 0.5, 1], pitch), frame.limits[1])
    fov = np.interp(u, [0, 0.5, 1], fov) + (8 if frame.portrait else 0)
    return [{"t": round(float(s), 6), "yaw": round(float(y), 2), "pitch": round(float(p), 2),
             "fov": round(float(f), 2), "distortion": 0.6}
            for s, y, p, f in zip(t, yaw, pitch, fov)], notes
