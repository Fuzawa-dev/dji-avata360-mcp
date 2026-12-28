"""MCP server: edit DJI Avata 360 panoramic footage through DJI Studio."""
from __future__ import annotations

import functools
import json
import math
import sys
from bisect import bisect_right
from importlib.metadata import version
from typing import Annotated, Any, Literal

import numpy as np
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from . import (camera, draft, follow, gui, install, media, moments, planning, previews, projection as P, render as R,
               telemetry, track, verify)
from .specs import Clip, Follow, Keyframe, Sighting, View, sequence
from .curves import MotionCurve

INSTRUCTIONS = """\
Edit DJI Avata 360 (.OSV) 360° footage. DJI Studio renders the final video; this server lets you see the
footage, design camera moves, write them into a DJI Studio project and drive DJI Studio's export.

Angles everywhere use DJI Studio's 自由视角 numbers, so they can be copied between tools:
  yaw   degrees, 0 = where the camera pointed when the file started recording, + turns LEFT, - turns RIGHT
  pitch degrees, + looks up;  roll degrees
  fov   视场角, the frame's vertical extent (DJI default 60; 80-100 = wide, 40 = tele)
  distortion 0 = rectilinear .. 1 = stereographic/fisheye look (DJI default 1.0)
Keyframe t is seconds from the clip's in point. DJI's normal easing (3) stops the camera at every keyframe, so
for a move with more than two keyframes set smooth=true on the clip.

Typical flow:
 1. list_footage -> panorama_sheet (find subjects: read their yaw/pitch off the labelled grid)
    -> find_moments for the stretches worth cutting (passes, orbits, turns, dives, low fast runs, long steady runs)
    For an automatic first cut from one or more flights, use suggest_edit. Reuse its clips and aspect in
    preview_timeline. Try selection=balanced, quality_filter=balanced, match_peaks=true. Inspect selections,
    filtered ranges and unknown quality before accepting. Always check visible framing in the preview.
    Use auto_camera on an existing cut for steady nose tracking, FPV banking or freestyle camera moves.
    Mark keyframes locked=true to keep them. Reapply with auto_roll=false to remove an automatic roll.
    Preview the cut before writing a Studio project.
 2. preview_views / preview_path to check framing and moves (these match DJI Studio's render)
    To hold a fixed subject (lighthouse, rock, house) in frame while the aircraft flies past it, do not guess
    keyframes: mark it once (its yaw/pitch at a moment where it is clearly visible) with track_subject, check the
    sheet it returns, and pass its sightings as `follow` (or read 3 or more sightings yourself), with a style:
    flyby (room ahead, wider at the pass, then a look back), reveal (look down along the flight path, then up
    onto the subject), orbit or center; bank leans the horizon into turns. Pass the output's aspect to
    preview_path: the framing and comfort limits depend on it.
 3. preview_timeline to check cuts and transitions across clips before writing anything.
    dji_new_project -> dji_write_timeline -> dji_read_project. Only change one of the user's existing projects
    when they ask for it; that project must be closed in DJI Studio first (dji_close_project).
 4. dji_export to render with DJI Studio, or render_draft for a quick ffmpeg draft. To preview one shot,
    pass the complete cut to render_draft and set clip_number (1-based). After writing a
    timeline, pass its returned duration and clip count to dji_export as expected_duration and expected_clips.
    Check a finished MP4 or MOV with verify_export. Use full_decode for frame and audio decoding checks.
Between keyframes the camera takes the short way round; add keyframes in between for longer turns.
DJI Studio is driven in the background. If a step reports that the mouse pointer rests on its window, ask
the user to move it. A clip's `transition` (whip, planet, roll) moves the camera across the cut to the next
clip; the cut itself stays hard. Music, titles and DJI Studio's own transition effects are added in DJI Studio.
Previews use the lens calibration in the file and, for D-Log M, DJI Studio's own LUT: directions are within about
half a degree of DJI Studio's render. Things a few metres away can still look doubled or broken where the two
lenses meet; DJI Studio's stitching hides that better.
"""

