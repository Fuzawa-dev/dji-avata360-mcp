"""Find an action apex in source seconds, using the 10 Hz flight path."""
from __future__ import annotations

import math
import subprocess
from functools import lru_cache

import numpy as np

from . import follow, telemetry


@lru_cache(maxsize=64)
def _signals(source: tuple, proxy: tuple | None) -> tuple[np.ndarray, np.ndarray, dict] | None:
    """Cache only small motion curves. Both source stamps invalidate a replaced recording."""
    flight = telemetry.FlightPath.of(source[0])
    if flight is None:
        return None
    t, pos = np.asarray(flight.t, float), np.asarray(flight.pos, float)
    if (t.ndim != 1 or len(t) < 7 or pos.shape != (len(t), 3) or not np.isfinite(t).all()
            or not np.isfinite(pos).all() or np.any(np.diff(t) <= 0)):
        return None
    dt = np.diff(t)
    velocity = np.diff(pos, axis=0) / dt[:, None]
    # FlightPath already bridges GPS resets. Exclude their neighbourhood as
    # well as unbridged jumps, dropouts and vertical sensor discontinuities.
    bad = (dt > 0.25) | (np.hypot(*velocity[:, :2].T) > 30) | (np.abs(velocity[:, 2]) > 16)
    unsafe = np.r_[t[:-1][bad], t[1:][bad], getattr(flight, "jumps", [])]
    safe = np.ones(len(t), dtype=bool)
    for sec in unsafe:
        a, b = np.searchsorted(t, [sec - 1.25, sec + 1.25])
        safe[a:b] = False
    safe[:3] = safe[-3:] = False

    def smooth(values):
        return follow._smooth(values, 0.2, 0.1)

    north, east, up = (smooth(v) for v in np.gradient(pos, t, axis=0).T)
    speed = np.hypot(north, east)
    # Angular velocity of the horizontal velocity vector. No angle wrap at
    # north, and no arbitrary heading swing when the aircraft hovers.
    turn = np.abs(north * np.gradient(east, t) - east * np.gradient(north, t)) / np.maximum(speed**2, 4)
    turn = smooth(np.degrees(turn) * np.clip((speed - 1.5) / 2, 0, 1)) / 40
    dive, climb = np.maximum(-up, 0) / 7, np.maximum(up, 0) / 7
    rush = speed / 18
    # A steady cruise alone shouldn't outweigh a sharp turn or a pull-up.
    action = np.maximum.reduce([turn, dive, climb, rush * 0.55])
    return t, safe, {"turn": turn, "orbit": turn, "dive": dive, "climb": climb,
                     "low_fast": rush, "cruise": rush, "generic": action}


def detect(file: str, start: float, end: float, kind: str) -> dict | None:
    """Return an observed local maximum in [start, end), or None for unreliable/flat data."""
    if not 0 <= start < end or not math.isfinite(end) or kind == "hover":
        return None
    try:
        data = _signals(*telemetry.source_stamps(file))
    except (OSError, ValueError, IndexError, KeyError, RuntimeError, ArithmeticError, subprocess.SubprocessError):
        return None
    if data is None:
        return None
    t, safe, signals = data
    curve = signals.get(kind, signals["generic"])
    a, b = np.searchsorted(t, [start, end])
    if b - a < 3:
        return None
    available = np.flatnonzero(safe[a:b]) + a
    if len(available) < 3 or np.ptp(curve[available]) < 0.005:
        return None
    # Never manufacture a peak at a crop boundary or the edge of a GPS gap.
    candidates = available[(curve[available] >= curve[available - 1]) &
                           (curve[available] >= curve[available + 1]) & (curve[available] >= 0.1)]
    if not len(candidates):
        return None
    i = max(candidates, key=lambda j: (round(float(curve[j]), 6), -abs(t[j] - (start + end) / 2)))
    return {"time": round(float(t[i]), 6), "strength": round(min(1.0, float(curve[i])), 4)}
