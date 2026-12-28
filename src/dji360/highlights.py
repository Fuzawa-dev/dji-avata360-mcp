"""Build a non-destructive, editable rough cut from several flights."""
from __future__ import annotations

import math
import os
import subprocess
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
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
    details: dict = field(default_factory=dict)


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


# Event scores describe the manoeuvre itself. These weights express the requested edit.
_PREFERENCE = {
    "classic": {},
    "balanced": {},
    "action": {"dive": .80, "turn": .75, "low_fast": .75, "pass": .6, "orbit": .4,
               "climb": .2, "cruise": -.25, "hover": -.35},
    "scenic": {"cruise": .80, "climb": .65, "orbit": .55, "hover": .45, "turn": -.25,
               "low_fast": -.35, "dive": -.45},
}


def _safe_ranges(flights: list[Flight]):
    """Keep a one-second margin on either side of each unreliable GPS fix."""
    for i, flight in enumerate(flights):
        start = 0
        for jump in sorted(round(t * 1000) for t in flight.jumps if 0 <= t * 1000 <= flight.duration):
            if jump - 1000 - start >= 1000:
                yield i, start, jump - 1000
            start = jump + 1000
        if flight.duration - start >= 1000:
            yield i, start, flight.duration


def _peak(file: str, a: int, b: int, kind: str) -> tuple[float, float] | None:
    try:
        from . import peaks
        hit = peaks.detect(file, a / 1000, b / 1000, kind)
        if hit:
            t, strength = float(hit["time"]), float(hit["strength"])
            if a / 1000 <= t < b / 1000 and 0 <= strength <= 1:
                return t, strength
    except (ImportError, OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError,
            ArithmeticError, subprocess.SubprocessError):
        pass  # Framing from the event midpoint still works offline.
    return None


def _quality(file: str, a: int, b: int, mode: str) -> dict:
    try:
        from . import quality
        report = quality.assess(file, a / 1000, b / 1000, mode=mode)
        if (isinstance(report, dict) and report.get("status") in ("pass", "reject", "unknown")
                and isinstance(report.get("reasons"), list)
                and all(isinstance(code, str) for code in report["reasons"])
                and (report.get("score") is None or 0 <= report["score"] <= 1)):
            return report
    except (ImportError, OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError,
            ArithmeticError, subprocess.SubprocessError):
        pass
    return {"status": "unknown", "score": None, "reasons": ["sample_unavailable"], "samples": 0}


def _choose(flights, gaps, takes, failures, selection, length, pace):
    """Rank a candidate in each free interval, preferring fresh sources and different motion."""
    used = Counter(c.source for c in takes)
    kinds = Counter(c.kind for c in takes)
    source_bonus, kind_bonus = (.25, .15) if selection == "classic" else (.42, .30)
    preference = _PREFERENCE[selection]
    options = []
    for idx, (i, a, b) in enumerate(gaps):
        if b - a < length:
            continue
        # A long unclassified interval can be used when better moments run out.
        options.append(((-1.0, -used[i] - failures[i], b - a), idx, None))
        for event in flights[i].events:
            mid = round(500 * (event["in"] + event["out"]))
            if not a <= mid < b:
                continue
            kind = event["type"]
            rank = event["score"] + preference.get(kind, 0) - .35 * failures[i]
            rank += source_bonus * (not used[i]) + kind_bonus * (not kinds[kind])
            # Close detections on the same flight often describe the same manoeuvre.
            if any(c.source == i and c.kind == kind and c.start - pace <= mid <= c.end + pace for c in takes):
                rank -= .4 if selection == "classic" else .8
            options.append(((rank, -used[i], -kinds[kind]), idx, event))
    _, idx, event = max(options, key=lambda row: row[0])
    source = gaps[idx][0]
    reasons = []
    if not event:
        reasons.append("fallback")
    elif preference.get(event["type"], 0) > 0:
        reasons.append(f"{selection}_priority")
    if takes and not used[source]:
        reasons.append("source_variety")
    if takes and event and not kinds[event["type"]]:
        reasons.append("motion_variety")
    if flights[source].jumps:
        reasons.append("gps_avoided")
    return idx, event, reasons