mcp = MCPServer("dji-avata360", instructions=INSTRUCTIONS, version=version("dji-avata360-mcp"))


def tool(fn):
    """Register a tool. Errors reach the agent with their message (the SDK hides unexpected ones)."""
    @functools.wraps(fn)
    def wrapped(*a, **k):
        try:
            return fn(*a, **k)
        except ToolError:
            raise
        except KeyError as e:
            raise ToolError(f"missing field {e}") from e
        except Exception as e:
            raise ToolError(f"{type(e).__name__}: {e}") from e
    return mcp.tool()(wrapped)


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1, default=str)


def _img(im) -> Image:
    if im.width > 2048:
        im = im.resize((2048, int(im.height * 2048 / im.width)))
    return Image(data=previews.to_jpeg(im), format="jpeg")


# ---------------------------------------------------------------- footage

@tool
def list_footage(folder: str, recursive: bool = False) -> str:
    """List DJI Avata 360 .OSV files in a folder: duration, recording time, colour mode, proxy (.LRF)."""
    items = []
    good, bad = media.list_osv(folder, recursive)
    for i in good:
        d = i.as_dict()
        d["duration"] = round(d["duration"], 2)
        d["fps"] = round(d["fps"], 3)
        items.append(d)
    return _json({"folder": folder, "count": len(items), "files": items, **({"unreadable": bad} if bad else {})})


@tool
def panorama_sheet(file: str, times: list[float] | None = None, count: int = 4,
                   start: float | None = None, end: float | None = None) -> list:
    """Full 360° frames of an OSV at several source times, level and labelled with DJI yaw/pitch lines.

    Use it to find where things are: a subject under the "+90" line is at yaw 90, etc.
    Give `times` (seconds) or let it spread `count` frames between `start` and `end`.
    """
    info = media.require_osv(file)
    if times is None:
        margin = min(0.5, info.duration / 4)
        a = start if start is not None else (margin if end is None else min(margin, end / 2))
        b = end if end is not None else max((info.duration + a) / 2, info.duration - margin)
        if not 0 <= a <= b <= info.duration + 0.005:
            raise ValueError(f"expected 0 <= start <= end <= {info.duration:.3f}s")
        count = max(1, min(12, count))
        times = np.linspace(a, b, count if b > a else 1).round(4).tolist()
    if not 1 <= len(times) <= 12 or any(not 0 <= t <= info.duration + 0.005 for t in times):
        raise ValueError(f"give 1 to 12 times between 0 and {info.duration:.3f}s")
    im = previews.panorama_sheet(file, times, 1024 if len(times) > 1 else 1600)
    return [f"{info.path} ({info.duration:.1f}s). Tiles left-to-right, top-to-bottom at t={times}. "
            "Vertical lines: DJI yaw (+ left / - right), horizontal: pitch.", _img(im)]


@tool
def find_moments(file: str, sightings: list[Sighting] | None = None, count: int = 8) -> list:
    """Stretches of a flight worth cutting, found from the recorded flight path: close passes of a subject, orbits,
    hard turns, dives, climbs, low fast runs, long steady runs and hovers, each with in/out points (seconds into the file), numbers
    and a suggested way to frame it, plus a top-down map of the flight.

    Give 3 or more `sightings` of a fixed subject (as for follow) to find the passes and orbits around it.
    Heights are relative to the takeoff point, not to the ground or water below. Check each moment with
    preview_path before using it.
    """
    s = [follow.Sighting(x.t, x.yaw, x.pitch) for x in sightings] if sightings else None
    result = moments.find(file, s, max(1, min(20, count)))
    flight = telemetry.FlightPath.of(file)
    im = moments.draw(result, flight.t)
    result.pop("_draw")
    return [_json(result), _img(im)]


