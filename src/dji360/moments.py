"""Find stretches of a flight worth cutting, from the recorded flight path alone.

Heights are relative to the takeoff point, not to the ground or water below, so "low" means low for this flight.
"""
from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw

from . import follow, media, telemetry
from .previews import font as _font

DT = 0.1

SUGGEST = {
    "pass": "follow the subject with style flyby (or reveal if the clip starts well before the pass)",
    "orbit": "follow the subject with style orbit",
    "turn": "add bank to lean into the turn; a wide view (80-90) sells the speed",
    "dive": "look down the dive (pitch -20 to -40), widen the view to 90-100 and add bank",
    "climb": "tilt down onto the scene below as it opens up, or end on a tiny planet (pitch -90, fov 120-130)",
    "low_fast": "look ahead or off to the side at the nearby ground or water with a wide view (85-100)",
    "cruise": "one long take: let the aircraft carry the move and pan slowly to the side or back along the way, then "
              "end on a look back or a tiny planet",
    "hover": "slow pan or a tiny planet spin; a good place for a planet transition",
}


def _runs(mask: np.ndarray, min_len: float, gap: float = 1.0) -> list[tuple[int, int]]:
    """(first, last) index of each run of True at least min_len seconds long; gaps up to `gap` seconds are bridged."""
    mask = mask.copy()
    falses = [(a, b) for a, b in _plain_runs(~mask)]
    for a, b in falses:
        if a > 0 and b < len(mask) - 1 and (b - a + 1) * DT <= gap:
            mask[a:b + 1] = True
    return [(a, b) for a, b in _plain_runs(mask) if (b - a) * DT >= min_len]


def _plain_runs(mask: np.ndarray) -> list[tuple[int, int]]:
    out, i, n = [], 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j + 1 < n and mask[j + 1]:
                j += 1
            out.append((i, j))
            i = j + 1
        else:
            i += 1
    return out


def _norm(x: float, lo: float, hi: float) -> float:
    return float(np.clip((x - lo) / (hi - lo), 0, 1))


