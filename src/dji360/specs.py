"""What the tools accept. Unknown fields and impossible values are rejected, so a typo cannot pass unnoticed."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import follow, media, projection as P, shots
from .curves import MotionCurve
from .draft import unwrap_yaw


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, allow_inf_nan=False)


class View(_Strict):
    t: float = Field(0, ge=0, description="seconds into the file")
    yaw: float = Field(0, ge=-3600, le=3600, description="degrees, + left, - right")
    pitch: float = Field(0, ge=-90, le=90, description="degrees, + up")
    roll: float = Field(0, ge=-180, le=180)
    fov: float = Field(60, ge=5, le=170, description="vertical extent in degrees; 60 normal, 90 wide, 40 tele, "
                                                     "120-130 looking straight down = tiny planet")
    distortion: float = Field(1, ge=0, le=1)

    def view(self) -> P.View:
        return P.View(self.yaw, self.pitch, self.roll, self.fov, self.distortion)


class Keyframe(View):
    t: float = Field(0, ge=-3600, description="seconds from the clip's in point (negative: before it, as DJI Studio "
                                              "leaves behind when a clip is trimmed)")
    ease: int = Field(3, ge=0, le=20, description="motion to the next keyframe: 0 none (jump), 1 constant speed, "
                                                  "2 slightly eased, 3 smooth start and stop, 4 speeding up; "
                                                  "higher codes are DJI's and previewed as constant speed")
    locked: bool = Field(False, description="keep this keyframe when regenerating camera moves")


class Sighting(_Strict):
    t: float = Field(ge=0, description="seconds into the file (not into the clip)")
    yaw: float = Field(ge=-3600, le=3600, description="where the subject is at that moment, read off panorama_sheet")
    pitch: float = Field(ge=-90, le=90)


class Follow(_Strict):
    """Keep a fixed subject (building, rock, tree) in frame, using the flight path."""
    sightings: list[Sighting] = Field(min_length=2, description="3 or more moments spread over the clip, "
                                                                "including near its start and end")
    style: Literal["center", "flyby", "reveal", "orbit"] = Field(
        "center", description="center: subject dead centre. flyby: room ahead on the approach, wider at the closest "
                              "pass, then a look back. reveal: start looking down along the flight path, then turn "
                              "up onto the subject. orbit: subject held a little to one side while circling it")
    look_back: bool = Field(True, description="flyby/reveal: keep turning to watch the subject after the pass; "
                                              "false lets it slide out of frame")
    zoom: float | None = Field(None, ge=0, le=1, description="how much wider the view gets as the subject comes "
                                                             "closer (1 keeps its size); null = the style's choice")
    bank: float = Field(0, ge=0, le=1, description="lean the horizon into the aircraft's turns like an FPV drone; "
                                                   "1 = full")
    fov: float = Field(60, ge=5, le=170)
    fov_end: float | None = Field(None, ge=5, le=170, description="zoom to this fov by the end of the clip "
                                                                   "(instead of zoom)")
    distortion: float = Field(1, ge=0, le=1)
    roll: float = Field(0, ge=-180, le=180)
    yaw_offset: float = Field(0, ge=-180, le=180, description="look this far left of the subject; it moves right in frame")
    pitch_offset: float = Field(0, ge=-90, le=90, description="look this far above the subject; it moves down in frame")


class AutoRoll(_Strict):
    """An automatic transition can be undone while its authored duration is unchanged."""
    seconds: float = Field(gt=0.1, le=3)
    previous_seconds: float | None = Field(None, gt=0.1, le=3)


class Clip(_Strict):
    file: str = Field(description="path of the .OSV")
    in_: float = Field(alias="in", ge=0, description="seconds into the file")
    out: float = Field(gt=0, description="seconds into the file")
    keyframes: list[Keyframe] = []
    smooth: bool = Field(False, description="glide through the middle keyframes instead of stopping at each one")
    follow: Follow | None = Field(None, description="keep a fixed subject in frame; instead of keyframes")
    tracking_backup: list[Keyframe] | None = Field(None, description="keys to restore when cancelling tracking")
    stabilize: bool = True
    horizon_correct: bool = True
    dlogm_lut: bool | None = Field(None, description="D-Log M LUT; null = automatic")
    transition: Literal["cut", "whip", "planet", "roll"] = Field(
        "cut", description="how this clip hands over to the next one: whip = fast spin across the cut, planet = "
                           "dive into a tiny planet and out, roll = a full rotation across the cut")
    transition_seconds: float | None = Field(None, gt=0.1, le=3, description="length on each side of the cut")
    motion_curve: MotionCurve | None = Field(None, description="baked freestyle timing and outgoing roll curve")
    auto_roll: AutoRoll | None = Field(None, description="from auto_camera; clear when editing this transition")
    auto_split: str | None = Field(None, pattern="^[0-9a-f]{32}$",
                                   description="opaque identifier of a reversible split made by auto_camera")

    @property
    def has_auto_roll(self) -> bool:
        return (self.transition == "roll" and self.auto_roll is not None
                and self.transition_seconds == self.auto_roll.seconds)

    @model_validator(mode="after")
    def _check(self):
        length = self.out - self.in_
        if length <= 0:
            raise ValueError("out must be later than in")
        if self.follow and self.keyframes:
            raise ValueError("give either keyframes or follow, not both")
        for keys in (self.keyframes, self.tracking_backup or []):
            ts = [k.t for k in keys]
            if len(set(ts)) != len(ts):
                raise ValueError("two keyframes have the same t")
            if ts and max(ts) > length + 0.05:
                raise ValueError(f"keyframe t={max(ts):g} is after the end of the clip ({length:g} s long); "
                                 "t counts from the clip's in point")
        return self

    @property
    def length(self) -> float:
        return self.out - self.in_

    def shot(self, aspect: str = "16:9") -> shots.Shot | None:
        """The framing of a followed subject (None without follow)."""
        if not self.follow:
            return None
        f = self.follow
        return shots.follow_shot(self.file, self.in_, self.out,
                                 [follow.Sighting(s.t, s.yaw, s.pitch) for s in f.sightings], aspect, f.style, f.fov,
                                 f.fov_end, f.zoom, f.distortion, f.roll, f.bank, f.look_back, f.yaw_offset,
                                 f.pitch_offset)

    def path(self, aspect: str = "16:9") -> tuple[list[P.Keyframe], dict | None]:
        """Camera keyframes, and a report if a subject is followed."""
        shot = self.shot(aspect)
        if shot:
            return shot.keyframes, shot.report
        dicts = unwrap_yaw([k.model_dump() for k in self.keyframes])
        ks = [P.Keyframe(d["t"], P.View(d["yaw"], d["pitch"], d["roll"], d["fov"], d["distortion"]), d["ease"]) for d in dicts]
        if self.motion_curve and self.smooth:
            # The edited knots already contain the time warp. Sample it finely
            # for Studio's linear interpolation without applying the curve twice.
            return P.smooth_path(ks, step=1 / 60, tolerance=0.012), None
        return (P.smooth_path(ks) if self.smooth else ks), None

    def trimmed(self, index: int, notes: list[str]) -> "Clip":
        """Clamp to the recording before computing follow paths, transitions or frame counts."""
        end = media.require_osv(self.file).duration
        if self.in_ >= end:
            raise ValueError(f"clip {index} starts at {self.in_:g}s, outside {self.file} ({end:.3f}s)")
        if self.follow and any(s.t > end + 0.05 for s in self.follow.sightings):
            raise ValueError(f"clip {index} has a sighting past the end of {self.file} ({end:.3f}s)")
        if self.out <= end:
            return self
        if self.out - end > 0.005:
            notes.append(f"clip {index} stops at {end:.3f}s, the end of its file, not at {self.out:g}s")
        # As with a trimmed Studio clip, keep keys beyond the cut for interpolation.
        return self.model_copy(update={"out": end})


@dataclass
class PlannedClip:
    clip: Clip
    keyframes: list[P.Keyframe]
    report: dict | None


def sequence(clips: list[Clip], aspect: str = "16:9") -> tuple[list[PlannedClip], list[str]]:
    """A shared cut for preview, draft rendering and DJI Studio, including transitions."""
    if not clips:
        raise ValueError("clips is empty")
    notes = []
    trimmed = [c.trimmed(i, notes) for i, c in enumerate(clips, 1)]
    plan = [PlannedClip(c, *c.path(aspect)) for c in trimmed]
    for i, c in enumerate(trimmed):
        if c.transition == "cut":
            continue
        if i == len(clips) - 1:
            notes.append(f"the last clip's '{c.transition}' transition was ignored: no clip follows it")
            continue
        a, b = plan[i], plan[i + 1]
        a.keyframes, b.keyframes = shots.join(a.keyframes, c.length, b.keyframes, b.clip.length, c.transition,
                                              c.transition_seconds, curve=c.motion_curve if not (c.follow or b.clip.follow) else None)
    return plan, notes