@tool
def suggest_edit(files: list[str], target_seconds: float = 30, shot_seconds: float = 5,
                 aspect: str = "16:9", transition: Literal["cut", "whip", "planet", "roll", "auto"] = "cut",
                 camera_style: Literal["steady", "fpv", "freestyle"] = "steady", intensity: float = 0.8,
                 selection: planning.Selection = "classic", quality_filter: planning.QualityFilter = "off",
                 preset: planning.Preset = "auto", match_peaks: bool = False, auto_roll: bool = True,
                 curve: MotionCurve | None = MotionCurve()) -> str:
    """Plan a rough cut from 1–32 OSV paths, without opening Studio or writing any files.

    target_seconds: 1–180. shot_seconds: preferred shot length (2–20). Selects distinct flight highlights
    in input and source time order. Camera follows the aircraft heading, with gentler pans in portrait.
    Generic selections fill gaps when GPS highlights run out. Inspect notes and skipped files.
    selection: classic keeps the original ranking, balanced varies shots, action favours energetic manoeuvres,
    scenic favours smoother moves. quality_filter: balanced or strict samples the picture, rejects suspect
    ranges and tries alternatives. No source is changed. Review checked, filtered, and selections[].quality.
    match_peaks aligns selections and moves to measured action. peak is source time, peak_at is timeline time.
    For banking use camera_style=fpv. For a stronger move and at most one 360-degree roll use
    camera_style=freestyle, transition=auto, intensity=0.5–1. Explicit roll affects EVERY suitable cut.
    Freestyle preset: auto, carve (bank), dive (pull up), reveal (tilt up), rush (speed). auto_roll=false
    disables automatic rolls independently of the preset.
    Freestyle curve controls camera progress, not playback speed. Default smooth arc, null for classic.
    For custom cubic Bezier timing pass {x1:0.38, y1:0.06, x2:0.62, y2:0.94}. Keep motion_curve in clips.
    Pass clips and aspect unchanged to preview_timeline or render_draft, or use aspect as ratio in
    dji_write_timeline. Timings are before rounding to output frames.
    """
    return _json(planning.suggest(files, target_seconds, shot_seconds, aspect, transition, camera_style, intensity,
                                  selection=selection, quality_filter=quality_filter, preset=preset,
                                  match_peaks=match_peaks, auto_roll=auto_roll, curve=curve))


@tool
def auto_camera(clips: list[Clip], aspect: str = "16:9", style: Literal["steady", "fpv", "freestyle"] = "fpv",
                intensity: float = 0.8, auto_roll: bool = True, preset: planning.Preset = "auto",
                match_peaks: bool = False, curve: MotionCurve | None = MotionCurve()) -> str:
    """Generate virtual camera moves for existing OSV cuts, including clips from suggest_edit.

    Pass just file/in/out or full clips. Keeps locked=true keyframes, subject tracking, cuts, LUTs and
    explicit effects. Other keyframes are replaced in the returned copy. No file or Studio project is changed.
    Keep the returned auto_roll and auto_split metadata to undo the automatic roll on the next call.
    Clear a clip's auto_roll when changing its transition manually. Use the returned clips
    and aspect with preview_timeline or render_draft. Steady follows the aircraft nose. FPV banks in turns.
    Freestyle adds stronger banking, dives and reveals. With auto_roll and intensity >= 0.5 it can place
    one 360-degree roll across a free cut between shots >= 2.5 s. A single shot >= 5 s splits into
    two adjacent parts of the same source for a continuous roll. Intensity 0–1, 0 gives steady framing.
    Freestyle preset: auto, carve, dive, reveal or rush. match_peaks times the move to recorded flight
    action where possible. moves[].peak is in source seconds, peak_at is in timeline seconds.
    Freestyle curve: smooth arcs by default, null for classic, or cubic Bezier handles
    {x1:0.38, y1:0.06, x2:0.62, y2:0.94}. Keep motion_curve on the returned clips.
    """
    return _json(camera.plan(clips, aspect, style, intensity, auto_roll, preset=preset,
                             match_peaks=match_peaks, curve=curve))


