"""Find a fixed subject through a stretch of footage from one mark: where it is at one moment.

The subject is followed frame to frame by template matching in a small undistorted view that is re-centred on it
every step, so it never has to cross a seam or the fisheye's edges. Each match is pulled back onto the first view of
the subject when it still looks like it, which stops the slow drift of a template that renews itself.

Then the flight path checks the result: a fixed subject seen from a moving aircraft has to fit one position on the
ground. Matches that do not fit (the template slid onto a cliff in front of the subject, say) are dropped, and the
stretches where the subject could not be found again are searched once more around where the fit puts it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Iterable

import cv2
import numpy as np

from . import follow, media, projection as P, telemetry

SIZE, FOV, PATCH = 256, 40.0, 48  # search view in pixels and degrees, template in pixels (about 7.5 degrees)
STEP = 0.25  # seconds between frames
MIN_SCORE = 0.6  # normalised cross-correlation that counts as a match
GATE = 6.0  # degrees a match may land from where the subject was expected

Render = Callable[[np.ndarray, float, float, float], np.ndarray]  # (frame, time, yaw, pitch) -> grey view


def pixel_direction(yaw: float, pitch: float, u: float, v: float, fov: float = FOV, size: int = SIZE) -> tuple[float, float]:
    """DJI yaw/pitch of pixel (u, v) in a square undistorted view centred on yaw/pitch."""
    h = math.tan(math.radians(fov) / 2)
    c = np.array([((u + 0.5) / size * 2 - 1) * h, (1 - (v + 0.5) / size * 2) * h, 1.0])
    w = (c / np.linalg.norm(c)) @ P._rot(yaw, pitch, 0).T
    return -math.degrees(math.atan2(w[0], w[2])), math.degrees(math.asin(float(np.clip(w[1], -1, 1))))


def footage_renderer(path: str) -> Render:
    att = telemetry.Attitude.of(path)
    clahe = cv2.createCLAHE(2.0, (4, 4))

    def render(raw: np.ndarray, t: float, yaw: float, pitch: float) -> np.ndarray:
        maps = P.view_lens_maps(P.View(yaw, pitch, 0, FOV, 0), att.cam_matrix(t), att.ref_heading, SIZE, SIZE,
                                raw.shape[1], raw.shape[0], att.rig, att.body_rate(t))
        return clahe.apply(cv2.cvtColor(P.remap_dual(raw, maps), cv2.COLOR_RGB2GRAY))

    return render


def _centre(img: np.ndarray, k: int) -> np.ndarray:
    k = int(np.clip(k // 2 * 2, 16, SIZE // 2))
    return img[SIZE // 2 - k // 2:SIZE // 2 + k // 2, SIZE // 2 - k // 2:SIZE // 2 + k // 2].copy()


def _match(img: np.ndarray, tpl: np.ndarray, scales: Iterable[float]) -> tuple[float, tuple[float, float], float]:
    """Best (score, centre pixel, scale) of the template in the image."""
    best = (-2.0, (SIZE / 2, SIZE / 2), 1.0)
    for s in scales:
        k = max(8, int(round(tpl.shape[0] * s)))
        t = cv2.resize(tpl, (k, k), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
        if k >= img.shape[0]:
            continue
        _, score, _, at = cv2.minMaxLoc(cv2.matchTemplate(img, t, cv2.TM_CCOEFF_NORMED))
        if score > best[0]:
            best = (float(score), (at[0] + k / 2 - 0.5, at[1] + k / 2 - 0.5), s)
    return best


def _follow(frames: Iterable[tuple[float, np.ndarray]], render: Render, t0: float, yaw0: float, pitch0: float,
            expect: Callable[[float], tuple[float, float, float]] | None) -> dict[float, tuple[float, float, float]]:
    """Track outward from the mark through `frames` (in order away from t0): {time: (yaw, pitch, score)} of matches.

    Without `expect` the next position is guessed from the last two and the run stops after a second without a
    match; with it, every frame is searched around the expected position."""
    found: dict[float, tuple[float, float, float]] = {}
    hist = [(t0, yaw0, pitch0)]
    tpl = ref = None
    scale, last = 1.0, t0
    for t, raw in frames:
        if tpl is None:
            if abs(t - t0) > STEP:
                continue
            tpl = _centre(render(raw, t, yaw0, pitch0), PATCH)
            ref = tpl.copy()
            continue
        gate = GATE
        if expect:
            ey, ep, gate = expect(t)
            guess = (hist[-1][1] + follow._wrap(ey - hist[-1][1]), ep)
        else:
            (ta, ya, pa), (tb, yb, pb) = hist[-2] if len(hist) > 1 else hist[-1], hist[-1]
            dt = (tb - ta) or 1.0
            guess = (yb + follow._wrap(yb - ya) / dt * (t - tb), pb + (pb - pa) / dt * (t - tb))
        gone = abs(t - last)
        img = render(raw, t, *guess)
        score, at, s = _match(img, tpl, (0.94, 1.0, 1.06) if gone < 1 else (0.85, 0.92, 1.0, 1.08, 1.16))
        y, p = pixel_direction(*guess, *at)
        y = guess[0] + follow._wrap(y - guess[0])
        if score < MIN_SCORE or math.hypot((y - guess[0]) * math.cos(math.radians(p)), p - guess[1]) > gate:
            if not expect and gone > 1.0:
                break
            continue
        view = render(raw, t, y, p)
        # pull back onto the first look of the subject, if it is still recognisable nearby
        win = view[SIZE // 2 - 60:SIZE // 2 + 60, SIZE // 2 - 60:SIZE // 2 + 60]
        best = None
        for f in (0.93, 1.0, 1.07):
            k = int(np.clip(round(PATCH * scale * s * f / 2) * 2, 16, 110))
            if k >= win.shape[0]:
                continue
            rt = cv2.resize(ref, (k, k), interpolation=cv2.INTER_AREA if k < PATCH else cv2.INTER_LINEAR)
            _, mx, _, loc = cv2.minMaxLoc(cv2.matchTemplate(win, rt, cv2.TM_CCOEFF_NORMED))
            cx, cy = loc[0] + k / 2 - 0.5 + SIZE // 2 - 60, loc[1] + k / 2 - 0.5 + SIZE // 2 - 60
            if abs(cx - SIZE / 2) <= 12 and abs(cy - SIZE / 2) <= 12 and (best is None or mx > best[0]):
                best = (mx, cx, cy, k / PATCH)
        if best and best[0] > 0.6:
            y, p = pixel_direction(y, p, best[1], best[2])
            scale = best[3]
            view = render(raw, t, y, p)
        else:
            scale *= s
        found[t] = (y, p, score)
        hist.append((t, y, p))
        last = t
        tpl = _centre(view, int(round(PATCH * s)))
    return found


@dataclass
class Fit:
    north: float
    east: float
    up: float
    psi: float
    rms: float
    flight: telemetry.FlightPath
    ref: float

    def at(self, t) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Yaw, pitch and distance (m) of the subject at times t."""
        pos = self.flight.at(np.atleast_1d(t))
        d = np.hypot(self.north - pos[:, 0], self.east - pos[:, 1])
        return (follow._bearing((self.north, self.east, self.psi), pos, self.ref),
                np.degrees(np.arctan2(self.up - pos[:, 2], d)), np.hypot(d, self.up - pos[:, 2]))

    def residuals(self, pts: np.ndarray) -> np.ndarray:
        y, p, _ = self.at(pts[:, 0])
        return np.hypot(follow._wrap(y - pts[:, 1]) * np.cos(np.radians(pts[:, 2])), p - pts[:, 2])

    def tolerance(self, t) -> np.ndarray:
        """How far (degrees) a true sighting may sit from the fit: a few metres of error in the subject's
        position matter more up close."""
        return 2.5 + np.degrees(3.0 / np.maximum(self.at(t)[2], 3.0))