def _plan(flights: list[Flight], total: int, pace: int, selection: str, quality_filter: str,
          match_peaks: bool, progress: Callable[[str], None] | None, notes: list[str]):
    """Consume each accepted or rejected interval exactly once. Never extend a screened cut afterwards."""
    gaps = list(_safe_ranges(flights))
    takes, filtered, failures = [], [], Counter()
    remaining = total
    # Up to 90 ordinary cuts (180s / 2s) plus a limited number of alternatives.
    # Multiple short sources can legitimately require more cuts than the requested pace.
    retry_limit = min(12, max(4, round(total / pace)))
    checked, replacing = 0, False
    while gaps and remaining >= 1000:
        if checked >= 102 or len(filtered) >= retry_limit:
            notes.append("Stopped after the bounded number of quality checks. Shortened the cut.")
            break
        available = sum(b - a for _, a, b in gaps)
        remaining = min(remaining, available)
        slots = max(1, int(remaining / pace + .5))
        length = min(round(remaining / slots), max(b - a for _, a, b in gaps))
        if 0 < remaining - length < 1000 and remaining >= 2000:
            length = remaining - 1000
        idx, event, reasons = _choose(flights, gaps, takes, failures, selection, length, pace)
        i, a, b = gaps.pop(idx)
        file = flights[i].file
        kind = event["type"] if event else "generic"
        mid = round(500 * (event["in"] + event["out"])) if event else (a + b) // 2
        start = max(a, min(mid - length // 2, b - length))
        details = {"reasons": reasons}
        peak = None
        if match_peaks:
            left = max(a, round(event["in"] * 1000)) if event else start
            right = min(b, round(event["out"] * 1000)) if event else start + length
            peak = _peak(file, left, right, kind)
            if peak:
                start = max(a, min(round(peak[0] * 1000 - length / 2), b - length))
        end = start + length
        # Sub-second leftovers cannot become independent shots. When discarding
        # both would leave the cut short, include just enough before screening.
        left = start - a if start - a < 1000 else 0
        right = b - end if b - end < 1000 else 0
        extra = max(0, left + right - (available - remaining))
        grow_left = min(left, max(extra // 2, extra - right))
        start -= grow_left
        end += extra - grow_left
        if peak:
            t, strength = peak
            details.update(peak=t, strength=strength)
            reasons.append("peak_aligned" if abs(t * 1000 - (start + end) / 2) <= 1 else "peak_near_edge")
        if start - a >= 1000:
            gaps.append((i, a, start))
        if b - end >= 1000:
            gaps.append((i, end, b))
        if quality_filter != "off":
            checked += 1
            if progress:
                progress(f"正在检查第 {checked} 段候选画面，已筛除 {len(filtered)} 段")
            report = _quality(file, start, end, quality_filter)
            if report["status"] == "reject":
                filtered.append({"file": file, "in": start / 1000, "out": end / 1000,
                                 "reasons": report["reasons"], "score": report.get("score")})
                failures[i] += 1
                replacing = True
                continue
            details["quality"] = report
            if report["status"] == "unknown":
                reasons.append("quality_unknown")
        if replacing:
            reasons.append("replacement")
            replacing = False
        takes.append(Take(i, start, end, kind, event["score"] if event else None, details))
        remaining -= end - start
    return sorted(takes, key=lambda c: (c.source, c.start)), filtered, checked


def suggest(files: list[str], target_seconds: float = 30, shot_seconds: float = 5,
            aspect: str = "16:9", transition: str = "cut", *, selection: str = "classic",
            quality_filter: str = "off", match_peaks: bool = False,
            progress: Callable[[str], None] | None = None) -> dict:
    if not 1 <= len(files) <= 32:
        raise ValueError("give 1 to 32 OSV files")
    if not 1 <= target_seconds <= 180 or not 2 <= shot_seconds <= 20:
        raise ValueError("target_seconds must be 1–180 and shot_seconds 2–20")
    draft.parse_ratio(aspect)
    previews.aspect_size(aspect, 512)
    if transition != "cut" and transition not in shots.TRANSITIONS:
        raise ValueError("transition must be cut, whip, roll or planet")
    if not isinstance(selection, str) or selection not in _PREFERENCE:
        raise ValueError("selection must be classic, balanced, action or scenic")
    if quality_filter not in ("off", "balanced", "strict") or not isinstance(match_peaks, bool):
        raise ValueError("quality_filter must be off, balanced or strict and match_peaks must be a boolean")
    if progress is not None and not callable(progress):
        raise ValueError("progress must be callable")
    flights, skipped, notes, seen = [], [], [], set()
    for n, path in enumerate(files, 1):
        if progress:
            progress(f"正在分析飞行轨迹和精彩片段（{n}/{len(files)}）")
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
    pace = round(shot_seconds * 1000)
    if selection == "classic" and quality_filter == "off" and not match_peaks:
        takes, filtered, checked = _select(flights, total, pace), [], 0
    else:
        if progress:
            progress("正在匹配动作峰值并挑选镜头" if match_peaks else "正在挑选镜头")
        takes, filtered, checked = _plan(flights, total, pace, selection, quality_filter, match_peaks, progress, notes)
        if filtered:
            notes.append(f"Excluded {len(filtered)} of {checked} checked ranges for image quality.")
        if any("quality_unknown" in c.details["reasons"] for c in takes):
            notes.append("Quality unavailable for some shots. Kept them for manual review.")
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
        selections.append({"clip": i + 1, "at": elapsed / 1000, "type": take.kind, "score": take.score,
                           **take.details})
        elapsed += take.end - take.start
    if any(c.kind == "generic" for c in takes):
        notes.append("Generic shots sample unused footage where no suitable GPS highlight was available.")
    if elapsed < total:
        notes.append(f"Only {elapsed / 1000:g}s of usable footage. No source range was repeated.")
    return {"aspect": aspect, "target_seconds": target_seconds, "duration": elapsed / 1000,
            "clips": clips, "selections": selections, "skipped": skipped, "notes": notes,
            "filtered": filtered, "checked": checked}