@tool
def track_subject(file: str, t: float, yaw: float, pitch: float, start: float, end: float, count: int = 5) -> list:
    """Find a fixed subject (lighthouse, rock, house) through a stretch of footage from one mark, and return
    sightings to pass to `follow`.

    Mark it at one moment `t` (seconds into the file) where it is clearly visible, not behind anything and not tiny:
    its yaw/pitch, read off panorama_sheet. The subject is followed in the picture and checked against the flight
    path. Look at the sheet: a red cross is where it was found, a yellow one where it was hidden or lost and the
    flight path puts it. If a red cross sits on something else, mark the subject again at another moment.
    start/end: seconds into the file, at most 120 s apart.
    """
    if not all(math.isfinite(x) for x in (t, yaw, pitch, start, end)) or not -90 <= pitch <= 90:
        raise ValueError("use finite times and angles, with pitch between -90 and 90 degrees")
    info = media.require_osv(file)
    start, end = max(0.0, start), min(end, info.duration - 0.1)
    if not start < end:
        raise ValueError(f"start must be before end (the file is {info.duration:.1f}s long)")
    if end - start > 120:
        raise ValueError("track at most 120 seconds at a time")
    r = track.track(file, t, yaw, pitch, start, end)
    lost = r.lost(start, end)
    found_share = 1 - sum(b - a for a, b in lost) / (end - start)
    result = {"sightings": [{"t": s.t, "yaw": s.yaw, "pitch": s.pitch} for s in r.sightings(max(3, min(12, count)))],
              "found_for": f"{found_share:.0%} of {start:g}-{end:g}s", "lost": [list(x) for x in lost]}
    if r.fit is not None:
        d = r.fit.at(np.array(sorted(r.seen)))[2]
        result["subject"] = {"fit_error_deg": round(r.fit.rms, 1), "distance_m": [round(float(d.min())),
                                                                                  round(float(d.max()))]}
    if r.warnings:
        result["warnings"] = r.warnings
    tiles = []
    for x in sorted({*np.round(np.linspace(start, end, 7), 2), round(t, 2)}):  # the mark itself, and 7 around it
        y, p, seen = r.direction(float(x))
        v = P.View(y, p, 0, 50, 0.5)
        label = "the mark" if x == round(t, 2) else "found" if seen else "lost"
        tile = previews.view_tile(file, float(x), v, "1:1", 360, f"{x:.1f}s {label}")
        previews.cross(tile, v, y, p, (255, 40, 40) if seen else (255, 210, 0))
        tiles.append(tile)
    return [_json(result), _img(previews.grid(tiles, 4))]


@tool
def preview_views(file: str, views: list[View], aspect: str = "16:9") -> list:
    """Render DJI-style reframed views.

    Up to 12 views, e.g. to compare framings of one moment or one framing over time.
    """
    if not 1 <= len(views) <= 12:
        raise ValueError("give 1 to 12 views")
    duration = media.require_osv(file).duration
    if any(v.t > duration + 0.005 for v in views):
        raise ValueError(f"view time exceeds file duration ({duration:.3f}s)")
    tiles = [previews.view_tile(file, v.t, v.view(), aspect, 640 if len(views) > 1 else 1280) for v in views]
    a, b = tiles[0].size
    n = len(tiles)
    cols = min(n, 6) if a < b else (1 if n == 1 else 2 if n <= 4 else 3)
    return [f"{len(tiles)} view(s) of {file}", _img(previews.grid(tiles, cols))]


