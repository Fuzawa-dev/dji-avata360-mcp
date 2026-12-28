"""Conservative visual checks for proposed shots, before planning their camera paths.

Sample both lenses' interiors at intra frames. A cache entry holds measurements
and small motion thumbnails, never the decoded full-size frames. No Studio or LUT.
"""
from __future__ import annotations

import math
import re
import subprocess
import zlib
from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np

from . import media, telemetry

_SIDE = 192
_AXIS = np.arange(_SIDE) + .5 - _SIDE / 2
_INSIDE = np.tile(_AXIS[:, None] ** 2 + _AXIS ** 2 < (.42 * _SIDE) ** 2, (1, 2))
_ERRORS = (OSError, ValueError, RuntimeError, ArithmeticError, IndexError, KeyError,
           subprocess.SubprocessError, cv2.error)


@dataclass(frozen=True)
class _Sample:
    time: float
    low: int
    high: int
    contrast: int
    detail: float
    retention: float
    isotropy: float
    checksum: int
    thumb: np.ndarray


def _measure(t: float, gray: np.ndarray) -> _Sample:
    """A broad, structured edge retains its gradient after a second blur.

    Uniform skies have little gradient energy at either scale. A sharp skyline
    or directional shutter smear has a dominant orientation. Neither alone is
    strong evidence of a defocused scene.
    """
    pixels = gray[_INSIDE]
    counts = np.bincount(pixels, minlength=256).cumsum()
    low, p05, p95, high = np.searchsorted(counts, np.array([.002, .05, .95, .998]) * len(pixels))
    image = gray.astype(np.float32)

    def gradient(sigma):
        smooth = cv2.GaussianBlur(image, (0, 0), sigma)
        x = cv2.Sobel(smooth, cv2.CV_32F, 1, 0, scale=1/8)[_INSIDE]
        y = cv2.Sobel(smooth, cv2.CV_32F, 0, 1, scale=1/8)[_INSIDE]
        return float(np.mean(x * x)), float(np.mean(y * y)), float(np.mean(x * y))

    xx, yy, xy = gradient(.65)
    a, b, _ = gradient(2.2)
    energy = xx + yy
    isotropy = 1 - math.hypot(xx - yy, 2 * xy) / max(energy, 1e-6)
    thumb = cv2.resize(gray, (96, 48), interpolation=cv2.INTER_AREA)[_INSIDE[2::4, 2::4]]
    return _Sample(t, int(low), int(high), int(p95 - p05), math.sqrt(energy),
                   (a + b) / max(energy, 1e-6), isotropy, zlib.crc32(pixels), thumb)


@lru_cache(maxsize=96)
def _window(source: tuple, proxy: tuple | None, begin: int, stop: int) -> tuple[_Sample, ...]:
    """One bounded seek per window. Use actual PTS, since GOP length varies by camera mode."""
    stamp = proxy or source
    if not stamp[1]:
        return ()
    scale = f"scale={_SIDE}:{_SIDE}:flags=area:out_range=full,format=gray"
    if proxy:
        graph = f"[0:v:0]scale={2 * _SIDE}:{_SIDE}:flags=area:out_range=full,format=gray"
    else:
        graph = f"[0:v:0]{scale}[a];[0:v:1]{scale}[b];[a][b]hstack=shortest=1"
    # Keep at most ~2 samples/s even for all-intra input. Do not let ffmpeg
    # duplicate frames to fill gaps, which would manufacture apparent freezes.
    graph += r",select='isnan(prev_selected_t)+gte(t-prev_selected_t\,0.45)',showinfo=checksum=0"
    cmd = [media.FFMPEG, "-nostdin", "-hide_banner", "-nostats", "-v", "info", "-xerror",
           "-protocol_whitelist", "file", "-format_whitelist", "mov", "-ss", str(begin), "-t", str(stop - begin),
           "-threads", "2", "-skip_frame", "nokey", "-i", stamp[0], "-filter_complex_threads", "1",
           "-filter_complex", graph, "-frames:v", "48", "-fps_mode", "passthrough", "-f", "rawvideo", "-"]
    result = media.run(cmd, 12, binary=True)
    if result.returncode:
        return ()
    times = [begin + float(v) for v in re.findall(rb"\bpts_time:([0-9.eE+-]+)", result.stderr)]
    if not times or len(result.stdout) != len(times) * 2 * _SIDE ** 2:
        return ()
    frames = np.frombuffer(result.stdout, np.uint8).reshape(len(times), _SIDE, 2 * _SIDE)
    return tuple(_measure(t, frame) for t, frame in zip(times, frames) if begin <= t < stop)


