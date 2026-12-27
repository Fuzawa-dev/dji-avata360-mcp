"""Read and write DJI Studio (1.0.x, "nova" draft format) projects.

Layout, mapped from DJI Studio 1.0.0.30440:
  %LOCALAPPDATA%/DJI Studio/media_db/data.db      table project_draft_v2: id, name, suffixNumber, duration (1/30000 s)
  %LOCALAPPDATA%/DJI Studio/project_json.json      {"openedProject": [ids of open tabs]}
  %LOCALAPPDATA%/DJI Studio/project/<id>/nova/draft.proj/<generation>/draft.json
      {"signature": crc32(compact JSON of data), "signature_method": "crc32", "data": {"nodes": [...]}}

Units: all times are microseconds. Track clip {"s","e"} and PanoramaVideo.time_range are timeline
time; SourceRangeFilter.source_range is [in, out] in source time; keyframe "p" is SOURCE time.
Keyframe "v" = [pitch rad, yaw rad, roll rad, fov deg, distortion]; "e" = easing (3 = smoothstep).
DJI omits zero-valued fields ("p": 0, "s": 0).
"""
from __future__ import annotations

import base64
import json
import math
import os
import shutil
import sqlite3
import tempfile
import time
import uuid
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import psutil

from . import install, media

DJI_ROOT = Path(os.environ.get("LOCALAPPDATA", "")) / "DJI Studio"
PROJECTS = DJI_ROOT / "project"
DATA_DB = DJI_ROOT / "media_db" / "data.db"
OPEN_JSON = DJI_ROOT / "project_json.json"
BACKUPS = Path(os.environ.get("DJI360_BACKUPS") or Path(os.environ.get("LOCALAPPDATA", "")) / "dji-avata360-mcp" / "backups")
LUT_DLOGM = "LOG_Avata360_DLogM"


def new_id() -> str:
    return base64.urlsafe_b64encode(uuid.uuid4().bytes).decode().rstrip("=")


def dump_signed(data: dict) -> str:
    s = json.dumps(data, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return '{"signature":"%s","signature_method":"crc32","data":%s}' % (format(zlib.crc32(s.encode("utf-8")), "08x"), s)


def studio_processes() -> list[psutil.Process]:
    """The DJI Studio editor itself. Its helpers run the same exe with --type=..., such as the quick look that
    previews .OSV files in Explorer; they have no window and keep no project open."""
    found = []
    # On Windows reading every process's command line can take seconds per UI check.
    for p in psutil.process_iter(["name"]):
        if (p.info.get("name") or "").lower() != "dji studio.exe":
            continue
        try:
            if any(a.startswith("--type=") for a in p.cmdline()):
                continue
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            pass  # treat an inaccessible editor as running for write protection
        found.append(p)
    return found


def studio_running() -> bool:
    return bool(studio_processes())


def open_project_ids(*, strict: bool = False, with_tab_check: bool = False) -> list[int]:
    """Listing projects is best-effort. Never assume they are closed when writing."""
    try:
        state = json.loads(OPEN_JSON.read_text(encoding="utf-8-sig"))
        # During recovery Studio can omit the list entirely. Only a caller
        # checking the visible tabs may treat this as an empty *recorded* list.
        if with_tab_check and state == {"isNormalClosed": False}:
            return []
        ids = state["openedProject"]
        if not isinstance(ids, list) or not all(type(x) is int or isinstance(x, str) and x.isdecimal() for x in ids):
            raise ValueError("invalid openedProject")
        return [int(x) for x in ids]
    except (OSError, ValueError, KeyError, TypeError) as e:
        if strict:
            raise RuntimeError(f"Cannot verify which projects are open in DJI Studio ({OPEN_JSON}). "
                               "Retry after Studio finishes saving, or quit Studio first.") from e
        return []


def _db_rows(sql: str) -> list[tuple]:
    try:
        con = sqlite3.connect(f"file:{DATA_DB.as_posix()}?mode=ro", uri=True, timeout=2)
        try:
            return con.execute(sql).fetchall()
        finally:
            con.close()
    except sqlite3.OperationalError:
        tmp = Path(tempfile.gettempdir()) / f"dji360_data_{os.getpid()}.db"
        shutil.copy2(DATA_DB, tmp)
        con = sqlite3.connect(tmp)
        try:
            return con.execute(sql).fetchall()
        finally:
            con.close()


@dataclass
class ProjectInfo:
    id: int
    name: str
    duration_s: float
    modified: str
    created: str
    path: str
    format: str
    open_in_studio: bool

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def _fmt_ms(ms: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000)) if ms else ""