@tool
def preview_path(file: str, source_in: float, source_out: float, keyframes: list[Keyframe] | None = None,
                 follow: Follow | None = None, smooth: bool = False, aspect: str = "16:9", count: int = 8) -> list:
    """Contact sheet of a camera move, interpolated exactly like DJI Studio.

    Give keyframes, or `follow` to hold a fixed subject in frame: the red cross marks where it is expected. If it
    drifts off, add or correct a sighting near that time.
    """
    clip = Clip(file=file, in_=source_in, out=source_out, keyframes=keyframes or [], follow=follow, smooth=smooth)
    notes = []
    clip = clip.trimmed(1, notes)
    source_out = clip.out
    w, h = previews.aspect_size(aspect, 560)
    shot = clip.shot(aspect)
    kfs, report = (shot.keyframes, shot.report) if shot else clip.path(aspect)
    count = max(2, min(16, count))
    tiles = []
    for i in range(count):
        tr = (source_out - source_in) * i / (count - 1)
        v = P.view_at(kfs, tr)
        tile = previews.view_tile(file, source_in + tr, v, aspect, 560,
                                  f"+{tr:.1f}s yaw {v.yaw:.0f} pitch {v.pitch:.0f} fov {v.fov:.0f}")
        if shot:
            st, sy, sp = shot.subject
            previews.cross(tile, v, float(np.interp(tr, st, sy)), float(np.interp(tr, st, sp)))
        tiles.append(tile)
    cols = 4 if w >= h else 8
    note = f"Path over {source_out - source_in:.1f}s ({count} samples)"
    if report:
        note += f". Following the subject: {json.dumps(report, ensure_ascii=False)}"
    return [" ".join([note, *notes]), _img(previews.grid(tiles, min(cols, count)))]


def _timeline_times(edges: list[float]) -> list[float]:
    """Keep both sides of each cut when possible, within a 16-tile sheet."""
    n = len(edges) - 1
    if n > 8:
        return [(edges[i] + edges[i + 1]) / 2 for i in np.linspace(0, n - 1, min(n, 16), dtype=int)]
    times = []
    for start, end in zip(edges, edges[1:]):
        last = max(start, end - 1 / 30)
        times.append(start)
        if n <= 5 and last > start:
            times.append((start + last) / 2)
        if last > start:
            times.append(last)
    return times


@tool
def preview_timeline(clips: list[Clip], aspect: str = "16:9", times: list[float] | None = None) -> list:
    """Check a multi-clip edit, including follow, LUT and transitions, without writing a project.

    Same clips as render_draft. Give 1-16 times in seconds on the combined timeline (a cut belongs
    to the incoming clip), or omit for a contact sheet across the edit. Returns clip numbers,
    source times and camera angles. Times precede Studio's rounding to project frames.
    """
    w, h = previews.aspect_size(aspect, 512)
    plan, notes = sequence(clips, aspect)
    edges = [0.0]
    for item in plan:
        edges.append(round(edges[-1] + item.clip.length, 9))
    if times is None:
        times = _timeline_times(edges)
    if not 1 <= len(times) <= 16 or any(not 0 <= t < edges[-1] for t in times):
        raise ValueError(f"give 1 to 16 timeline times in [0, {edges[-1]:g}) seconds")
    tiles, samples = [], []
    for t in times:
        i = bisect_right(edges, t) - 1
        item = plan[i]
        c, local = item.clip, t - edges[i]
        v = P.view_at(item.keyframes, local)
        source = c.in_ + local
        tiles.append(previews.view_tile(c.file, source, v, aspect, 512, f"#{i + 1}  {t:.3f}s  src {source:.3f}s",
                                        boost=c.dlogm_lut))
        samples.append({"clip": i + 1, "t": round(t, 6), "source": round(source, 6), **v.as_dict()})
    if any(not c.stabilize or not c.horizon_correct for c in clips):
        notes.append("Preview always uses gyro levelling, even when disabled in Studio.")
    result = {"duration": edges[-1], "cuts": edges[1:-1], "samples": samples, "notes": notes}
    n = len(tiles)
    if w < h:
        cols = {8: 4, 9: 3, 10: 5, 15: 5}.get(n, min(6, n))
    else:
        cols = min(n, 3 if n in (5, 6, 9) else 4)
    return [_json(result), _img(previews.grid(tiles, cols))]


