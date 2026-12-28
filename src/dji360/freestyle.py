"""Bank and reframe a nose-led highlight without changing the source cut."""
from __future__ import annotations

import numpy as np

from . import draft, projection as P, shots
from .curves import MotionCurve, progress
from .specs import Keyframe

# Full-strength pitch and FOV at entry, apex and exit. Portrait gets the
# same extra vertical field as flightview so the narrow crop has room to bank.
_MOVES = {
    "turn":     ((-10, -24, -9), (79, 93, 75)),
    "dive":     ((-17, -52, -6), (79, 99, 78)),
    "climb":    ((-38, -20, -5), (63, 74, 86)),
    "low_fast": ((-9, -16, -6),  (83, 98, 72)),
    "cruise":   ((-23, -12, -6), (78, 65, 54)),
    "hover":    ((-30, -18, -9), (60, 62, 68)),
    "generic":  ((-14, -17, -6), (70, 84, 63)),
}

# Entry / apex / exit pitch and FOV, then bank gain. A preset changes the
# virtual camera, never the classification of the aircraft's actual move.
_PRESETS = {
    "carve":  ((-9, -22, -8), (76, 91, 74), 1.35),
    "dive":   ((-15, -56, -4), (76, 102, 77), 0.65),
    "reveal": ((-43, -21, 1), (65, 78, 88), 0.35),
    "rush":   ((-7, -14, -5), (83, 104, 70), 0.75),
}
PRESETS = ("auto", *_PRESETS)


def _speeds(t: np.ndarray, values: np.ndarray) -> np.ndarray:
    """Peak angular speed in each interval of the editable, eased path."""
    # Sample each interval separately, including the shortest one.
    at = np.linspace(t[:-1], t[1:], 33)
    curve = P.glide(t, values, at, flat_ends=True)
    return np.max(np.abs(np.diff(curve, axis=0) / np.diff(at, axis=0)), axis=0)


def _limit(t: np.ndarray, values: np.ndarray, speed: float, centre: float) -> np.ndarray:
    """Scale the excursion to fit the *eased* speed, keeping level roll at both cuts."""
    peak = _speeds(t, values).max()
    if peak > speed:
        return centre + (values - centre) * (speed / peak)
    return values


def align(keys: list[dict], peak: float, aspect: str) -> list[dict]:
    """Time the move's middle key to the action, sampling the nose at the new times."""
    t = np.array([k["t"] for k in keys], dtype=float)
    mid = len(t) // 2
    if len(t) < 3 or not 0 < peak < t[-1] or abs(t[mid] - peak) < 1e-6:
        return keys
    at = np.round(np.interp(t, [0, t[mid], t[-1]], [0, peak, t[-1]]), 6)
    if np.min(np.diff(at)) < 0.02:
        return keys  # too little time for a second editable key near the cut
    frame = shots.Frame.of(aspect)
    yaw = np.unwrap([k["yaw"] for k in keys], period=360)
    yaw = P.glide(t, yaw, at, flat_ends=True)
    yaw = _limit(at, yaw, frame.limits[0], yaw.mean())
    # Long takes must still take the short way across the yaw seam in Studio.
    yaw = yaw.mean() + (yaw - yaw.mean()) * min(1, 150 / max(1, np.max(np.abs(np.diff(yaw)))))
    out = [dict(k, t=float(s), yaw=round(float(y), 5)) for k, s, y in zip(keys, at, yaw)]
    for field, speed in (("pitch", frame.limits[1]), ("fov", 24)):
        values = np.array([k[field] for k in keys])
        for k, value in zip(out, _limit(at, values, speed, values.mean())):
            k[field] = round(float(value), 5)
    return out


