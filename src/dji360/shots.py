"""How the virtual camera frames things: shot styles around a fixed subject, comfort limits, transitions.

Styles place the subject at a point of the frame and move that point through the shot, the way an editor
leaves room ahead of a flyby and turns to look back after it. Numbers are starting points from 360 reframing
guides, checked against DJI Studio's render.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from . import follow, projection as P
from .curves import MotionCurve, progress

STYLES = ("center", "flyby", "reveal", "orbit")
ZOOM = {"center": 0.0, "flyby": 0.4, "reveal": 0.4, "orbit": 0.0}  # how much the view widens as the subject nears
MAX_FOV = 150.0  # automatic widening stops here (DJI Studio renders up to 170, and breaks at 180)


@dataclass
class Frame:
    """Width / height of the output and what follows from it."""
    ratio: float

    @classmethod
    def of(cls, aspect: str) -> "Frame":
        a, b = (float(x) for x in aspect.replace("/", ":").split(":"))
        return cls(a / b)

    @property
    def portrait(self) -> bool:
        return self.ratio < 1

    @property
    def limits(self) -> tuple[float, float, float]:
        """Comfortable yaw, pitch and roll speeds, degrees per second. A pan crosses a narrow frame faster."""
        return (24.0, 30.0, 16.0) if self.portrait else (35.0, 30.0, 22.0)

    def lead(self, broadside: bool = False) -> float:
        """How far off centre a subject sits to leave room ahead, as a fraction of the frame's width."""
        return (0.13 if broadside else 0.09) if self.portrait else (0.20 if broadside else 0.15)


def off_centre(fraction: float | np.ndarray, fov: float | np.ndarray, frame_ratio: float,
               distortion: float = 1.0) -> np.ndarray:
    """Angle from the view's centre (degrees) at which a direction shows `fraction` of the half-width off centre."""
    r = np.asarray(fraction) * frame_ratio * np.tan(np.radians(np.asarray(fov)) / 2)
    phi = np.arctan(r)
    return np.degrees(phi + np.arcsin(np.clip(r * distortion / np.sqrt(1 + r * r), -1, 1)))


def _ramp(x: np.ndarray, a: float, b: float) -> np.ndarray:
    u = np.clip((x - a) / max(1e-6, b - a), 0, 1)
    return u * u * (3 - 2 * u)


def _within(target: np.ndarray, slack: np.ndarray, step: float, sigma: float = 0.5) -> np.ndarray:
    """The smoothest path that stays within `slack` of `target`."""
    y = target.copy()
    for _ in range(30):
        y = follow._smooth(y, sigma, step)
        y = np.clip(y, target - slack, target + slack)
    return y


@dataclass
class Shot:
    keyframes: list[P.Keyframe]
    report: dict
    subject: tuple[np.ndarray, np.ndarray, np.ndarray]  # t from the clip's in point, yaw, pitch


