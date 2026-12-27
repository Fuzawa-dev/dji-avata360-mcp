"""Apply editable automatic camera moves without choosing new footage or changing cuts."""
from __future__ import annotations

from . import draft, flightview, freestyle, highlights, previews, projection as P, telemetry
from .specs import Clip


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


def _roll_at(clips: list[Clip], kinds: list[str]) -> int | None:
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
        scores[i] = (energy.get(kinds[i], 0) + energy.get(kinds[i + 1], 0),
                     -abs(i + 1 - len(clips) / 2))
    return max(scores, key=scores.get) if scores else None


def _split_for_roll(item: dict, aspect: str) -> tuple[list[dict], float]:
    """Keep the continuous source and the same interpolated heading across DJI's roll boundary."""
    clip = Clip.model_validate(item)
    middle = round(clip.length / 2, 6)
    at = clip.in_ + middle
    path, _ = clip.path(aspect)
    pivot = P.Keyframe(middle, P.view_at(path, middle), P.LINEAR)
    left = [k for k in path if k.t < middle] + [pivot]
    right = [pivot] + [k for k in path if k.t > middle]

    def keys(group, offset):
        return [dict(t=round(k.t - offset, 6), ease=P.LINEAR, **k.view.as_dict()) for k in group]

    return [{**item, "out": at, "smooth": False, "keyframes": keys(left, 0)},
            {**item, "in": at, "smooth": False, "keyframes": keys(right, middle)}], middle


def plan(clips: list[Clip], aspect: str, style: str, intensity: float,
         auto_roll: bool, *, selections: list[dict] | None = None) -> dict:
    if not clips:
        raise ValueError("give at least one clip with file, in and out")
    if style not in ("steady", "fpv", "freestyle") or not 0 <= intensity <= 1:
        raise ValueError("expected steady, fpv or freestyle and intensity between 0 and 1")
    draft.parse_ratio(aspect)
    previews.aspect_size(aspect, 512)
    notes, moves, result, kinds = [], [], [], []
    trimmed = [c.trimmed(i, notes) for i, c in enumerate(clips, 1)]
    elapsed = 0.0
    for i, clip in enumerate(trimmed):
        item = clip.model_dump(by_alias=True, exclude_unset=True)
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
            if style != "steady":
                keys = freestyle.shape(keys, kind, style, intensity, aspect)
            item.update(keyframes=keys, smooth=True)
        kinds.append(kind)
        moves.append({"clip": i + 1, "at": round(elapsed, 6), "type": kind})
        result.append(item)
        elapsed += clip.length
    if auto_roll and style == "freestyle" and intensity >= 0.5:
        first = trimmed[0]
        if len(trimmed) == 1 and not first.follow and first.transition == "cut" and first.length >= 5:
            result, at = _split_for_roll(result[0], aspect)
            moves.append({"clip": 2, "at": at, "type": kinds[0]})
            notes.append("Split the same continuous take at its midpoint to carry the roll through ±180°.")
            index = 0
        else:
            index = _roll_at(trimmed, kinds)
        if index is None:
            notes.append("No roll added. Use a free cut between two untracked shots of at least 2.5s each.")
        else:
            # Split a full rotation across the cut. Each side stays within DJI's ±180° limit.
            side = round(1.25 - 0.45 * intensity, 3)
            result[index].update(transition="roll", transition_seconds=side)
            moves[index]["roll_at"] = moves[index + 1]["at"]
    return {"aspect": aspect, "style": style, "intensity": intensity, "duration": round(elapsed, 6),
            "clips": [Clip.model_validate(c).model_dump(by_alias=True, exclude_unset=True) for c in result],
            "moves": moves, "notes": notes}
