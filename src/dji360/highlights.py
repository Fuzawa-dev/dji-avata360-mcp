"""Build a non-destructive, editable rough cut from several flights."""
from __future__ import annotations

import math
import os
import subprocess
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import draft, flightview, media, moments, previews, shots, telemetry
from .specs import Clip


@dataclass
class Flight:
    file: str
    duration: int  # integer milliseconds throughout selection
    events: list[dict]
    jumps: list[float]


@dataclass
class Take:
    source: int
    start: int
    end: int
    kind: str
    score: float | None


@lru_cache(maxsize=64)
def _analyse(source: tuple, proxy: tuple | None) -> Flight:
    """Keep the small event list across recuts, without pinning the full gyro or GPS arrays."""
    path = media.norm(source[0])
    info = media.require_osv(path)
    rate, count = media.frame_grid(path)
    # Container duration can include audio beyond the final video frame.
    duration = math.floor(1000 * min(info.duration, count / rate))
    if duration < 1000:
        raise ValueError("less than one second of video")
    # The preview and the renderer need gyro data even when GPS is missing.
    flight = telemetry.FlightPath.of(path)
    if flight is None or len(flight.t) < 2:
        return Flight(path, duration, [], [])
    result = moments.find(path, count=20)
    return Flight(path, duration, result["moments"], result["flight"].get("position_unreliable_near_s", []))


def _select(flights: list[Flight], total: int, pace: int) -> list[Take]:
    """Choose distinct source ranges, favouring different flights and different moves."""
    gaps = [(i, 0, f.duration) for i, f in enumerate(flights)]
    used, kinds = Counter(), Counter()
    takes: list[Take] = []
    remaining = min(total, sum(f.duration for f in flights))
    while remaining:
        # Spread rounding over the cut instead of leaving a very short final shot.
        slots = max(1, int(remaining / pace + 0.5))
        longest = max(b - a for _, a, b in gaps)
        length = min(round(remaining / slots), longest)
        if 0 < remaining - length < 1000:
            length = max(remaining - 1000, remaining // 2)
        if longest < 1000:
            # Every input was at least 1s. These slivers always border an
            # existing take, which can absorb them without an extra cut.
            i, a, b = gaps.pop()
            neighbour = next(c for c in takes if c.source == i and (c.end == a or c.start == b))
            n = min(b - a, remaining)
            if neighbour.end == a:
                neighbour.end += n
            else:
                neighbour.start -= n
            remaining -= n
            continue

        options = []
        for idx, (i, a, b) in enumerate(gaps):
            if b - a < length:
                continue
            # Keep a neutral option for sparse or GPS-free recordings.
            options.append(((-1, -used[i], b - a), idx, (a + b) // 2, "generic", None))
            for event in flights[i].events:
                mid = round(500 * (event["in"] + event["out"]))
                if not a <= mid < b:
                    continue
                kind, score = event["type"], event["score"]
                rank = score + 0.25 * (not used[i]) + 0.15 * (not kinds[kind])
                # A brief change of speed can split one manoeuvre into two
                # detections with almost identical framing.
                if any(c.source == i and c.kind == kind and c.start - pace <= mid <= c.end + pace
                       for c in takes):
                    rank -= 0.4
                options.append(((rank, -used[i], -kinds[kind]), idx, mid, kind, score))
        _, idx, mid, kind, score = max(options, key=lambda x: x[0])
        i, a, b = gaps.pop(idx)
        start = max(a, min(mid - length // 2, b - length))
        end = start + length
        takes.append(Take(i, start, end, kind, score))
        used[i] += 1
        kinds[kind] += 1
        if start > a:
            gaps.append((i, a, start))
        if end < b:
            gaps.append((i, end, b))
        remaining -= length
    return sorted(takes, key=lambda c: (c.source, c.start))


def suggest(files: list[str], target_seconds: float = 30, shot_seconds: float = 5,
            aspect: str = "16:9", transition: str = "cut") -> dict:
    if not 1 <= len(files) <= 32:
        raise ValueError("give 1 to 32 OSV files")
    if not 1 <= target_seconds <= 180 or not 2 <= shot_seconds <= 20:
        raise ValueError("target_seconds must be 1–180 and shot_seconds 2–20")
    draft.parse_ratio(aspect)
    previews.aspect_size(aspect, 512)
    if transition != "cut" and transition not in shots.TRANSITIONS:
        raise ValueError("transition must be cut, whip, roll or planet")
    flights, skipped, notes, seen = [], [], [], set()
    for path in files:
        try:
            resolved = Path(path).resolve()
            identity = os.path.normcase(str(resolved))
            if identity in seen:
                skipped.append({"file": path, "reason": "duplicate path"})
                continue
            seen.add(identity)
            flights.append(_analyse(*telemetry.source_stamps(str(resolved))))
        except (OSError, ValueError, KeyError, IndexError, RuntimeError, ArithmeticError, subprocess.SubprocessError) as e:
            reason = "damaged or unfinished recording" if "moov atom not found" in str(e) else str(e)[:300]
            skipped.append({"file": path, "reason": reason})

    total = round(target_seconds * 1000)
    takes = _select(flights, total, round(shot_seconds * 1000))
    clips, selections, elapsed = [], [], 0
    for i, take in enumerate(takes):
        flight = flights[take.source]
        start, end = take.start / 1000, take.end / 1000
        keys, warnings = flightview.keyframes(flight.file, start, end, take.kind, aspect)
        if any(start <= t < end for t in flight.jumps):
            warnings.append("The GPS position jumped during this shot. Check the movement in the preview.")
        notes.extend(f"Clip {i + 1}: {w}" for w in warnings)
        clip = Clip(file=flight.file, in_=start, out=end, keyframes=keys, smooth=True)
        if transition != "cut" and i + 1 < len(takes):
            nxt = takes[i + 1]
            if min(clip.length, nxt.end / 1000 - nxt.start / 1000) >= 2 * shots.TRANSITIONS[transition]:
                clip.transition = transition
            else:
                notes.append(f"Clip {i + 1}: too short on one side for {transition}. Used a cut.")
        clips.append(clip.model_dump(by_alias=True, exclude_unset=True))
        selections.append({"clip": i + 1, "at": elapsed / 1000, "type": take.kind, "score": take.score})
        elapsed += take.end - take.start
    if any(c.kind == "generic" for c in takes):
        notes.append("Generic shots sample unused footage where no suitable GPS highlight was available.")
    if elapsed < total:
        notes.append(f"Only {elapsed / 1000:g}s of usable footage. No source range was repeated.")
    return {"aspect": aspect, "target_seconds": target_seconds, "duration": elapsed / 1000,
            "clips": clips, "selections": selections, "skipped": skipped, "notes": notes}