def follow_shot(path: str, start: float, end: float, sights: list[follow.Sighting], aspect: str = "16:9",
                style: str = "center", fov: float = 60.0, fov_end: float | None = None, zoom: float | None = None,
                distortion: float = 1.0, roll: float = 0.0, bank: float = 0.0, look_back: bool = True,
                yaw_offset: float = 0.0, pitch_offset: float = 0.0) -> Shot:
    tr = follow.aim(path, start, end, sights)
    frame = Frame.of(aspect)
    t, step = tr.t, tr.t[1] - tr.t[0]
    warnings = list(tr.warnings)
    geometry = tr.distance is not None
    if style not in STYLES:
        raise ValueError(f"style must be one of {STYLES}")
    if style != "center" and not geometry:
        warnings.append(f"'{style}' needs the flight path; the subject is kept in the centre instead")
        style = "center"
    report = {**tr.report, "style": style}

    # field of view: an explicit zoom, or wider as the subject comes closer
    k = ZOOM[style] if zoom is None else zoom
    if fov_end is not None:
        view = fov + (fov_end - fov) * _ramp(t, start, end)
    elif k > 0 and geometry:
        d = np.maximum(tr.distance, 1.0)
        view = np.degrees(2 * np.arctan(np.tan(np.radians(fov) / 2) * (d[0] / d) ** k))
        view = np.clip(view, max(20.0, fov * 0.6), min(MAX_FOV, max(fov, 95.0)))
    else:
        view = np.full_like(t, fov)

    yaw = tr.yaw + yaw_offset
    pitch = tr.pitch + pitch_offset
    if style != "center":
        i0 = int(np.argmin(tr.distance))
        t0 = t[i0]
        T = float(np.clip(tr.ground[i0] / max(tr.speed[i0], 1.0), 1.5, 8.0))
        side = 1.0 if follow._wrap(tr.yaw[i0] - tr.course[i0]) > 0 else -1.0  # + = subject left of the course
        report["closest_pass"] = {"t": round(float(t0), 1), "distance_m": round(float(tr.distance[i0])),
                                  "subject_side": "left" if side > 0 else "right"}
        if style == "orbit":
            lead = np.full_like(t, frame.lead() * 0.4)
        else:
            lead = frame.lead() + (frame.lead(True) - frame.lead()) * _ramp(t, t0 - T, t0)
            if look_back:
                lead = lead * (1 - _ramp(t, t0, t0 + 0.8 * T))
        # subject on its own side of the frame, so the frame leans towards the flight path
        target = yaw - side * off_centre(2 * lead, view, frame.ratio, distortion)
        yaw = _within(target, off_centre(0.16, view, frame.ratio, distortion), step)
        pitch = _within(pitch, off_centre(0.12, view, 1.0, distortion), step)
        if style in ("flyby", "reveal") and not look_back and t0 < end:
            # let the subject go: the turn slows to a stop shortly after the closest pass
            j = int(np.searchsorted(t, t0 + 0.3 * T))
            if j < len(t) - 1:
                v0 = (yaw[j] - yaw[j - 1]) / step if j > 0 else 0.0
                yaw[j:] = yaw[j] + v0 * 0.5 * (1 - np.exp(-(t[j:] - t[j]) / 0.5))
                pitch[j:] = pitch[j]
        if style == "reveal":
            # look down along the flight path for a moment, then turn up onto the subject
            y0 = follow._smooth(tr.course, 1.0, step)
            p0 = -55.0
            speed = frame.limits[0] * 0.85

            def turn_from(when: float) -> float:
                dy = follow._wrap(np.interp(when, t, yaw) - np.interp(when, t, y0))
                angle = math.hypot(dy, np.interp(when, t, pitch) - p0)
                return float(np.clip(1.5 * angle / speed, 1.5, 8.0))  # smoothstep peaks at 1.5x its mean speed

            latest = float(np.clip(t0 - 0.5 * T, min(start + 2.0, end - 1.0), end - 1.0))

            def blend(done_by: float, dur: float) -> tuple[np.ndarray, np.ndarray]:
                at, base = float(np.interp(done_by, t, yaw)), float(np.interp(done_by, t, y0))
                y = yaw - (at - (base + float(follow._wrap(at - base))))  # same turn: the blend takes the short way
                w = _ramp(t, done_by - dur, done_by)
                return y * w + y0 * (1 - w), pitch * w + p0 * (1 - w)

            done_by = min(latest, start + 0.5 + turn_from(latest))
            for _ in range(4):
                done_by = min(latest, start + 0.5 + turn_from(done_by))
            dur = min(turn_from(done_by), done_by - start - 0.4)
            for _ in range(3):  # the turn adds to the tracking: slow down until it is comfortable
                ry, rp = blend(done_by, dur)
                fast = max(float(np.abs(np.gradient(ry, t)).max()) / frame.limits[0],
                           float(np.abs(np.gradient(rp, t)).max()) / frame.limits[1])
                if fast <= 1:
                    break
                dur *= fast * 1.05
                done_by = min(latest, start + 0.5 + dur)
                dur = min(dur, done_by - start - 0.4)
            yaw, pitch = blend(done_by, dur)
            report["reveal"] = [round(float(done_by - dur), 1), round(float(done_by), 1)]

    tilt = np.full_like(t, roll)
    if bank:
        if geometry:
            lean = np.degrees(np.arctan(tr.speed * tr.turn / 9.81)) * 0.75
            cap = 15.0 if frame.portrait else 25.0
            tilt = roll + bank * follow._smooth(np.clip(lean, -cap, cap), 0.35, step)
        else:
            warnings.append("bank needs the flight path; the horizon is kept level")

    pitch = np.clip(pitch, -90, 90)
    yaw = yaw - 360 * round(yaw[0] / 360)
    report.update(comfort(t, yaw, pitch, tilt, frame, warnings))
    if warnings:
        report["warnings"] = warnings
    kfs = P.linear_keyframes(t - start, yaw, pitch, tilt, view, np.full_like(t, distortion))
    return Shot(kfs, report, (t - start, tr.yaw, tr.pitch))


def comfort(t: np.ndarray, yaw: np.ndarray, pitch: np.ndarray, roll: np.ndarray, frame: Frame,
            warnings: list[str]) -> dict:
    """Peak turning speeds, with a warning where they pass what is comfortable for this frame."""
    rates = [np.abs(np.gradient(yaw, t)) * np.cos(np.radians(pitch)), np.abs(np.gradient(pitch, t)),
             np.abs(np.gradient(roll, t))]
    out = {}
    for name, r, limit in zip(("yaw", "pitch", "roll"), rates, frame.limits):
        out[f"max_{name}_deg_per_s"] = round(float(r.max()), 1)
        if r.max() > limit:
            warnings.append(f"{name} turns {r.max():.0f} deg/s near t={t[r.argmax()]:.1f}s, more than the comfortable "
                            f"{limit:.0f} for {'a vertical' if frame.portrait else 'a horizontal'} frame; widen the "
                            "view, shorten the clip or move the sightings")
    return out


