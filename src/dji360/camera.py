"""Apply editable automatic camera moves without choosing new footage or changing cuts."""
from __future__ import annotations

import hashlib
import json
import math
import os
from decimal import Decimal

from . import draft, flightview, freestyle, highlights, peaks, previews, projection as P, telemetry
from .curves import MotionCurve
from .specs import AutoRoll, Clip, Keyframe


def _roll_seconds(intensity: float, curve: MotionCurve | None = None) -> float:
    if curve is not None:
        return round(1.35 - 0.35 * intensity, 3)
    return round(1.25 - 0.45 * intensity, 3)


def mark_legacy_roll(clips: list[Clip], data: dict) -> None:
    """Recognize a v0.7 auto_camera/suggest_edit roll only with its original move log."""
    intensity = data.get("intensity")
    moves = data.get("moves", data.get("selections"))
    if (data.get("style") != "freestyle" or type(intensity) not in (int, float) or not 0.5 <= intensity <= 1
            or not isinstance(moves, list) or len(moves) != len(clips)
            or any(c.auto_roll or c.auto_split for c in clips)):
        return
    rolls = [i for i, c in enumerate(clips) if c.transition == "roll"]
    if len(rolls) != 1 or rolls[0] == len(clips) - 1:
        return
    at = 0.0
    for i, (c, move) in enumerate(zip(clips, moves)):
        if (not isinstance(move, dict) or move.get("clip") != i + 1 or move.get("at") != round(at, 6)
                or ("roll_at" in move) != (i == rolls[0])):
            return
        at += c.length
        if i == rolls[0] and move["roll_at"] != round(at, 6):
            return
    clip = clips[rolls[0]]
    if clip.transition_seconds == _roll_seconds(intensity):
        clip.auto_roll = AutoRoll(seconds=clip.transition_seconds)


def _split_signature(left: Clip, right: Clip) -> str:
    """Bind the pair to its exact source, ranges and options without embedding file paths in metadata."""
    parts = []
    for clip in (left, right):
        part = clip.model_dump(exclude={"keyframes", "auto_split"})
        if part["motion_curve"] is None:
            del part["motion_curve"]  # Preserve existing reversible splits.
        part["file"] = os.path.normcase(clip.file)
        parts.append(part)
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:32]


def _locked(clip: Clip, offset: float = 0) -> list[Keyframe]:
    """Shift relative times across a split without accumulating binary rounding errors."""
    keys = [k for k in clip.keyframes if k.locked]
    if not offset:
        return keys
    shift = Decimal(str(offset))
    return [k.model_copy(update={"t": float(Decimal(str(k.t)) + shift)}) for k in keys]


def _with_locks(keys: list[dict], locked: list[Keyframe]) -> list[dict]:
    if not locked:
        return keys
    # Match the editor's duplicate tolerance. Never collapse two distinct user keys.
    kept = [k for k in keys if all(abs(k.get("t", 0) - other.t) >= 0.01 for other in locked)]
    return sorted(kept + [k.model_dump() for k in locked], key=lambda k: k.get("t", 0))


def _undo_rolls(clips: list[Clip]) -> list[Clip]:
    """Restore free cuts for replanning. Discard stale markers after manual edits."""
    restored = []
    for i, clip in enumerate(clips):
        if not clip.auto_roll and not clip.auto_split:
            restored.append(clip)
            continue
        item = clip.model_dump(by_alias=True, exclude_unset=True, exclude={"auto_roll", "auto_split"})
        if clip.has_auto_roll:
            item.update(transition="cut", transition_seconds=clip.auto_roll.previous_seconds)
        if i and clip.auto_split:
            prev = clips[i - 1]
            if (prev.has_auto_roll and prev.auto_split == clip.auto_split
                    and prev.file == clip.file and prev.out == clip.in_ and not (prev.follow or clip.follow)
                    and clip.auto_split == _split_signature(prev, clip)):
                locked = _locked(prev) + _locked(clip, round(prev.length, 6))
                if len({k.t for k in locked}) == len(locked):
                    # Keep the second half's outgoing cut. Never lose conflicting locks at the seam.
                    item.update({"in": prev.in_, "keyframes": locked})
                    restored.pop()
        restored.append(Clip.model_validate(item))
    return restored


