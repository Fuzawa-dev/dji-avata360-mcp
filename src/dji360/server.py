"""MCP server: edit DJI Avata 360 panoramic footage through DJI Studio."""
from __future__ import annotations

import functools
import json
import sys
from importlib.metadata import version
from typing import Any

import numpy as np
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import draft, follow, gui, install, media, moments, previews, projection as P, render as R, telemetry, track
from .specs import Clip, Follow, Keyframe, Sighting, View, sequence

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
 2. preview_views / preview_path to check framing and moves (these match DJI Studio's render)
    To hold a fixed subject (lighthouse, rock, house) in frame while the aircraft flies past it, do not guess
    keyframes: mark it once (its yaw/pitch at a moment where it is clearly visible) with track_subject, check the
    sheet it returns, and pass its sightings as `follow` (or read 3 or more sightings yourself), with a style:
    flyby (room ahead, wider at the pass, then a look back), reveal (look down along the flight path, then up
    onto the subject), orbit or center; bank leans the horizon into turns. Pass the output's aspect to
    preview_path: the framing and comfort limits depend on it.
 3. dji_new_project -> dji_write_timeline -> dji_read_project. Only change one of the user's existing projects
    when they ask for it; that project must be closed in DJI Studio first (dji_close_project).
 4. dji_export to render with DJI Studio, or render_draft for a quick ffmpeg draft.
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
    info = media.probe(file)
    if not times:
        a = 0.5 if start is None else start
        b = info.duration - 0.5 if end is None else end
        count = max(1, min(12, count))
        times = [round(a + (b - a) * i / max(1, count - 1), 2) for i in range(count)] if count > 1 else [a]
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
def track_subject(file: str, t: float, yaw: float, pitch: float, start: float, end: float, count: int = 5) -> list:
    """Find a fixed subject (lighthouse, rock, house) through a stretch of footage from one mark, and return
    sightings to pass to `follow`.

    Mark it at one moment `t` (seconds into the file) where it is clearly visible, not behind anything and not tiny:
    its yaw/pitch, read off panorama_sheet. The subject is followed in the picture and checked against the flight
    path. Look at the sheet: a red cross is where it was found, a yellow one where it was hidden or lost and the
    flight path puts it. If a red cross sits on something else, mark the subject again at another moment.
    start/end: seconds into the file, at most 120 s apart.
    """
    info = media.probe(file)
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
    tiles, cache = [], {}
    for v in views[:12]:
        if v.t not in cache:
            cache[v.t] = previews.world_equirect(file, v.t, 2048)
        tiles.append(previews.view_tile(file, v.t, v.view(), aspect, 640 if len(views) > 1 else 1280, eq=cache[v.t]))
    a, b = (float(x) for x in aspect.replace("/", ":").split(":"))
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
    portrait = aspect.replace("/", ":").split(":")
    cols = 4 if float(portrait[0]) >= float(portrait[1]) else 8
    note = f"Path over {source_out - source_in:.1f}s ({count} samples)"
    if report:
        note += f". Following the subject: {json.dumps(report, ensure_ascii=False)}"
    return [note, _img(previews.grid(tiles, min(cols, count)))]


@tool
def render_draft(clips: list[Clip], output: str, aspect: str = "16:9", long_side: int = 1920,
                 use_proxy: bool = False, overwrite: bool = False) -> str:
    """Quick ffmpeg render of reframed clips (hard cuts) to an .mp4, without DJI Studio.

    Takes the same clips as dji_write_timeline. use_proxy=True renders from the low-res .LRF (fast, soft).
    An existing file is only replaced with overwrite=True. For the final video use dji_export.
    """
    paths, _, notes = sequence(clips, aspect)
    rc = [R.RenderClip(c.file, c.in_, c.out, kfs) for c, kfs in zip(clips, paths)]
    result = R.render(rc, output, aspect, long_side, use_proxy=use_proxy, overwrite=overwrite)
    return _json({**result, **({"notes": notes} if notes else {})})


# ---------------------------------------------------------------- DJI Studio projects (files)

@tool
def dji_list_projects() -> str:
    """DJI Studio projects (id, name, length, last change, whether open in DJI Studio now)."""
    warning = install.version_warning()
    return _json({"studio_running": draft.studio_running(), "studio_version": install.version(),
                  **({"warning": warning} if warning else {}), "projects": [p.as_dict() for p in draft.list_projects()]})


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
    if ratio:
        aspect = ratio
    else:
        r = draft.summarize(draft.load(project_id)[1]).get("ratio") or [16, 9]
        aspect = f"{r[0]}:{r[1]}"
    paths, reports, notes = sequence(clips, aspect)
    specs = [draft.ClipSpec(c.file, c.in_, c.out, [{"t": k.t, "ease": k.ease, **k.view.as_dict()} for k in kfs],
                            c.stabilize, c.horizon_correct, c.dlogm_lut) for c, kfs in zip(clips, paths)]
    result = draft.write_timeline(project_id, specs, ratio, dry_run=dry_run)
    for i, report in enumerate(reports):
        if report:
            result["clips"][i]["follow"] = report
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
               fps: int | None = None, bitrate: str | None = None, wait_seconds: int = 300) -> str:
    """Export a project with DJI Studio, to the export folder set in DJI Studio.

    panorama=False: the reframed video. resolution 720P/1080P/2.7K/4K, fps 24/25/30/48/50/60, bitrate 较低/推荐.
    panorama=True: full 360° video (keyframes and effects are not applied). resolution 4K/6K/8K, same fps and
    bitrate.
    Asking for a value DJI Studio does not offer is an error that lists those it does.
    Anything left out keeps DJI Studio's last-used value; DJI Studio remembers what you set.
    Returns when finished or after wait_seconds; then poll dji_export_status.
    """
    with gui.studio() as st:
        job = gui.start_export(st, project_id, name, panorama, resolution, fps, bitrate)
    done = gui.wait_export(job["job"], wait_seconds)
    return _json({**job, **done})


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