# ---------------------------------------------------------------- transitions at a cut

TRANSITIONS = {"whip": 0.4, "planet": 1.0, "roll": 0.8}  # default length on each side of the cut, seconds


def _sample(kfs: list[P.Keyframe], length: float, step: float = 1 / 30) -> tuple[np.ndarray, np.ndarray]:
    t = np.linspace(0, length, max(2, int(round(length / step)) + 1))
    v = [P.view_at(kfs, x) for x in t]
    return t, np.array([[x.yaw, x.pitch, x.roll, x.fov, x.distortion] for x in v])


def _spin(u: np.ndarray) -> np.ndarray:
    """Angle covered while speeding up from rest to 1 along smoothstep, over u in 0..1 (ends at 0.5)."""
    return u ** 3 - u ** 4 / 2


def _outside(keys: list[P.Keyframe], start: float, end: float) -> list[P.Keyframe]:
    """Keep original easing outside a roll. Only a truncated nonlinear span needs resampling."""
    original = sorted(keys, key=lambda k: k.t)
    times = [k.t for k in original]
    knots = [P.Keyframe(start, P.view_at(original, start), P.LINEAR)]
    knots.extend(k for k in original if start < k.t < end)
    knots.append(P.Keyframe(end, P.view_at(original, end), P.LINEAR))
    out = []
    indices = np.searchsorted(times, [k.t for k in knots[:-1]], side="right")
    for left, right, i in zip(knots, knots[1:], indices):
        if i == 0 or i == len(original):
            out.append(P.Keyframe(left.t, left.view, P.LINEAR))
            continue
        ease = original[i - 1].ease
        if ease not in (2, 3, 4) or (left.t == times[i - 1] and right.t == times[i]):
            out.append(P.Keyframe(left.t, left.view, ease))
            continue
        t = np.linspace(left.t, right.t, max(2, math.ceil((right.t - left.t) * 60) + 1))
        views = [P.view_at(original, x) for x in t]
        values = np.array([[v.yaw, v.pitch, v.roll, v.fov, v.distortion] for v in views])
        out.extend(P.linear_keyframes(t, *values.T, tolerance=.015, anchors=[left, right])[:-1])
    return out + [knots[-1]]


def _flow_roll(a: list[P.Keyframe], a_len: float, b: list[P.Keyframe], b_len: float,
               d: float, curve: MotionCurve) -> tuple[list[P.Keyframe], list[P.Keyframe]]:
    """Mirror one acceleration profile around the cut, with a small loop of the optical axis."""
    u = np.linspace(0, 1, max(12, math.ceil(60 * d)) + 1)  # outer edge to cut, on both sides
    # A vertical Bezier handle must not jump the camera. Bound the timing
    # between quadratic ease-in/out, then integrate speed, not the raw angle.
    phase = .5 * (u + np.clip(progress(u, curve), u ** 2, u * (2 - u)))
    speed = np.sin(np.pi / 2 * phase)
    q = np.r_[0., np.cumsum(speed[:-1] + speed[1:])]
    q /= q[-1]
    edge_a, edge_b = P.view_at(a, a_len - d), P.view_at(b, d)
    turn = edge_a.yaw - P.view_at(a, max(0., a_len - d - .3)).yaw
    sign = 1. if (turn if abs(turn) > .05 else edge_a.roll) >= 0 else -1.
    # Fade the *edge* bank, not the moving shot's changing roll. The fourth
    # power makes both sides meet with the same slope and curvature. For an
    # unusually steep bank, reduce their common slope to keep both monotone.
    distance = min(180 - sign * edge_a.roll, 180 + sign * edge_b.roll)
    slope = min(180., 4 / 3 * distance)
    spin = slope * (1 - q) + (180 - slope) * (1 - q) ** 4

    va, vb = P.view_at(a, a_len), P.view_at(b, 0.)
    size = min(1., d / .9, min(va.fov, vb.fov) / 60, (90 - max(abs(va.pitch), abs(vb.pitch))) / 15)
    rise = (1 - np.cos(np.pi * q)) / 2
    arc = np.sin(np.pi * q)
    arc[-1] = 0.
    load = np.sin(np.pi * u) ** 2
    blend = u * u * (3 - 2 * u)
    # Match the projected horizon even if the two shots use different lenses.
    # Separate flights have independent heading references, so never average their yaw.
    lift, widen = 5. * size, 3. * size
    pitch = math.radians((va.pitch + vb.pitch) / 2 + lift)
    half = math.tan(math.radians(min(170., (va.fov + vb.fov) / 2 + widen)) / 2)
    horizon = math.sin(pitch) / max(1e-8, math.cos(pitch) + (va.distortion + vb.distortion) / 2) / half

    def side(keys, length, edge, pivot, incoming):
        direction = sign if incoming else -sign
        boundary, cut = (length - d, length) if incoming else (d, 0.)
        t = np.linspace(boundary, cut, len(u))
        views = [P.view_at(keys, x) for x in t]
        v = np.array([[x.yaw, x.pitch, x.roll, x.fov, x.distortion] for x in views], float)
        v[:, 0] -= direction * 3.5 * size * arc
        v[:, 2] = direction * (180 - spin) + edge.roll * (1 - q) ** 4
        v[:, 3] = np.clip(v[:, 3] + widen * rise - .7 * size * load, 5, 170)
        target = float(off_centre(horizon, v[-1, 3], 1., pivot.distortion))
        v[:, 1] = np.clip(v[:, 1] + (target - pivot.pitch - lift) * blend
                          + lift * rise - 1.65 * size * load, -90, 90)
        # Keep exact boundary times (including fractional source trims) and
        # both samples adjacent to the cut so reduction cannot alter the speed.
        fixed = [P.Keyframe(boundary, edge)]
        fixed.extend(P.Keyframe(float(t[i]), P.View(*map(float, v[i]))) for i in (1, -2, -1))
        effect = P.linear_keyframes(t, *v.T, tolerance=.015, anchors=fixed)
        if incoming:
            return _outside(keys, 0., boundary)[:-1] + effect
        return effect[:-1] + _outside(keys, boundary, length)

    return side(a, a_len, edge_a, va, True), side(b, b_len, edge_b, vb, False)