def project_dir(pid: int) -> Path:
    return PROJECTS / str(pid)


def draft_dir(pid: int) -> Path:
    return project_dir(pid) / "nova" / "draft.proj"


def list_projects() -> list[ProjectInfo]:
    rows = _db_rows("select id, name, suffixNumber, duration, modifyTime, createTime, projectPath "
                    "from project_draft_v2 where coalesce(is_deleted,0)=0 order by modifyTime desc")
    opened = set(open_project_ids()) if studio_running() else set()
    out = []
    for pid, name, suffix, dur, mtime, ctime, ppath in rows:
        d = Path(ppath or PROJECTS) / str(pid)
        fmt = "nova" if (d / "nova" / "draft.proj").is_dir() else ("legacy" if any(d.glob("*.proj")) else "missing")
        out.append(ProjectInfo(pid, f"{name} ({suffix})" if suffix else name, round((dur or 0) / 30000, 2),
                               _fmt_ms(mtime), _fmt_ms(ctime), str(d), fmt, pid in opened))
    return out


def legacy_file(pid: int) -> Path | None:
    """The project file of a project made before the "nova" format."""
    files = [p for p in project_dir(pid).glob("*.proj") if p.is_file()]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def latest_generation(pid: int) -> Path:
    d = draft_dir(pid)
    gens = [int(p.name) for p in d.iterdir() if p.is_dir() and p.name.isdigit()] if d.is_dir() else []
    if not gens:
        old = " It was made with an older DJI Studio: it can be read, not written." if legacy_file(pid) else ""
        raise FileNotFoundError(f"project {pid} has no timeline in the current format.{old}")
    return d / str(max(gens)) / "draft.json"


def load(pid: int) -> tuple[Path, dict]:
    p = latest_generation(pid)
    return p, json.loads(p.read_text(encoding="utf-8"))


def load_for_write(pid: int) -> tuple[Path, dict]:
    """Like load, but refuses a draft that is not in the known format (DJI Studio may change it in an update)."""
    check_writable(pid)
    path = latest_generation(pid)
    raw = path.read_text(encoding="utf-8")
    try:
        doc = json.loads(raw)
        nodes = doc["data"]["nodes"]
        by = {n["id"]: n for n in nodes}
        root, = [n for n in nodes if n["__type__"] == "Draft"]
        known = (doc.get("signature_method") == "crc32" and len(by) == len(nodes)
                 and by[root["draft_settings"]]["__type__"] == "DraftSettings"
                 and isinstance(root["tracks"], list)
                 and all(by[t]["__type__"] == "Track" for t in root["tracks"]))
        body = raw[raw.index('"data":') + len('"data":'):raw.rindex("}")].strip()
        signed = format(zlib.crc32(body.encode("utf-8")), "08x") == doc["signature"]
    except (ValueError, KeyError, TypeError):
        known = signed = False
    if not (known and signed):
        raise RuntimeError(f"project {pid} is not in the project format this server knows, so it was left alone. "
                           f"{install.version_warning() or 'The draft file may be damaged.'}")
    return path, doc


@contextmanager
def _writer(pid: int):
    """Keep concurrent MCP processes out of the check/backup/replace window."""
    lock = draft_dir(pid).parent / ".dji360-write.lock"  # outside the backup tree
    delete_on_close = getattr(os, "O_TEMPORARY", 0)  # Windows also releases it on a crash
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY | delete_on_close)
    except FileExistsError as e:
        raise RuntimeError(f"another write to project {pid} is in progress. Retry later.") from e
    try:
        yield
    finally:
        os.close(fd)
        if not delete_on_close:
            lock.unlink(missing_ok=True)


