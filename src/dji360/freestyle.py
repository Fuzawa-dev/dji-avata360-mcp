"""Bank and reframe a nose-led highlight without changing its heading or cut."""
from __future__ import annotations

import numpy as np

from . import draft, projection as P, shots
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


def _limit(t: np.ndarray, values: np.ndarray, speed: float, centre: float) -> np.ndarray:
    """Scale the excursion to fit the *eased* speed, keeping level roll at both cuts."""
    # Sample each interval separately, including the shortest one.
    at = np.linspace(t[:-1], t[1:], 33)
    curve = P.glide(t, values, at, flat_ends=True)
    peak = np.max(np.abs(np.diff(curve, axis=0) / np.diff(at, axis=0)))
    if peak > speed:
        return centre + (values - centre) * (speed / peak)
    return values


def shape(keys: list[dict], kind: str, style: str, intensity: float, aspect: str) -> list[dict]:
    """Return editable keys for Clip(smooth=True), starting from flightview.keyframes."""
    if style not in ("fpv", "freestyle"):
        raise ValueError("style must be fpv or freestyle")
    if not 0 <= intensity <= 1:
        raise ValueError("intensity must be between 0 and 1")
    width, height = draft.parse_ratio(aspect)
    frame = shots.Frame(width / height)
    if len(keys) < 3 or any(not {"t", "yaw", "pitch", "fov"}.issubset(k) for k in keys):
        raise ValueError("expected at least three nose keyframes with t, yaw, pitch and fov")
    views = [Keyframe.model_validate(k) for k in keys]
    t = np.array([v.t for v in views])
    if t[0] != 0 or np.any(np.diff(t) <= 0):
        raise ValueError("keyframe times must start at zero and increase")
    if intensity == 0:
        return [dict(k) for k in keys]

    # DJI yaw and bank are both positive to the left. Unwrap before measuring
    # turn rate so the +/-180 seam cannot reverse the lean. Never invent a turn
    # when flightview had to fall back to a constant heading.
    u = t / t[-1]
    yaw = np.unwrap([v.yaw for v in views], period=360)
    rate = np.gradient(yaw, t)
    bank = (15 if frame.portrait else 25) * np.tanh(rate / 12) * np.sin(np.pi * u)
    bank[0] = bank[-1] = 0
    strength = intensity * (0.45 if style == "fpv" else 1.0)
    roll = strength * _limit(t, bank, frame.limits[2], 0)

    def reframe(original, target, speed):
        move = P.glide([0, 0.5, 1], target, u, flat_ends=True)
        values = (1 - strength) * np.asarray(original) + strength * move
        return _limit(t, values, speed, values.mean())

    tilt, zoom = _MOVES.get(kind, _MOVES["generic"])
    if kind == "climb" and style == "fpv":
        # Keep looking down as the ground recedes. Blending flightview's
        # downward tilt with the freestyle reveal would cancel both moves.
        tilt, zoom = (-9, -29, -47), (69, 80, 90)
    pitch = reframe([v.pitch for v in views], tilt, frame.limits[1])
    fov = reframe([v.fov for v in views], np.asarray(zoom) + (8 if frame.portrait else 0), 24)
    return [dict(k, pitch=round(float(p), 3), roll=round(float(r), 3), fov=round(float(f), 3))
            for k, p, r, f in zip(keys, pitch, roll, fov)]