def _action(clip: Clip) -> str:
    """Match the selected time range, even if only part of a long cruise is used."""
    source = highlights._analyse(*telemetry.source_stamps(clip.file))
    candidates = []
    for event in source.events:
        overlap = min(clip.out, event["out"]) - max(clip.in_, event["in"])
        if overlap <= 0:
            continue
        coverage = overlap / min(clip.length, event["out"] - event["in"])
        if coverage >= 0.35:
            candidates.append((coverage * (1 + event["score"]), event["type"]))
    return max(candidates)[1] if candidates else "generic"


def _roll_at(clips: list[Clip], kinds: list[str], side: float) -> int | None:
    """Prefer a central, energetic cut. Keep tracking and existing transitions intact."""
    if any(c.transition == "roll" for c in clips):
        return None
    energy = {"turn": 3, "dive": 3, "low_fast": 2, "climb": 1}
    scores = {}
    for i, (a, b) in enumerate(zip(clips, clips[1:])):
        if a.follow or b.follow or a.transition != "cut" or min(a.length, b.length) < 2.5:
            continue
        if (i and clips[i - 1].transition != "cut") or b.transition != "cut":
            continue
        if any(k.t >= a.length - side for k in _locked(a)) or any(k.t <= side for k in _locked(b)):
            continue
        scores[i] = (energy.get(kinds[i], 0) + energy.get(kinds[i + 1], 0),
                     -abs(i + 1 - len(clips) / 2))
    return max(scores, key=scores.get) if scores else None


def _split_for_roll(item: dict, aspect: str, middle: float) -> tuple[list[dict], float]:
    """Keep the continuous source and the same interpolated heading across DJI's roll boundary."""
    clip = Clip.model_validate(item)
    at = clip.in_ + middle
    path, _ = clip.path(aspect)
    pivot = P.Keyframe(middle, P.view_at(path, middle), P.LINEAR)
    left = [k for k in path if k.t < middle] + [pivot]
    right = [pivot] + [k for k in path if k.t > middle]

    def keys(group, offset, locked):
        generated = [dict(t=round(k.t - offset, 6), ease=P.LINEAR, **k.view.as_dict()) for k in group]
        return _with_locks(generated, locked)

    before = [k for k in _locked(clip) if k.t < middle]
    after = [k for k in _locked(clip, -middle) if k.t >= 0]
    return [{**item, "out": at, "smooth": False, "keyframes": keys(left, 0, before)},
            {**item, "in": at, "smooth": False, "keyframes": keys(right, middle, after)}], middle


def _peak(clip: Clip, kind: str, selection: dict, detect: bool) -> dict | None:
    """Reuse the selector's actual observation when it survived trimming."""
    at, strength = selection.get("peak"), selection.get("strength")
    if (type(at) in (int, float) and clip.in_ <= at < clip.out and type(strength) in (int, float)
            and 0 <= strength <= 1 and math.isfinite(at)):
        return {"time": float(at), "strength": float(strength)}
    if detect:
        return peaks.detect(clip.file, clip.in_, clip.out, kind)
    return None