def _commit(pid: int, path: Path, doc: dict, *, backup_first: bool) -> Path | None:
    """The original signature stays on doc while its data is edited in memory."""
    def check_current() -> None:
        current, latest = load_for_write(pid)
        if current != path or latest["signature"] != doc["signature"]:
            raise RuntimeError(f"project {pid} changed during editing. Read it again before retrying.")

    with _writer(pid):
        check_current()
        saved = backup(pid) if backup_first else None
        tmp = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".dji360-", suffix=".tmp", delete=False)
        try:
            with tmp:
                tmp.write(dump_signed(doc["data"]).encode("utf-8"))
                tmp.flush()
                os.fsync(tmp.fileno())
            check_current()  # Studio may have reopened or saved while we were copying
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
        return saved


# ---------------------------------------------------------------- reading

def _deg(r: float) -> float:
    return round(math.degrees(r), 2)


def _kf_out(k: dict, in_us: int) -> dict:
    v = k.get("v", [0, 0, 0, 60, 1])
    return {"t": round((k.get("p", 0) - in_us) / 1e6, 3), "yaw": _deg(v[1]), "pitch": _deg(v[0]),
            "roll": _deg(v[2]), "fov": round(v[3], 2), "distortion": round(v[4], 3), "ease": k.get("e", 0)}


def summarize(doc: dict) -> dict:
    nodes = doc["data"]["nodes"]
    by = {n["id"]: n for n in nodes}
    draft = next(n for n in nodes if n["__type__"] == "Draft")
    settings = by.get(draft.get("draft_settings"), {})
    tracks = []
    for ti, tid in enumerate(draft.get("tracks", [])):
        tr = by.get(tid, {})
        clips = []
        for c in tr.get("clips", []):
            node = by.get(c["id"], {})
            filt = {f["k"]: by.get(f["v"], {}) for f in node.get("filters", [])}
            asset = by.get(node.get("resource_asset"), {})
            sr = filt.get("SourceRangeFilter", {}).get("source_range", [0, 0])
            item = {"clip_id": c["id"], "type": node.get("__type__"), "file": asset.get("locator"),
                    "timeline": [round(c.get("s", 0) / 1e6, 3), round(c["e"] / 1e6, 3)],
                    "source_in": round(sr[0] / 1e6, 3), "source_out": round(sr[1] / 1e6, 3)}
            if node.get("__type__") == "PanoramaVideo":
                pf = filt.get("PanoramaFilter", {})
                item["view_mode"] = "拍摄视角 (camera view)" if node.get("view_type") == 2 else "自由视角 (free view)"
                kfs = by.get(node.get("freedom_kfs_id"), {}).get("keyframes", [])
                item["keyframes"] = [_kf_out(k, sr[0]) for k in kfs]
                fv = by.get(node.get("freedom_view_id"), {}).get("view_param")
                if fv and not kfs:
                    item["static_view"] = _kf_out({"v": fv, "p": sr[0]}, sr[0])
                item["stabilize"] = bool(pf.get("stabilize_inter_frame_freedom", pf.get("stabilize_inter_frame", 0)))
                item["horizon_correct"] = bool(pf.get("horizon_correct_freedom", pf.get("horizon_correct", 0)))
                item["dlogm_lut"] = "LutRecoveryFilter" in filt
            clips.append(item)
        tracks.append({"track": ti, "id": tid, "type": tr.get("type"), "clips": clips})
    return {"fps": settings.get("fps"), "ratio": settings.get("ratio"), "tracks": tracks}


LEGACY_TICKS = 30000  # per second
LEGACY_MODES = {"1": "自由视角 (free view)", "2": "拍摄视角 (camera view)", "3": "自由视角, 方向锁定 (free view, direction lock)"}


def _legacy_view(p: dict) -> dict:
    return {"yaw": round(p.get("hDegree", 0), 2), "pitch": round(p.get("vDegree", 0), 2),
            "roll": round(p.get("rotationZ", 0), 2), "fov": round(p.get("fov", 60), 2),
            "distortion": round(p.get("distortion", 1), 3)}