def join(a: list[P.Keyframe], a_len: float, b: list[P.Keyframe], b_len: float, kind: str,
         seconds: float | None = None, *, curve: MotionCurve | None = None
         ) -> tuple[list[P.Keyframe], list[P.Keyframe]]:
    """Move the camera across a hard cut so that it hides: the end of clip a and the start of clip b change."""
    if kind not in TRANSITIONS:
        raise ValueError(f"transition must be one of {('cut', *TRANSITIONS)}")
    d = seconds or TRANSITIONS[kind]
    if d > min(a_len, b_len) / 2:
        raise ValueError(f"a {kind} transition of {d:g}s needs clips of at least {2 * d:g}s on both sides of the cut")
    if kind == "roll" and curve is not None:
        return _flow_roll(a, a_len, b, b_len, d, curve)
    ta, va = _sample(a, a_len)
    tb, vb = _sample(b, b_len)
    ua = np.clip((ta - (a_len - d)) / d, 0, 1)  # 0 -> 1 up to the cut
    ub = np.clip(1 - tb / d, 0, 1)  # 1 -> 0 after the cut
    late = ta > a_len - d - 0.3
    drift = np.polyfit(ta[late & (ta <= a_len - d)], va[late & (ta <= a_len - d), 0], 1)[0] if \
        (late & (ta <= a_len - d)).sum() > 2 else 0.0
    sgn = 1.0 if drift >= 0 else -1.0  # keep turning the way the camera already turns
    if kind == "whip":
        peak = 200.0
        va[:, 0] += sgn * peak * d * _spin(ua)
        vb[:, 0] -= sgn * peak * d * _spin(ub)
    elif kind == "planet":
        pose = np.array([0.0, -90.0, 0.0, 130.0, 1.0])
        for v, u in ((va, ua), (vb, ub)):
            w = (u * u * (3 - 2 * u))[:, None]
            v[:, 1:] = v[:, 1:] * (1 - w) + pose[1:] * w
        va[:, 0] += sgn * 90.0 * d * _spin(ua)
        vb[:, 0] -= sgn * 90.0 * d * _spin(ub)
    else:  # roll over to upside down at the cut, and on round to level in the next clip
        # (the clip's own roll fades out so that the cut lands on exactly +-180, DJI's limit)
        va[:, 2] = va[:, 2] * (1 - ua * ua * (3 - 2 * ua)) + sgn * 360.0 * _spin(ua)
        vb[:, 2] = vb[:, 2] * (1 - ub * ub * (3 - 2 * ub)) - sgn * 360.0 * _spin(ub)

    # The 30 fps transition samples can miss a precise turn elsewhere in the shot.
    # Reinsert the untouched path only after choosing the direction and applying the effect.
    before = [k for k in a if 0 <= k.t <= a_len - d + 1e-9]
    after = [k for k in b if d - 1e-9 <= k.t <= b_len + 1e-9]
    return P.linear_keyframes(ta, *va.T, anchors=before), P.linear_keyframes(tb, *vb.T, anchors=after)