def _fit(flight: telemetry.FlightPath | None, ref: float, pts: np.ndarray, t0: float) -> Fit | None:
    """Place the subject from the matches nearest the mark first, then from every match that agrees."""
    if flight is None or len(pts) < 6:
        return None
    best = None
    keep = pts
    for span in (4.0, 8.0, 16.0, 1e9):
        near = keep[np.abs(keep[:, 0] - t0) <= span]
        if len(near) < 6:
            continue
        near = near[np.linspace(0, len(near) - 1, min(len(near), 80)).astype(int)]
        f = follow._locate(flight, ref, [follow.Sighting(*q) for q in near])
        if f is None:
            continue
        best = Fit(*f, flight=flight, ref=ref)
        keep = pts[best.residuals(pts) < best.tolerance(pts[:, 0]) + 1]
    return best


@dataclass
class Result:
    times: np.ndarray  # every frame looked at
    seen: dict[float, tuple[float, float, float]]  # matches that agree with the fit: time -> yaw, pitch, score
    fit: Fit | None
    warnings: list[str] = field(default_factory=list)

    def direction(self, t: float) -> tuple[float, float, bool]:
        """Yaw, pitch at t, and whether the subject was actually seen near then."""
        ts = np.array(sorted(self.seen))
        near = len(ts) and np.abs(ts - t).min() <= 0.6
        if self.fit is not None and not near:
            y, p, _ = self.fit.at(t)
            return float(y[0]), float(p[0]), False
        i = int(np.abs(ts - t).argmin())
        y, p, _ = self.seen[ts[i]]
        return y, p, bool(near)

    def lost(self, start: float, end: float, min_gap: float = 0.8) -> list[tuple[float, float]]:
        ts = [start - STEP] + sorted(self.seen) + [end + STEP]
        return [(round(max(start, a), 1), round(min(end, b), 1)) for a, b in zip(ts[:-1], ts[1:]) if b - a > min_gap]

    def sightings(self, count: int) -> list[follow.Sighting]:
        """`count` matches spread over the stretch, the first and last included."""
        ts = np.array(sorted(self.seen))
        if not len(ts):
            return []
        picked = []
        for x in np.linspace(ts[0], ts[-1], max(2, count)):
            t = float(ts[np.abs(ts - x).argmin()])
            if t not in picked:
                picked.append(t)
        return [follow.Sighting(round(t, 2), round(float(self.seen[t][0]), 1), round(float(self.seen[t][1]), 1))
                for t in picked]