def summarize_legacy(doc: dict) -> dict:
    """The same outline as summarize() for a project made before the "nova" format."""
    profile, tracks = doc.get("profile", {}), []
    for ti, tr in enumerate(doc.get("video", {}).get("tractor", [])):
        clips = []
        for f in tr.get("fragments", []):
            start, a, b = (f.get(k, 0) / LEGACY_TICKS for k in ("framein", "in", "out"))
            item = {"file": f.get("path"), "timeline": [round(start, 3), round(start + f.get("length", 0) / LEGACY_TICKS, 3)],
                    "source_in": round(a, 3), "source_out": round(b, 3)}
            if f.get("speed", 1) != 1:
                item["speed"] = f["speed"]
            filters = f.get("filters", [])
            pano = next((x for x in filters if x.get("id") == "mika.panorama"), None)
            if pano:
                v = {q.get("name"): q.get("value") for q in pano.get("para", [])}
                mode = str(v.get("panorama_cus_viewing_mode") or "")
                keys = json.loads(v.get(f"panorama_cus_key_Frames_{mode}") or "[]")
                item["view_mode"] = LEGACY_MODES.get(mode, f"mode {mode}")
                item["keyframes"] = [{"t": round(k.get("position", 0) / LEGACY_TICKS - a, 3), **_legacy_view(k.get("params", {})),
                                      "ease": k.get("transition", 0)} for k in keys]
                still = v.get(f"panorama_cus_preview_params_{mode}")
                if still and not keys:
                    item["static_view"] = _legacy_view(json.loads(still))
                item["lut"] = next((x.get("slug") for x in filters if str(x.get("slug") or "").startswith("LOG_")), None)
            clips.append(item)
        tracks.append({"track": ti, "clips": clips})
    return {"fps": profile.get("framerate"), "ratio": _ratio(profile.get("width"), profile.get("height")), "tracks": tracks}