def _flow(views: list[Keyframe], frame: shots.Frame, kind: str, preset: str, intensity: float,
          peak: float | None, curve: MotionCurve) -> list[dict]:
    """A nose-led arc with separate timing for bank, look direction and lens."""
    source = np.array([k.t for k in views])
    length = source[-1]
    # Give the two sides enough time to bank and recover. A peak right on a
    # cut still describes the footage, but shouldn't compress a whole move there.
    room = min(0.75, length * 0.2)
    anchored = peak is not None and room <= peak <= length - room
    middle = peak if anchored else length / 2
    intervals = max(4, min(12, int(length / 0.06)))
    left = int(np.clip(round(intervals * middle / length), 2, intervals - 2))
    t = np.round(np.r_[np.linspace(0, middle, left + 1),
                       np.linspace(middle, length, intervals - left + 1)[1:]], 6)
    t[-1] = length
    phase = progress(t / length, curve)
    if anchored:
        # Keep the measured action at the apex even on an asymmetric curve.
        # Within each half the user's Bezier still controls acceleration.
        phase = np.interp(phase, [0, phase[left], 1], [0, 0.5, 1])
    tilt, zoom, gain = _PRESETS[preset] if preset != "auto" else (*_MOVES.get(kind, _MOVES["generic"]), 1.0)

    # Look into the bend before the apex, then trail the nose briefly on
    # recovery. Warp only the heading samples, never the source playback.
    heading = np.unwrap([k.yaw for k in views], period=360)
    lead = np.sin(np.pi * phase) * (1.8 - 2.8 * phase) * min(0.6, length * 0.12) * intensity
    # Keep heading time strictly increasing even for vertical Bezier handles.
    lead *= min(1, 0.75 / max(0.75, -np.min(np.diff(lead) / np.diff(t))))
    yaw = P.glide(source, heading, t + lead, flat_ends=True)
    # Relieve the fastest intervals locally first. A sharp turn in the middle
    # shouldn't pull the entire shot's entrance and exit away from the nose.
    for _ in range(5):
        rates = _speeds(t, yaw)
        if rates.max() <= frame.limits[0]:
            break
        excess = np.diff(yaw) * (1 - frame.limits[0] / np.maximum(rates, frame.limits[0]))
        yaw[:-1] += 0.5 * excess
        yaw[1:] -= 0.5 * excess
    yaw = _limit(t, yaw, frame.limits[0], yaw.mean())
    # Studio unwraps consecutive keys by the short arc.
    yaw = yaw.mean() + (yaw - yaw.mean()) * min(1, 150 / max(1, np.max(np.abs(np.diff(yaw)))))

    # Rate, unlike absolute heading, preserves the direction through the
    # ±180 seam. A straight or missing heading cannot invent a bank.
    rate = np.gradient(heading, source)
    ahead = min(0.4, length * 0.09)
    anticipation = 0.8 * np.interp(t + ahead, source, rate) + 0.2 * np.interp(t - ahead, source, rate)
    envelope = P.glide([0, 0.18, 0.37, 0.62, 0.86, 1], [0, 0.66, 1, 0.71, 0.25, 0], phase)
    bank = (15 if frame.portrait else 25) * np.tanh(gain * anticipation / 12) * envelope
    roll = intensity * _limit(t, bank, frame.limits[2], 0)

    def reframe(field, target, apex, speed):
        original = P.glide(source, [getattr(k, field) for k in views],
                           np.interp(t, [0, middle, length], [0, length / 2, length]), flat_ends=True)
        move = P.glide([0, apex, 1], target, phase)
        values = (1 - intensity) * original + intensity * move
        return _limit(t, values, speed, values.mean())

    # The camera tilts through the action before the lens opens all the
    # way. The late closing of the lens carries momentum out of the bank.
    pitch = reframe("pitch", tilt, 0.5, frame.limits[1])
    fov = reframe("fov", np.asarray(zoom) + (8 if frame.portrait else 0), 0.62, 24)
    lens = P.glide(source, [k.distortion for k in views], t, flat_ends=True)
    return [dict(t=float(s), yaw=round(float(y), 5), pitch=round(float(p), 5), roll=round(float(r), 5),
                 fov=round(float(f), 5), distortion=round(float(d), 6))
            for s, y, p, r, f, d in zip(t, yaw, pitch, roll, fov, lens)]


def shape(keys: list[dict], kind: str, style: str, intensity: float, aspect: str, *,
          preset: str = "auto", peak: float | None = None, curve: MotionCurve | None = None) -> list[dict]:
    """Return editable keys for Clip(smooth=True), starting from flightview.keyframes."""
    if style not in ("fpv", "freestyle"):
        raise ValueError("style must be fpv or freestyle")
    if not 0 <= intensity <= 1:
        raise ValueError("intensity must be between 0 and 1")
    if preset not in PRESETS:
        raise ValueError(f"unknown camera preset, expected one of {PRESETS}")
    width, height = draft.parse_ratio(aspect)
    frame = shots.Frame(width / height)
    if len(keys) < 3 or any(not {"t", "yaw", "pitch", "fov"}.issubset(k) for k in keys):
        raise ValueError("expected at least three nose keyframes with t, yaw, pitch and fov")
    views = [Keyframe.model_validate(k) for k in keys]
    t = np.array([v.t for v in views])
    if t[0] != 0 or np.any(np.diff(t) <= 0):
        raise ValueError("keyframe times must start at zero and increase")
    if style == "freestyle" and curve is not None and intensity > 0:
        return _flow(views, frame, kind, preset, intensity, peak, curve)
    if peak is not None:
        keys = align(keys, peak, aspect)
        views = [Keyframe.model_validate(k) for k in keys]
        t = np.array([v.t for v in views])
    if intensity == 0:
        return [dict(k) for k in keys]

    # DJI yaw and bank are both positive to the left. Unwrap before measuring
    # turn rate so the +/-180 seam cannot reverse the lean. Never invent a turn
    # when flightview had to fall back to a constant heading.
    u = t / t[-1]
    if peak is not None and abs(t[len(t) // 2] - peak) < 1e-6:
        u = np.interp(t, [0, peak, t[-1]], [0, 0.5, 1])
    tilt, zoom = _MOVES.get(kind, _MOVES["generic"])
    gain = 1.0
    if style == "freestyle" and preset != "auto":
        tilt, zoom, gain = _PRESETS[preset]
    yaw = np.unwrap([v.yaw for v in views], period=360)
    rate = np.gradient(yaw, t)
    bank = (15 if frame.portrait else 25) * np.tanh(gain * rate / 12) * np.sin(np.pi * u)
    bank[0] = bank[-1] = 0
    strength = intensity * (0.45 if style == "fpv" else 1.0)
    roll = strength * _limit(t, bank, frame.limits[2], 0)

    def reframe(original, target, speed):
        move = P.glide([0, 0.5, 1], target, u, flat_ends=True)
        values = (1 - strength) * np.asarray(original) + strength * move
        return _limit(t, values, speed, values.mean())

    if kind == "climb" and style == "fpv":
        # Keep looking down as the ground recedes. Blending flightview's
        # downward tilt with the freestyle reveal would cancel both moves.
        tilt, zoom = (-9, -29, -47), (69, 80, 90)
    pitch = reframe([v.pitch for v in views], tilt, frame.limits[1])
    fov = reframe([v.fov for v in views], np.asarray(zoom) + (8 if frame.portrait else 0), 24)
    return [dict(k, pitch=round(float(p), 3), roll=round(float(r), 3), fov=round(float(f), 3))
            for k, p, r, f in zip(keys, pitch, roll, fov)]