def plan(clips: list[Clip], aspect: str, style: str, intensity: float, auto_roll: bool, *,
         selections: list[dict] | None = None, preset: str = "auto", match_peaks: bool = False,
         curve: MotionCurve | None = None) -> dict:
    if not clips:
        raise ValueError("give at least one clip with file, in and out")
    if style not in ("steady", "fpv", "freestyle") or not 0 <= intensity <= 1:
        raise ValueError("expected steady, fpv or freestyle and intensity between 0 and 1")
    if preset not in freestyle.PRESETS:
        raise ValueError(f"unknown camera preset, expected one of {freestyle.PRESETS}")
    if style != "freestyle" or intensity == 0:
        curve = None
    draft.parse_ratio(aspect)
    previews.aspect_size(aspect, 512)
    notes, moves, result, kinds = [], [], [], []
    if selections is None:
        clips = _undo_rolls(clips)
    trimmed = [c.trimmed(i, notes) for i, c in enumerate(clips, 1)]
    elapsed = 0.0
    for i, clip in enumerate(trimmed):
        item = clip.model_dump(by_alias=True, exclude_unset=True)
        move = {"clip": i + 1, "at": round(elapsed, 6)}
        if clip.follow:
            kind = "follow"
            notes.append(f"Clip {i + 1}: kept the existing subject tracking.")
        else:
            if clip.length < 0.1:
                raise ValueError(f"clip {i + 1}: automatic moves need at least 0.1 seconds")
            if selections is not None:  # Fresh keys from suggest_edit, already framed for this aspect.
                kind = selections[i]["type"]
                keys = [k.model_dump(exclude_unset=True) for k in clip.keyframes]
            else:
                kind = _action(clip)
                keys, warnings = flightview.keyframes(clip.file, clip.in_, clip.out, kind, aspect)
                notes.extend(f"Clip {i + 1}: {w}" for w in warnings)
            observation = _peak(clip, kind, selections[i] if selections is not None else {}, match_peaks)
            peak = None
            if observation:
                relative = round(observation["time"] - clip.in_, 6)
                move.update(peak=observation["time"], strength=observation["strength"],
                            peak_at=round(elapsed + relative, 6))
                if match_peaks:
                    peak = relative
            if style != "steady":
                keys = freestyle.shape(keys, kind, style, intensity, aspect, preset=preset, peak=peak, curve=curve)
            elif peak is not None:
                keys = freestyle.align(keys, peak, aspect)
            item.update(keyframes=_with_locks(keys, _locked(clip)), smooth=True)
            if curve is not None:
                item["motion_curve"] = curve.model_dump()
            else:
                item.pop("motion_curve", None)
        kinds.append(kind)
        moves.append(dict(move, type=kind))
        result.append(item)
        elapsed += clip.length
    if auto_roll and style == "freestyle" and intensity >= 0.5:
        first = trimmed[0]
        side = _roll_seconds(intensity, curve)
        midpoint = round(first.length / 2, 6)
        pivot = moves[0].get("peak_at", midpoint) if match_peaks else midpoint
        if not 2.5 <= pivot <= first.length - 2.5 or any(abs(k.t - pivot) <= side for k in _locked(first)):
            pivot = midpoint
        if (len(trimmed) == 1 and not first.follow and not first.tracking_backup and first.transition == "cut"
                and first.length >= 5 and all(abs(k.t - pivot) > side for k in _locked(first))):
            result, at = _split_for_roll(result[0], aspect, pivot)
            moves.append({"clip": 2, "at": at, "type": kinds[0]})
            if moves[0].get("peak_at", 0) > at:
                for field in ("peak", "strength", "peak_at"):
                    moves[1][field] = moves[0].pop(field)
            where = "the action peak" if match_peaks and moves[0].get("peak_at") == at else "its midpoint"
            notes.append(f"Split the same continuous take at {where} to carry the roll through ±180°.")
            index = 0
        else:
            index = _roll_at(trimmed, kinds, side)
        if index is None:
            notes.append("No roll added. Use a free cut between two untracked shots of at least 2.5s each.")
        else:
            # Split a full rotation across the cut. Each side stays within DJI's ±180° limit.
            result[index].update(transition="roll", transition_seconds=side,
                                 auto_roll=dict(seconds=side, previous_seconds=trimmed[index].transition_seconds))
            if len(trimmed) == 1:
                marker = _split_signature(*(Clip.model_validate(c) for c in result))
                result[0]["auto_split"] = result[1]["auto_split"] = marker
            moves[index]["roll_at"] = moves[index + 1]["at"]
    return {"aspect": aspect, "style": style, "intensity": intensity, "duration": round(elapsed, 6),
            **({"curve": curve.model_dump() if curve else None} if style == "freestyle" else {}),
            "clips": [Clip.model_validate(c).model_dump(by_alias=True, exclude_unset=True) for c in result],
            "moves": moves, "notes": notes}