def _ratio(w: int | None, h: int | None) -> list[int] | None:
    g = math.gcd(w or 0, h or 0)
    return [w // g, h // g] if w and h else None


# ---------------------------------------------------------------- writing

@dataclass
class ClipSpec:
    file: str
    source_in: float
    source_out: float
    keyframes: list[dict]
    stabilize: bool = True
    horizon_correct: bool = True
    dlogm_lut: bool | None = None  # None = auto from the SRT colour mode


def _kf_in(k: dict, in_us: int) -> dict:
    d = {"v": [math.radians(float(k.get("pitch", 0))), math.radians(float(k.get("yaw", 0))),
               math.radians(float(k.get("roll", 0))), float(k.get("fov", 60)), float(k.get("distortion", 1.0))],
         **({"e": int(k.get("ease", 3))} if int(k.get("ease", 3)) else {})}
    p = in_us + int(round(float(k.get("t", 0)) * 1e6))
    if p:
        d = {"p": p, **d}
    return d


def unwrap_yaw(keyframes: list[dict]) -> list[dict]:
    """DJI interpolates yaw numerically; make each step take the short way round."""
    out, prev = [], None
    for k in sorted(keyframes, key=lambda k: float(k.get("t", 0))):
        k = dict(k)
        y = float(k.get("yaw", 0))
        if prev is not None:
            while y - prev > 180:
                y -= 360
            while y - prev < -180:
                y += 360
        k["yaw"] = y
        prev = y
        out.append(k)
    return out


def _clip_nodes(spec: ClipSpec, track_id: str, t0: int, t1: int, in_us: int, out_us: int,
                asset_id: str, lut_asset_id: str | None) -> tuple[str, list[dict]]:
    c, ab, sr, pf, fv, vv, fk, vk = (new_id() for _ in range(8))
    filters = [{"k": "AudioBasicFilter", "v": ab}]
    nodes = [{"__type__": "AudioBasicFilter", "id": ab, "parent_id": c, "layer": -1, "local_range": [0, 0], "volume": 1.0}]
    if lut_asset_id:
        lf = new_id()
        filters.append({"k": "LutRecoveryFilter", "v": lf})
        nodes.append({"__type__": "LutRecoveryFilter", "id": lf, "parent_id": c, "resource_asset": lut_asset_id,
                      "layer": -1, "local_range": [0, 0], "factor": 1.0})
    st, hz = int(spec.stabilize), int(spec.horizon_correct)
    filters += [{"k": "PanoramaFilter", "v": pf}, {"k": "SourceRangeFilter", "v": sr}]
    kfs = [_kf_in(k, in_us) for k in unwrap_yaw(spec.keyframes)] if spec.keyframes else []
    base_view = kfs[0]["v"] if kfs else [0.0, 0.0, 0.0, 60.0, 1.0]
    nodes += [
        {"__type__": "PanoramaFilter", "id": pf, "parent_id": c, "layer": -1, "local_range": [0, 0], "base_mode": -1,
         "de_distortion": 1, "viewing_mode": 6, "stitcher_color_adjust": 1, "stitcher_sdk": 1,
         "stabilize_intra_frame": st, "stabilize_inter_frame": st, "horizon_correct": hz,
         "stabilize_intra_frame_freedom": st, "stabilize_inter_frame_freedom": st, "horizon_correct_freedom": hz,
         "diff_color_intensity": 2},
        {"__type__": "SourceRangeFilter", "id": sr, "parent_id": c, "layer": -1, "local_range": [0, 0],
         "source_range": [in_us, out_us], "speed": 1.0},
        {"__type__": "PanoramaViewData", "id": fv, "parent_id": c, "view_param": base_view, "view_offset": [0.0] * 5},
        {"__type__": "PanoramaViewData", "id": vv, "parent_id": c, "view_type": 2,
         "view_param": [0.0, 0.0, 0.0, 60.0, 1.0], "view_offset": [0.0] * 5},
        {"__type__": "PanoramaViewKeyframes", "id": fk, "parent_id": c, **({"keyframes": kfs} if kfs else {})},
        {"__type__": "PanoramaViewKeyframes", "id": vk, "parent_id": c, "view_type": 2},
        {"__type__": "PanoramaVideo", "id": c, "parent_id": track_id, "resource_asset": asset_id,
         "time_range": [t0, t1], "filters": filters, "media_cate": 7, "freedom_view_id": fv, "viewing_view_id": vv,
         "freedom_kfs_id": fk, "viewing_kfs_id": vk},
    ]
    return c, nodes


def _descendants(nodes: list[dict], root_ids: set[str]) -> set[str]:
    kids = set(root_ids)
    changed = True
    while changed:
        changed = False
        for n in nodes:
            if n.get("parent_id") in kids and n["id"] not in kids:
                kids.add(n["id"])
                changed = True
    return kids


def backup(pid: int) -> Path:
    parent = BACKUPS / f"project{pid}"
    parent.mkdir(parents=True, exist_ok=True)
    dst = Path(tempfile.mkdtemp(dir=parent, prefix=time.strftime("%Y%m%d-%H%M%S-")))
    # An interrupted copy must not look like a restorable draft.
    shutil.copytree(draft_dir(pid), dst / "draft.partial")
    (dst / "draft.partial").rename(dst / "draft.proj")
    return dst


def parse_ratio(ratio: str) -> tuple[int, int]:
    parts = [s.strip() for s in ratio.replace("/", ":").split(":")]
    if len(parts) != 2 or not all(s.isdecimal() and int(s) > 0 for s in parts):
        raise ValueError("aspect ratio must be two positive integers, e.g. 16:9 or 9/16")
    return int(parts[0]), int(parts[1])


def make_blank(pid: int, ratio: str | None = None) -> None:
    """Empty a (freshly duplicated) project: one video track, no clips."""
    path, doc = load_for_write(pid)
    nodes = doc["data"]["nodes"]
    d = next(n for n in nodes if n["__type__"] == "Draft")
    settings = next(n for n in nodes if n["id"] == d["draft_settings"])
    if ratio is not None:
        settings["ratio"] = list(parse_ratio(ratio))
    track = {"__type__": "Track", "id": new_id(), "parent_id": d["id"], "type": 1, "volume": 1.0}
    d["tracks"], d["assets"] = [track["id"]], []
    doc["data"]["nodes"] = [track, d, settings]
    _commit(pid, path, doc, backup_first=False)


def verified_open_ids() -> list[int]:
    """Check the actual editor as well: Studio omits crash-restored tabs from its JSON."""
    if not studio_running():
        return []
    from . import gui
    with gui.studio(launch=False) as st:
        return gui.project_tabs(st)


def check_writable(pid: int) -> None:
    if pid in verified_open_ids():
        raise RuntimeError(f"project {pid} is open in DJI Studio. Close its tab first (dji_close_project), "
                           "otherwise DJI Studio overwrites the change when it saves.")


def _main_track(tracks: list[dict], by: dict[str, dict]) -> dict | None:
    """The video track to fill: the first one holding video, else an empty one. Never a track that holds
    anything else, such as music."""
    def is_video(clip: dict) -> bool:
        return "Video" in str(by.get(clip["id"], {}).get("__type__"))

    video = [t for t in tracks if t.get("type") == 1 and all(is_video(c) for c in t.get("clips", []))]
    return next((t for t in video if t.get("clips")), None) or next(iter(video), None)


def check_export_cut(pid: int, expected_duration: float | None, expected_clips: int | None) -> None:
    """Studio can silently shorten the main track when resolving offline media."""
    if expected_duration is None and expected_clips is None:
        return
    if expected_duration is not None and not 0 < expected_duration < float("inf"):
        raise ValueError("expected_duration must be positive and finite")
    if expected_clips is not None and expected_clips < 1:
        raise ValueError("expected_clips must be at least 1")
    _, doc = load(pid)
    nodes = doc["data"]["nodes"]
    by = {n["id"]: n for n in nodes}
    root = next(n for n in nodes if n["__type__"] == "Draft")
    track = _main_track([by[k] for k in root.get("tracks", [])], by)
    clips = (track or {}).get("clips", [])
    duration = max((c["e"] for c in clips), default=0) / 1e6
    num, den = by[root["draft_settings"]].get("fps", [30, 1])
    mismatch = []
    if expected_clips is not None and len(clips) != expected_clips:
        mismatch.append(f"{len(clips)} clips, expected {expected_clips}")
    if expected_duration is not None and abs(duration - expected_duration) > den / num + 1e-6:
        mismatch.append(f"{duration:g}s, expected {expected_duration:g}s")
    if mismatch:
        raise ValueError(f"Project {pid} main video track: {', '.join(mismatch)}. "
                         "Export stopped. Check for missing media and read the project again.")


def write_timeline(pid: int, clips: list[ClipSpec], ratio: str | None = None, fps: int | None = None,
                   dry_run: bool = False, *, snapshot: tuple[Path, dict] | None = None) -> dict:
    """Replace the main video track. Pass a fresh load_for_write result if planning started earlier.

    The supplied snapshot is edited in memory and checked against the disk before committing.
    """
    if not clips:
        raise ValueError("clips is empty")
    path, doc = snapshot if snapshot is not None else load_for_write(pid)
    nodes: list[dict] = doc["data"]["nodes"]
    by = {n["id"]: n for n in nodes}
    draft = next(n for n in nodes if n["__type__"] == "Draft")
    settings = by[draft["draft_settings"]]
    if fps is not None:
        if fps <= 0:
            raise ValueError("fps must be positive")
        settings["fps"] = [int(fps), 1]
    if ratio is not None:
        settings["ratio"] = list(parse_ratio(ratio))
    f = settings.get("fps", [30, 1])
    if f[0] <= 0 or f[1] <= 0:
        raise ValueError(f"invalid project frame rate {f}")
    fps_v = f[0] / f[1]

    tracks = [by[t] for t in draft.get("tracks", []) if t in by]
    main = _main_track(tracks, by)
    if main is None:
        main = {"__type__": "Track", "id": new_id(), "parent_id": draft["id"], "type": 1, "volume": 1.0}
        nodes.append(main)
        draft["tracks"].append(main["id"])
    old_clip_ids = {c["id"] for c in main.get("clips", [])}
    drop = _descendants(nodes, old_clip_ids)
    nodes[:] = [n for n in nodes if n["id"] not in drop]
    for n in nodes:
        if n["__type__"] == "Asset":
            n["ref_nodes"] = [r for r in n.get("ref_nodes", []) if r not in drop]
    keep_assets = {n["id"] for n in nodes if n["__type__"] == "Asset" and n.get("ref_nodes")}
    nodes[:] = [n for n in nodes if n["__type__"] != "Asset" or n["id"] in keep_assets]
    draft["assets"] = [a for a in draft.get("assets", []) if a in keep_assets]

    def asset_for(file: str, info: media.OsvInfo) -> dict:
        loc = media.norm(Path(file).resolve())
        for n in nodes:
            if n["__type__"] == "Asset" and n.get("type") == 1 and str(n.get("locator", "")).lower() == loc.lower():
                return n
        n = {"__type__": "Asset", "id": new_id(), "type": 1, "locator": loc, "duration_us": int(info.duration * 1e6),
             "width": info.lens_size or 3840, "height": info.lens_size or 3840, "checksum_method": "md5",
             "checksum": "", "name": Path(loc).name, "ref_nodes": []}
        nodes.append(n)
        draft["assets"].append(n["id"])
        return n

    def lut_asset() -> dict:
        for n in nodes:
            if n["__type__"] == "Asset" and n.get("locator") == LUT_DLOGM:
                return n
        n = {"__type__": "Asset", "id": new_id(), "type": 17, "scheme": 5, "locator": LUT_DLOGM, "name": LUT_DLOGM,
             "ref_nodes": []}
        nodes.append(n)
        draft["assets"].append(n["id"])
        return n

    main["clips"] = []
    cursor = 0
    report = []
    for spec in clips:
        info = media.require_osv(spec.file)
        in_us = int(round(spec.source_in * 1e6))
        if not 0 <= spec.source_in < spec.source_out or spec.source_in >= info.duration:
            raise ValueError(f"{spec.file}: bad source range {spec.source_in}-{spec.source_out} (file is {info.duration:.2f}s)")
        frames = media.output_frames(spec.source_in, min(spec.source_out, info.duration), fps_v)
        out_us = min(int(info.duration * 1e6), in_us + int(round(frames * 1e6 / fps_v)))
        t0, t1 = cursor, int(round((round(cursor * fps_v / 1e6) + frames) * 1e6 / fps_v))
        asset = asset_for(spec.file, info)
        use_lut = spec.dlogm_lut if spec.dlogm_lut is not None else (info.color_mode or "").lower().startswith("dlog")
        lut = lut_asset() if use_lut else None
        cid, cnodes = _clip_nodes(spec, main["id"], t0, t1, in_us, out_us, asset["id"], lut["id"] if lut else None)
        nodes.extend(cnodes)
        asset["ref_nodes"].append(cid)
        if lut:
            lut["ref_nodes"] += [n["id"] for n in cnodes if n["__type__"] == "LutRecoveryFilter"]
        main["clips"].append({**({"s": t0} if t0 else {}), "e": t1, "id": cid})
        report.append({"file": Path(spec.file).name, "timeline": [round(t0 / 1e6, 3), round(t1 / 1e6, 3)],
                       "source": [round(in_us / 1e6, 3), round(out_us / 1e6, 3)], "keyframes": len(spec.keyframes),
                       "dlogm_lut": bool(lut)})
        cursor = t1
    nodes[:] = [n for n in nodes if not (n["__type__"] == "Asset" and not n.get("ref_nodes"))]
    live = {n["id"] for n in nodes}
    draft["assets"] = [a for a in draft["assets"] if a in live]

    result = {"project": pid, "draft": str(path), "duration": round(cursor / 1e6, 3), "clips": report,
              "fps": settings.get("fps"), "ratio": settings.get("ratio")}
    if warning := install.version_warning():
        result["warning"] = warning
    if dry_run:
        result["dry_run"] = True
        return result
    result["backup"] = str(_commit(pid, path, doc, backup_first=True))
    return result