def find(path: str, sights: list[follow.Sighting] | None = None, count: int = 8) -> dict:
    media.probe(path)  # a clear error for a missing or unreadable file
    flight = telemetry.FlightPath.of(path)
    if flight is None:
        raise ValueError("this file has no flight path (GPS) data")
    att = telemetry.Attitude.of(path)
    t, pos = flight.t, flight.pos
    v = np.gradient(pos, DT, axis=0)
    speed = np.hypot(v[:, 0], v[:, 1])
    climb = follow._smooth(v[:, 2], 0.4, DT)
    course = np.unwrap(np.arctan2(follow._smooth(v[:, 1], 0.4, DT), follow._smooth(v[:, 0], 0.4, DT)))
    turn = follow._smooth(np.gradient(course, DT), 0.5, DT) * np.clip((speed - 2) / 2, 0, 1)
    height = pos[:, 2]
    flying = (speed > 1.5) | (np.abs(climb) > 1)
    found: list[dict] = []

    def add(kind: str, a: float, b: float, score: float, **stats):
        a, b = max(t[0], a), min(t[-1], b)
        if b - a >= 2.5:
            found.append({"type": kind, "in": round(float(a), 1), "out": round(float(b), 1),
                          "score": round(score, 2), **{k: v for k, v in stats.items()}, "suggest": SUGGEST[kind]})

    subject = None
    if sights:
        located = follow._locate(flight, att.ref_heading, sorted(sights, key=lambda s: s.t))
        if located is None:
            raise ValueError("the subject could not be located from these sightings; give 3 or more spread over a "
                             "stretch where the aircraft moves")
        subject = located
        north, east, up = located[0], located[1], located[2]
        ground = np.hypot(north - pos[:, 0], east - pos[:, 1])
        dist = np.hypot(ground, up - pos[:, 2])
        bearing = np.unwrap(np.arctan2(east - pos[:, 1], north - pos[:, 0]))
        w = int(3 / DT)
        for i in range(w, len(t) - w):
            if dist[i] == dist[i - w:i + w + 1].min() and speed[i] > 3 and dist[i] < 300:
                T = float(np.clip(ground[i] / speed[i], 1.5, 6.0))
                a, b = t[i] - 1.5 * T, t[i] + T
                if b - a < 4:
                    a, b = t[i] - 2.4, t[i] + 1.6
                ia, ib = np.searchsorted(t, [a, b])
                sweep = math.degrees(abs(bearing[min(ib, len(t) - 1)] - bearing[ia]))
                add("pass", a, min(b, a + 12), 0.45 * _norm(-dist[i], -200, -30) + 0.35 * _norm(sweep, 20, 120)
                    + 0.2 * _norm(speed[i], 3, 15), closest_t=round(float(t[i]), 1),
                    closest_m=round(float(dist[i])), sweep_deg=round(sweep))

    # orbits and hard turns: steady turning in one direction
    for direction in (1, -1):
        for a, b in _runs((turn * direction > 0.15) & (speed > 2), 2.0, gap=0.5):
            if (b - a) * DT > 10:  # keep the 10 s that turn the most
                k = int(10 / DT)
                a += int(np.argmax(np.abs(course[a + k:b + 1] - course[a:b + 1 - k])))
                b = a + k
            swing = math.degrees(course[b] - course[a])
            if abs(swing) < 60:
                continue
            seg = slice(a, b + 1)
            radius = speed[seg] / np.maximum(np.abs(turn[seg]), 1e-3)
            steady = 1 - min(1.0, float(np.std(radius) / max(np.mean(radius), 1e-3)))
            kind = "turn"
            if subject is not None:  # circling the subject?
                side = np.column_stack([-v[seg, 1], v[seg, 0]]) / np.maximum(speed[seg], 1e-3)[:, None]
                centre = np.median(pos[seg, :2] + side * (radius * direction)[:, None], axis=0)
                if np.hypot(*(centre - np.array(subject[:2]))) < 0.6 * np.median(radius):
                    kind = "orbit"
            add(kind, t[a] - 0.5, t[b] + 0.5, 0.5 * _norm(abs(swing), 60, 200) + 0.3 * steady
                + 0.2 * _norm(float(np.median(speed[seg] * np.abs(turn[seg]))), 1, 6),
                swing_deg=round(abs(swing)), radius_m=round(float(np.median(radius))),
                turning="right" if swing > 0 else "left")  # compass course: growing = clockwise
    for a, b in _runs(climb < -2.0, 1.0):
        drop = height[a] - height[b]
        add("dive", t[a] - 1, min(t[b] + 1, t[a] + 7), 0.6 * _norm(-climb[a:b + 1].min(), 2, 8) + 0.4 * _norm(drop, 5, 40),
            drop_m=round(float(drop)), fastest_m_per_s=round(float(-climb[a:b + 1].min()), 1))
    for a, b in _runs(climb > 2.0, 1.5):
        rise = height[b] - height[a]
        add("climb", t[a] - 0.5, min(t[b] + 1, t[a] + 8), 0.5 * _norm(rise, 5, 60) + 0.5 * _norm(climb[a:b + 1].max(), 2, 8),
            rise_m=round(float(rise)))
    if flying.sum() > 30:
        low = height < np.percentile(height[flying], 30)
        fast = speed > np.percentile(speed[flying], 70)
        for a, b in _runs(low & fast & flying, 2.0):
            add("low_fast", t[a] - 0.5, min(t[b] + 0.5, t[a] + 8), 0.6 * _norm(speed[a:b + 1].mean(), 5, 18)
                + 0.4 * _norm(np.percentile(height[flying], 30) - height[a:b + 1].mean(), 0, 15),
                speed_m_per_s=round(float(speed[a:b + 1].mean()), 1),
                height_m=round(float(height[a:b + 1].mean()), 1))
    steady = (speed > 3) & (np.abs(turn) < 0.15) & (np.abs(climb) < 1.2)
    for a0, b0 in _runs(steady, 8.0):
        cuts = np.linspace(a0, b0, math.ceil((b0 - a0) * DT / 32) + 1).astype(int)  # takes of 32 s at most
        for a, b in zip(cuts[:-1], cuts[1:]):
            v_mean = float(speed[a:b + 1].mean())
            add("cruise", t[a], t[b], 0.15 + 0.3 * _norm((b - a) * DT, 8, 30) + 0.15 * _norm(v_mean, 3, 15),
                speed_m_per_s=round(v_mean, 1), height_m=round(float(height[a:b + 1].mean()), 1))
    for a, b in _runs((speed < 0.8) & (np.abs(climb) < 0.5), 3.0):
        if t[a] > t[0] + 5 and t[b] < t[-1] - 5:  # not the takeoff or landing
            add("hover", t[a], min(t[b], t[a] + 8), 0.3, height_m=round(float(height[a])))

    # keep the best of overlapping candidates
    found.sort(key=lambda m: -m["score"])
    kept: list[dict] = []
    for m in found:
        if m["type"] == "cruise" and sum(k["type"] == "cruise" for k in kept) >= max(2, count // 3):
            continue  # most of a flight is steady; leave room for the rest
        if all(min(m["out"], k["out"]) - max(m["in"], k["in"])
               < 0.3 * min(m["out"] - m["in"], k["out"] - k["in"]) for k in kept):
            kept.append(m)
    kept = sorted(kept[:count], key=lambda m: m["in"])
    for i, m in enumerate(kept, 1):
        m["n"] = i
    return {"duration": round(float(t[-1]), 1), "moments": kept,
            "flight": {"top_speed_m_per_s": round(float(speed.max()), 1),
                       "height_m": [round(float(height.min()), 1), round(float(height.max()), 1)],
                       **({"position_unreliable_near_s": flight.jumps} if getattr(flight, "jumps", None) else {})},
            "_draw": (pos, subject)}


COLORS = {"pass": (255, 80, 80), "orbit": (255, 170, 0), "turn": (255, 230, 0), "dive": (80, 160, 255),
          "climb": (120, 255, 160), "low_fast": (255, 90, 220), "cruise": (120, 220, 230), "hover": (200, 200, 200)}


def draw(result: dict, t: np.ndarray, size: int = 900) -> Image.Image:
    """Top-down map of the flight (north up) with the moments marked."""
    pos, subject = result["_draw"]
    pts = pos[:, :2]
    if subject is not None:
        pts = np.vstack([pts, [subject[:2]]])
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    scale = (size - 120) / max(float((hi - lo).max()), 10.0)

    def xy(p):
        return 60 + (p[1] - lo[1]) * scale, size - 60 - (p[0] - lo[0]) * scale

    im = Image.new("RGB", (size, size), (24, 26, 30))
    d = ImageDraw.Draw(im)
    d.line([xy(p) for p in pos[::3]], fill=(110, 110, 120), width=2)
    for m in result["moments"]:
        a, b = np.searchsorted(t, [m["in"], m["out"]])
        seg = [xy(p) for p in pos[a:b + 1:2]]
        if len(seg) > 1:
            d.line(seg, fill=COLORS[m["type"]], width=6)
            x, y = seg[len(seg) // 2]
            d.text((x + 8, y - 10), f"{m['n']} {m['type']}", fill=COLORS[m["type"]], font=_font(20))
    x, y = xy(pos[0])
    d.ellipse((x - 7, y - 7, x + 7, y + 7), outline=(255, 255, 255), width=2)
    d.text((x + 10, y + 4), "start", fill=(255, 255, 255), font=_font(16))
    if subject is not None:
        x, y = xy(subject[:2])
        d.regular_polygon((x, y, 12), 5, fill=(255, 255, 255))
        d.text((x + 14, y - 10), "subject", fill=(255, 255, 255), font=_font(18))
    bar = 10 ** math.floor(math.log10(max(1.0, (size - 120) / scale / 4)))
    d.line((60, size - 25, 60 + bar * scale, size - 25), fill=(255, 255, 255), width=3)
    d.text((66 + bar * scale, size - 36), f"{bar:g} m", fill=(255, 255, 255), font=_font(16))
    d.line((size - 40, 60, size - 40, 25), fill=(255, 255, 255), width=3)
    d.polygon([(size - 48, 34), (size - 40, 20), (size - 32, 34)], fill=(255, 255, 255))
    d.text((size - 70, 30), "N", fill=(255, 255, 255), font=_font(22))
    return im