def _moving(file: str, times: list[float]) -> bool | None:
    """Only consult flight data when the pixels already look frozen."""
    try:
        flight = telemetry.FlightPath.of(file)
        if flight is not None and flight.t[0] <= times[0] and flight.t[-1] >= times[-1]:
            pos = flight.at(times)
            return bool(np.max(np.linalg.norm(pos - pos[0], axis=1)) > 2.0)
    except _ERRORS:
        pass
    return None


def _judge(file: str, samples: list[_Sample], strict: bool) -> dict:
    n = len(samples)
    required = math.ceil(n * (.60 if strict else .80))
    black = sum(s.high <= (16 if strict else 9) for s in samples)
    white = sum(s.low >= (239 if strict else 247) for s in samples)
    blurred = sum(s.contrast >= 12 and .7 <= s.detail <= 10 and s.isotropy >= .2
                  and s.retention >= (.62 if strict else .70) for s in samples)
    reasons = []
    if black + white >= required:
        if black:
            reasons.append("black")
        if white:
            reasons.append("overexposed")
    if n >= 3 and blurred >= required:
        reasons.append("severe_blur")
    # Require sustained agreement across the shot, not one neighbouring pair.
    # GPS-confirmed hovering gets the benefit of the doubt. Without telemetry
    # expect identical samples, not merely very similar framing.
    if (n >= 3 and samples[-1].time - samples[0].time >= 1.4
            and all(s.contrast >= 25 and s.detail >= 1.4 and s.isotropy >= .1 for s in samples)):
        first = samples[0].thumb
        delta = max(float(cv2.absdiff(first, s.thumb).mean()) for s in samples[1:])
        if delta < (.65 if strict else .32):
            moving = _moving(file, [s.time for s in samples])
            if moving or (moving is None and len({s.checksum for s in samples}) == 1):
                reasons.append("frozen")
    fraction = max(black + white, blurred if n >= 3 else 0) / n
    score = 0.0 if "frozen" in reasons else round(1 - fraction, 3)
    return dict(status="reject" if reasons else "pass", score=score, reasons=reasons, samples=n)


def assess(file: str, start: float, end: float, *, mode: str = "balanced") -> dict:
    """Check a selected interval. Score is the share free of the dominant defect.

    Unknown results should remain eligible for manual review. For intervals
    longer than the 20-second shot limit, only assess the middle 20 seconds.
    """
    if mode not in ("balanced", "strict"):
        raise ValueError("quality mode must be balanced or strict")
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
        raise ValueError("expected a finite interval with 0 <= start < end")
    count = 0
    try:
        file = media.norm(file)
        source, lrf = telemetry.source_stamps(file)
        # Highlight shots normally last 2–20s. Bound work for longer requests.
        middle = start + (end - start) / 2
        start, end = max(start, middle - 10), min(end, middle + 10)
        begin, stop = math.floor(start), math.ceil(end)
        for proxy in ([lrf, None] if lrf else [None]):
            a, b = begin, stop
            if proxy and end - start <= 6:
                # Overlap neighbouring buckets so adjacent recuts share a decode.
                bucket = 8 * math.floor(middle / 8)
                a, b = max(0, bucket - 3), bucket + 11
            try:
                samples = [s for s in _window(source, proxy, a, b) if start <= s.time < end]
            except _ERRORS:
                continue
            count = max(count, len(samples))
            # Never condemn an entire shot from a truncated proxy or a gap in
            # the middle. The camera usually emits one intra frame every 0.5–1s.
            if (len(samples) < 2 or samples[-1].time - samples[0].time < .4
                    or max(samples[0].time - start, end - samples[-1].time) > 1.1
                    or any(not 0 < y.time - x.time <= 1.1 for x, y in zip(samples, samples[1:]))):
                continue
            if telemetry.source_stamps(file) != (source, lrf):
                count = 0
                break
            return dict(source="lrf" if proxy else "osv", **_judge(file, samples, mode == "strict"))
    except _ERRORS:
        pass
    return dict(status="unknown", score=None, samples=count,
                reasons=["insufficient_samples" if count else "sample_unavailable"])
