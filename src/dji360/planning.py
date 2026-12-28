"""One rough-cut pipeline for MCP and the local workbench."""
from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from . import camera, highlights
from .curves import MotionCurve
from .specs import Clip

Selection = Literal["classic", "balanced", "action", "scenic"]
QualityFilter = Literal["off", "balanced", "strict"]
Preset = Literal["auto", "carve", "dive", "reveal", "rush"]


def _combine(selections: list[dict], moves: list[dict]) -> list[dict]:
    """A continuous take split for a roll has one selection but two rendered shots."""
    split = len(selections) == 1 and len(moves) == 2
    if split:
        selections = selections * 2
    result = []
    for pick, motion in zip(selections, moves, strict=True):
        row = {**pick, **motion}
        # Motion planning assigns a peak to only the side that contains it.
        if "peak" not in motion and split:
            for field in ("peak", "peak_at", "strength"):
                row.pop(field, None)
            if "reasons" in row:
                row["reasons"] = [r for r in row["reasons"] if r not in ("peak_aligned", "peak_near_edge")]
        result.append(row)
    return result


def suggest(files: list[str], target_seconds: float, shot_seconds: float, aspect: str, transition: str,
            camera_style: str, intensity: float, *, auto_roll: bool = True, selection: Selection = "classic",
            quality_filter: QualityFilter = "off", preset: Preset = "auto", match_peaks: bool = False,
            curve: MotionCurve | None = None, progress: Callable[[str], None] | None = None) -> dict:
    if not 0 <= intensity <= 1:
        raise ValueError("intensity must be between 0 and 1")
    auto = transition == "auto"
    rough = highlights.suggest(files, target_seconds, shot_seconds, aspect, "cut" if auto else transition,
                               selection=selection, quality_filter=quality_filter, match_peaks=match_peaks,
                               progress=progress)
    rough.update(selection=selection, quality_filter=quality_filter, match_peaks=match_peaks,
                 preset=preset, style=camera_style, intensity=intensity, auto_roll=auto_roll, transition=transition,
                 shot_seconds=shot_seconds)
    if camera_style == "freestyle":
        rough["curve"] = curve.model_dump() if curve and intensity else None
    if not rough["clips"]:
        return {**rough, "moves": []}
    clips = [Clip.model_validate(c) for c in rough["clips"]]
    if progress:
        progress(f"正在为 {len(clips)} 个片段规划运镜")
    motion = camera.plan(clips, aspect, camera_style, intensity, auto and auto_roll,
                         selections=rough["selections"], preset=preset, match_peaks=match_peaks, curve=curve)
    return {**rough, "clips": motion["clips"], "moves": motion["moves"],
            "selections": _combine(rough["selections"], motion["moves"]),
            "notes": rough["notes"] + motion["notes"]}