@tool
def render_draft(clips: list[Clip], output: str, aspect: str = "16:9", long_side: int = 1920,
                 use_proxy: bool = False, overwrite: bool = False,
                 clip_number: Annotated[int, Field(strict=True, ge=1)] | None = None) -> str:
    """Quick ffmpeg render of reframed clips (hard cuts) to an .mp4, without DJI Studio.

    Takes the same clips as dji_write_timeline. use_proxy=True renders from the low-res .LRF (fast, soft).
    Supply the full timeline and a 1-based clip_number to render just that shot with its incoming and
    outgoing transitions and shared colour grade. Omit clip_number to render the entire timeline.
    An existing file is only replaced with overwrite=True. For the final video use dji_export.
    """
    if clip_number is not None and (type(clip_number) is not int or not 1 <= clip_number <= len(clips)):
        raise ValueError(f"clip_number must be an integer from 1 to {len(clips)}")
    previews.aspect_size(aspect, long_side)
    plan, notes = sequence(clips, aspect)
    rc = [R.RenderClip(p.clip.file, p.clip.in_, p.clip.out, p.keyframes, p.clip.dlogm_lut) for p in plan]
    context = {}
    if clip_number is not None:
        context["timeline"] = rc
        rc, clips = [rc[clip_number - 1]], [clips[clip_number - 1]]
    if any(not c.stabilize or not c.horizon_correct for c in clips):
        notes.append("Draft always uses gyro levelling, even when disabled in Studio.")
    result = R.render(rc, output, aspect, long_side, use_proxy=use_proxy, overwrite=overwrite, **context)
    if clip_number is not None:
        result.update(clip_number=clip_number, total_clips=len(plan))
    return _json({**result, **({"notes": notes} if notes else {})})


# ---------------------------------------------------------------- DJI Studio projects (files)

@tool
def dji_list_projects() -> str:
    """Projects, open tabs, installed Studio version and the version actually running."""
    warnings = [install.version_warning()]
    installed, running = install.version(), gui.running_version()
    if installed and running and installed != running:
        warnings.append(f"DJI Studio {running} is running. The newest installed version is {installed}.")
    projects = [p.as_dict() for p in draft.list_projects()]
    try:
        opened = draft.verified_open_ids()
    except RuntimeError as e:
        opened = None
        warnings.append(str(e))
    for p in projects:
        p["open_in_studio"] = p["id"] in opened if opened is not None else None
    warning = " ".join(w for w in warnings if w)
    return _json({"studio_running": draft.studio_running(), "studio_version": installed, "running_version": running,
                  **({"warning": warning} if warning else {}), "projects": projects})


@tool
def dji_read_project(project_id: int) -> str:
    """Timeline of a DJI Studio project: clips, source in/out, view mode, keyframes (DJI angles).

    Projects made with an older DJI Studio (format "legacy") can be read too, but not written."""
    old = draft.legacy_file(project_id)
    if old and not draft.draft_dir(project_id).is_dir():
        doc = json.loads(old.read_text(encoding="utf-8"))
        return _json({"project": project_id, "draft": str(old), "format": "legacy, read only",
                      "note": "angles as stored by the older DJI Studio; whether its yaw starts at the same heading "
                              "as today's has not been checked, so look at a preview before reusing them",
                      **draft.summarize_legacy(doc)})
    path, doc = draft.load(project_id)
    return _json({"project": project_id, "draft": str(path), **draft.summarize(doc)})


@tool
def dji_write_timeline(project_id: int, clips: list[Clip], ratio: str | None = None,
                       dry_run: bool = False) -> str:
    """Replace a DJI Studio project's main video track with these clips, back to back, with camera keyframes.

    ratio: "16:9", "9:16", "1:1"... (None keeps the project's). Other tracks (music etc.) are kept.
    The project must not be open in DJI Studio. The previous draft is backed up first.
    """
    snapshot = draft.load_for_write(project_id)
    if ratio is not None:
        draft.parse_ratio(ratio)
        aspect = ratio
    else:
        r = draft.summarize(snapshot[1]).get("ratio") or [16, 9]
        aspect = f"{r[0]}:{r[1]}"
    plan, notes = sequence(clips, aspect)
    specs = []
    for item in plan:
        c = item.clip
        keys = [{"t": k.t, "ease": k.ease, **k.view.as_dict()} for k in item.keyframes]
        specs.append(draft.ClipSpec(c.file, c.in_, c.out, keys, c.stabilize, c.horizon_correct, c.dlogm_lut))
    result = draft.write_timeline(project_id, specs, ratio, dry_run=dry_run, snapshot=snapshot)
    for i, item in enumerate(plan):
        if item.report:
            result["clips"][i]["follow"] = item.report
    if notes:
        result["notes"] = notes
    return _json(result)


