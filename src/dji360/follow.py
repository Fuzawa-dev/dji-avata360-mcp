"""Where a fixed subject (a lighthouse, a rock, a house) is, seen from the aircraft, through a clip.

Given the subject's yaw/pitch at three or more moments, find where it stands from the recorded GPS track, then
aim at it for the whole clip. The compass zero of the camera's attitude data is arbitrary, so it is solved for
along with the position. The small error left over at each sighting is spread over the time around it, so the
view passes exactly through every sighting. When the flight path does not pin the subject down (hovering, no
GPS, only two sightings, a moving subject), the view glides from sighting to sighting instead.

How the camera frames the subject is up to shots.py.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from . import projection as P, telemetry

STEP = 0.2  # seconds between samples of the path


@dataclass
class Sighting:
    t: float  # seconds into the file
    yaw: float
    pitch: float


def _wrap(a):
    return (np.asarray(a) + 180.0) % 360.0 - 180.0


def _bearing(params, pos, ref: float) -> np.ndarray:
    """DJI yaw at which a subject at (north, east) shows up from each position."""
    north, east, psi = params
    return ref + psi - np.degrees(np.arctan2(east - pos[:, 1], north - pos[:, 0]))


def _locate(flight: telemetry.FlightPath, ref: float, sights: list[Sighting]) -> tuple | None:
    """(north, east, height, compass offset, rms error in degrees), or None if the track does not tell."""
    pos = flight.at(np.array([s.t for s in sights]))
    yaw = np.array([s.yaw for s in sights])
    if len(sights) < 3 or np.ptp(pos[:, 0]) + np.ptp(pos[:, 1]) < 5:
        return None
    prior = flight.compass_offset()

    def cost(x) -> np.ndarray:
        r = _wrap(_bearing(x, pos, ref) - yaw) / 2.0  # sightings are good to about 2 degrees
        return r if prior is None else np.append(r, _wrap(x[2] - prior) / 60.0)

    starts = []
    for psi in np.arange(0.0, 360.0, 3.0):
        az = np.radians(ref + psi - yaw)
        A = np.column_stack([-np.sin(az), np.cos(az)])
        xy = np.linalg.lstsq(A, A[:, 0] * pos[:, 0] + A[:, 1] * pos[:, 1], rcond=None)[0]
        x = np.array([xy[0], xy[1], psi])
        starts.append((float((cost(x) ** 2).sum()), tuple(x)))
    best = None
    for _, x in sorted(starts)[:6]:
        x, lam = np.array(x), 1e-2
        c = float((cost(x) ** 2).sum())
        for _ in range(60):  # Levenberg-Marquardt
            r = cost(x)
            J = np.column_stack([(cost(x + h) - r) / h.sum() for h in np.diag([0.01, 0.01, 0.01])])
            H = J.T @ J
            step = np.linalg.lstsq(H + lam * np.diag(np.diag(H) + 1e-9), -J.T @ r, rcond=None)[0]
            cn = float((cost(x + step) ** 2).sum())
            if cn < c:
                done = c - cn < 1e-9
                x, c, lam = x + step, cn, lam / 3
                if done:
                    break
            else:
                lam *= 4
                if lam > 1e9:
                    break
        if best is None or c < best[0]:
            best = (c, x)
    x = best[1]
    rms = float(np.sqrt(np.mean(_wrap(_bearing(x, pos, ref) - yaw) ** 2)))
    dist = np.hypot(x[0] - pos[:, 0], x[1] - pos[:, 1])
    if rms > 5 or dist.min() < 2 or dist.max() > 3000:
        return None
    up = pos[:, 2] + dist * np.tan(np.radians([s.pitch for s in sights]))
    return x[0], x[1], float(np.average(up, weights=1 / dist ** 2)), x[2], rms


@dataclass
class Track:
    """The subject's direction (DJI yaw/pitch) at times t (seconds into the file), and, when the flight path
    could be used, the geometry around it."""
    t: np.ndarray
    yaw: np.ndarray
    pitch: np.ndarray
    distance: np.ndarray | None = None  # metres, straight line
    ground: np.ndarray | None = None  # metres, horizontal
    course: np.ndarray | None = None  # DJI yaw of the direction of travel
    speed: np.ndarray | None = None  # m/s, horizontal
    turn: np.ndarray | None = None  # rad/s, + = turning left
    report: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _smooth(x: np.ndarray, sigma: float, step: float) -> np.ndarray:
    r = max(1, int(3 * sigma / step))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) * step / sigma) ** 2)
    return np.convolve(np.pad(x, r, mode="edge"), k / k.sum(), "valid")


def aim(path: str, start: float, end: float, sights: list[Sighting]) -> Track:
    sights = sorted(sights, key=lambda s: s.t)
    ts = np.array([s.t for s in sights])
    if np.any(np.diff(ts) < 0.05):
        raise ValueError("sightings must be at different times")
    n = max(2, int(math.ceil((end - start) / STEP)) + 1)
    t = np.linspace(start, end, n)
    seen_yaw = np.degrees(np.unwrap(np.radians([s.yaw for s in sights])))
    seen_pitch = np.array([s.pitch for s in sights])
    track = Track(t, P.glide(ts, seen_yaw, t), P.glide(ts, seen_pitch, t), report={"method": "between sightings"})

    att, flight = telemetry.Attitude.of(path), telemetry.FlightPath.of(path)
    found = _locate(flight, att.ref_heading, sights) if flight else None
    if found:
        north, east, up, psi, rms = found

        def model(when) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
            pos = flight.at(when)
            d = np.hypot(north - pos[:, 0], east - pos[:, 1])
            return (_bearing((north, east, psi), pos, att.ref_heading),
                    np.degrees(np.arctan2(up - pos[:, 2], d)), d)

        # one continuous yaw through the clip and all sightings, then pull it onto the sightings
        fine = np.arange(min(start, ts[0]), max(end, ts[-1]) + 0.05, 0.05)
        fy, fp, _ = model(fine)
        fy = np.degrees(np.unwrap(np.radians(fy)))
        at_seen = np.interp(ts, fine, fy)
        fix_yaw = _wrap(seen_yaw - at_seen)
        fix_pitch = seen_pitch - np.interp(ts, fine, fp)
        yaw_m = np.interp(t, fine, fy) + P.glide(ts, fix_yaw, t)
        pitch_m = np.interp(t, fine, fp) + P.glide(ts, fix_pitch, t)
        inside = (t >= ts[0]) & (t <= ts[-1])
        if not inside.any() or np.abs(_wrap(yaw_m - track.yaw)[inside]).max() < 60:
            pos = flight.at(t)
            ground = model(t)[2]
            v = np.gradient(pos[:, :2], t, axis=0)
            speed = np.hypot(v[:, 0], v[:, 1])
            course = np.degrees(np.unwrap(np.arctan2(_smooth(v[:, 1], 0.4, STEP), _smooth(v[:, 0], 0.4, STEP))))
            course = att.ref_heading + psi - course
            turn = _smooth(np.gradient(np.radians(course), t), 0.5, STEP) * np.clip((speed - 2) / 2, 0, 1)
            track = Track(t, yaw_m, pitch_m, np.hypot(ground, up - pos[:, 2]), ground, course, speed, turn,
                          {"method": "flight path", "fit_error_deg": round(rms, 1),
                           "distance_m": [round(float(ground.min())), round(float(ground.max()))]})
        else:
            track.warnings.append("the sightings and the flight path disagree; add sightings in between")
    if track.distance is not None:
        if start < ts[0] - 3 or end > ts[-1] + 3:
            track.warnings.append(f"the subject's direction outside {ts[0]:.1f}-{ts[-1]:.1f}s is an estimate; add a "
                                  "sighting near the start and the end of the clip")
    else:
        if start < ts[0] - 1 or end > ts[-1] + 1:
            track.warnings.append(f"outside {ts[0]:.1f}-{ts[-1]:.1f}s the view stays on the first or last sighting")
        if len(sights) < 3:
            track.warnings.append("give three or more sightings so that the flight path can be used")
    track.pitch = np.clip(track.pitch, -90, 90)
    return track