def track(path: str, t0: float, yaw0: float, pitch0: float, start: float, end: float,
          render: Render | None = None, frames=None) -> Result:
    """Follow the subject marked at (t0, yaw0, pitch0) from `start` to `end` (seconds into the file)."""
    if not start <= t0 <= end:
        raise ValueError(f"the mark's time {t0:g} is outside {start:g}-{end:g}")
    render = render or footage_renderer(path)
    att = telemetry.Attitude.of(path) if path else None
    frames = frames or (lambda a, b, backward: media.dual_fisheye_frames(path, a, b, STEP, backward=backward,
                                                                         lag=att.lag))
    flight = telemetry.FlightPath.of(path) if path else None
    ref = att.ref_heading if att else 0.0

    def both(expect):
        seen = _follow(frames(t0, end, False), render, t0, yaw0, pitch0, expect)
        seen.update(_follow(frames(start, t0, True), render, t0, yaw0, pitch0, expect))
        seen[t0] = (yaw0, pitch0, 1.0)
        return seen

    seen = both(None)
    pts = np.array([(t, y, p) for t, (y, p, _) in sorted(seen.items())])
    fit = _fit(flight, ref, pts, t0)
    warnings = []
    if fit is not None:
        def expect(t: float) -> tuple[float, float, float]:
            y, p, _ = fit.at(t)
            return float(y[0]), float(p[0]), float(fit.tolerance(t)[0]) + 2

        again = both(expect)
        pts = np.array([(t, y, p) for t, (y, p, _) in sorted(again.items())])
        inliers = pts
        for _ in range(3):  # refit on the matches that agree, so that wrong ones do not bend the fit
            fit = _fit(flight, ref, inliers, t0) or fit
            ok = fit.residuals(pts) < fit.tolerance(pts[:, 0])
            if ok.sum() < 6 or len(inliers) == ok.sum():
                break
            inliers = pts[ok]
        seen = {q[0]: again[q[0]] for q, k in zip(pts, ok) if k}
    elif flight is None:
        warnings.append("no flight path in this file: the matches could not be checked; look at the sheet")
    else:
        warnings.append("the matches do not fit one fixed position (subject moving, aircraft hovering, or the "
                        "template slid onto something else); look at the sheet")
    times = np.arange(start, end + 1e-6, STEP)
    result = Result(times, seen, fit, warnings)
    lost = result.lost(start, end)
    if sum(b - a for a, b in lost) > 0.5 * (end - start):
        warnings.append("the subject was found for less than half of the stretch; mark it again at a moment when it "
                        "is clearly visible and not behind anything")
    return result