# ---------------------------------------------------------------- DJI Studio window (runs in the background)

@tool
def dji_screenshot() -> list:
    """What DJI Studio's window shows right now."""
    with gui.studio(launch=False) as st:
        im = st.shot()
    return [f"DJI Studio window {im.width}x{im.height}", _img(im)]


@tool
def dji_new_project(name: str, ratio: str = "16:9", template_project_id: int | None = None) -> str:
    """Create an empty DJI Studio project and return its id. Use this rather than overwriting the user's projects.

    It duplicates an existing project (template_project_id, or the latest) and empties the copy; the original
    is not changed.
    """
    with gui.studio() as st:
        pid = gui.new_project(st, name, template_project_id, ratio)
    return _json({"project_id": pid, "name": name, "ratio": ratio})


@tool
def dji_open_project(project_id: int) -> str:
    """Open a project in DJI Studio (or switch to its tab)."""
    with gui.studio() as st:
        gui.open_project(st, project_id)
    return f"project {project_id} is open in DJI Studio"


@tool
def dji_close_project(project_id: int) -> str:
    """Close a project's tab in DJI Studio, which saves it. Needed before dji_write_timeline."""
    with gui.studio() as st:
        gui.close_project(st, project_id)
    return f"project {project_id} is closed"


@tool
def dji_export(project_id: int, name: str | None = None, panorama: bool = False, resolution: str | None = None,
               fps: int | None = None, bitrate: str | None = None, wait_seconds: int = 300,
               expected_duration: float | None = None, expected_clips: int | None = None) -> str:
    """Export a project with DJI Studio, to the export folder set in DJI Studio.

    panorama=False: the reframed video. resolution 720P/1080P/2.7K/4K, fps 24/25/30/48/50/60, bitrate 较低/推荐.
    panorama=True: full 360° video (keyframes and effects are not applied). resolution 4K/6K/8K, same fps and
    bitrate.
    Asking for a value DJI Studio does not offer is an error that lists those it does.
    Anything left out keeps DJI Studio's last-used value; DJI Studio remembers what you set.
    Set expected_duration (seconds) and expected_clips to check the main track before opening and again
    before confirming export. Use dji_write_timeline's actual rounded duration. If the export finishes
    within wait_seconds its duration is also checked when supplied. Otherwise poll dji_export_status
    and run verify_export on the finished file.
    """
    draft.check_export_cut(project_id, expected_duration, expected_clips)
    with gui.studio() as st:
        job = gui.start_export(st, project_id, name, panorama, resolution, fps, bitrate, expected_duration, expected_clips)
    done = gui.wait_export(job["job"], wait_seconds)
    if expected_duration is not None and done.get("status") == "done":
        done["verification"] = verify.check(done["output"], expected_duration)
        if not done["verification"]["ok"]:
            done["status"] = "verification_failed"
    return _json({**job, **done})


@tool
def verify_export(file: str, expected_duration: float | None = None, expected_size: str | None = None,
                  expected_fps: float | None = None, full_decode: bool = False) -> str:
    """Check a finished local MP4 or MOV. Returns ok, errors, warnings and measured video/audio properties.

    Optional expectations: duration in seconds (one frame tolerance), size e.g. 3840x2160, fps e.g. 29.97
    (0.01 tolerance). By default only probe metadata. full_decode also decodes the first video track and
    all audio tracks to check for errors and count video frames. This can take several minutes for 4K.
    """
    return _json(verify.check(file, expected_duration, expected_size, expected_fps, full_decode))


@tool
def dji_export_status() -> str:
    """DJI Studio's recent exports: status, output file, size so far."""
    return _json(gui.export_jobs())


def main() -> None:
    if "--version" in sys.argv[1:]:
        print(f"dji-avata360-mcp {version('dji-avata360-mcp')}")
        return
    mcp.run("stdio")


if __name__ == "__main__":
    main()
