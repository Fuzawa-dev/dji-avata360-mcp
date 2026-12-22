"""OSV / LRF probing and frame extraction with ffmpeg."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

import numpy as np

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def run(cmd: list[str], timeout: float | None = 600, binary: bool = False) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, text=not binary,
                              creationflags=NO_WINDOW, **({} if binary else {"encoding": "utf-8", "errors": "replace"}))
    except FileNotFoundError as e:
        raise RuntimeError(f"{cmd[0]} was not found. Install ffmpeg and make sure it is on PATH "
                           "(for example: winget install Gyan.FFmpeg), then restart the MCP client.") from e


def norm(path: str | os.PathLike) -> str:
    return str(Path(path)).replace("\\", "/")


@dataclass
class OsvInfo:
    path: str
    duration: float
    fps: float
    lens_size: int
    video_streams: int
    lrf: str | None
    srt: str | None
    recorded_at: str | None
    color_mode: str | None
    size_mb: float

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def _fps(rate: str) -> float:
    try:
        n, d = rate.split("/")
        return float(n) / float(d) if float(d) else 0.0
    except Exception:
        return 0.0


def sidecar(path: str, ext: str) -> str | None:
    p = Path(path)
    for cand in (p.with_suffix(ext), p.with_suffix(ext.lower())):
        if cand.exists():
            return norm(cand)
    return None


def recorded_time(path: str) -> str | None:
    m = re.search(r"(\d{14})", Path(path).name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y%m%d%H%M%S").isoformat(sep=" ")
    except ValueError:
        return None


def color_mode(srt: str | None) -> str | None:
    if not srt:
        return None
    try:
        with open(srt, encoding="utf-8", errors="replace") as f:
            head = f.read(4000)
        m = re.search(r"color_md:\s*([\w-]+)", head)
        return m.group(1) if m else None
    except OSError:
        return None


def probe(path: str) -> OsvInfo:
    path = norm(path)
    if not Path(path).exists():
        raise FileNotFoundError(path)
    r = run([FFPROBE, "-v", "error", "-show_entries",
             "stream=index,codec_type,width,height,r_frame_rate:format=duration,size", "-of", "json", path], 60)
    if r.returncode:
        raise RuntimeError(f"ffprobe failed: {r.stderr.strip()[:400]}")
    j = json.loads(r.stdout)
    vids = [s for s in j.get("streams", []) if s.get("codec_type") == "video" and s.get("width", 0) > 1000
            and s.get("width") == s.get("height")]
    srt = sidecar(path, ".SRT")
    return OsvInfo(
        path=path,
        duration=float(j["format"].get("duration", 0)),
        fps=_fps(vids[0]["r_frame_rate"]) if vids else 0.0,
        lens_size=vids[0]["width"] if vids else 0,
        video_streams=len(vids),
        lrf=sidecar(path, ".LRF"),
        srt=srt,
        recorded_at=recorded_time(path),
        color_mode=color_mode(srt),
        size_mb=round(int(j["format"].get("size", 0)) / 1e6, 1),
    )


def list_osv(folder: str, recursive: bool = False) -> tuple[list[OsvInfo], list[dict]]:
    """The readable .OSV files of a folder, and those that are not (a recording cut short by a crash or a flat
    battery has no index and cannot be opened)."""
    root = Path(folder)
    if not root.is_dir():
        raise NotADirectoryError(folder)
    it = root.rglob("*") if recursive else root.iterdir()
    files = sorted(p for p in it if p.suffix.lower() == ".osv")

    def look(p: Path) -> OsvInfo | dict:
        try:
            info = probe(str(p))
            if info.video_streams >= 2 and info.duration > 0:
                return info
            return {"path": info.path, "size_mb": info.size_mb, "error": "no 360° video in this file"}
        except (RuntimeError, KeyError, ValueError) as e:
            cut = "moov atom not found" in str(e)
            return {"path": norm(p), "size_mb": round(p.stat().st_size / 1e6, 1),
                    "error": "damaged or unfinished recording" if cut else str(e)[:200]}

    with ThreadPoolExecutor(4) as pool:
        found = list(pool.map(look, files))
    return [x for x in found if isinstance(x, OsvInfo)], [x for x in found if isinstance(x, dict)]


@lru_cache(maxsize=256)
def frame_grid(src: str) -> tuple[Fraction, int]:
    """Frame rate and number of frames of the first video stream; frame k is shown at k / rate."""
    r = run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate,nb_frames,duration",
             "-of", "json", src], 60)
    try:
        s = json.loads(r.stdout)["streams"][0]
        rate = Fraction(s["r_frame_rate"])
        return rate, int(s.get("nb_frames") or round(float(s["duration"]) * rate))
    except (KeyError, IndexError, ValueError, ZeroDivisionError) as e:
        raise RuntimeError(f"cannot read the frame rate of {src}: {r.stderr.strip()[:300]}") from e


def frame_at(src: str, t: float) -> tuple[int, float, float]:
    """The frame of `src` on screen at t, which is the last one that has begun (DJI Studio does the same): its
    number, its time, and where to seek so that ffmpeg starts with it."""
    rate, count = frame_grid(src)
    k = int(np.clip(np.floor(t * float(rate) + 0.02), 0, max(0, count - 1)))
    return k, float(k / rate), max(0.0, float((k - Fraction(1, 2)) / rate))


def dual_fisheye_frame(path: str, t: float, prefer_proxy: bool = True, lens: int = 960,
                       lag: float = 0.0) -> tuple[np.ndarray, float]:
    """The raw side-by-side dual-fisheye frame (H x 2H x 3 RGB) on screen at source time t, and its exact time.

    `lag` is how much later than its own time a proxy frame was taken (telemetry.Attitude.lag)."""
    path = norm(path)
    lrf = sidecar(path, ".LRF") if path.lower().endswith(".osv") else None
    if (prefer_proxy and lrf) or path.lower().endswith(".lrf"):
        src = lrf if (prefer_proxy and lrf) else path
        lag = lag if src == lrf else 0.0
        graph = f"[0:v:0]scale={2 * lens}:{lens}"
    else:
        src, lag = path, 0.0
        graph = f"[0:v:0]scale={lens}:{lens}[a];[0:v:1]scale={lens}:{lens}[b];[a][b]hstack"
    _, at, seek = frame_at(src, t - lag)
    cmd = [FFMPEG, "-v", "error", "-ss", f"{seek:.4f}", "-i", src, "-filter_complex",
           graph + ",format=rgb24", "-frames:v", "1", "-f", "rawvideo", "-"]
    r = run(cmd, 120, binary=True)
    need = 2 * lens * lens * 3
    if r.returncode or len(r.stdout) < need:
        raise RuntimeError(f"ffmpeg frame extraction failed at {t}s: {r.stderr.decode('utf-8', 'replace')[-400:]}")
    return np.frombuffer(r.stdout[:need], np.uint8).reshape(lens, 2 * lens, 3), at + lag


def dual_fisheye_frames(path: str, start: float, end: float, step: float, lens: int = 960, chunk: float = 4.0,
                        backward: bool = False, lag: float = 0.0):
    """Raw dual-fisheye frames about every `step` seconds from start to end, as (time, frame) with each frame's own
    time; from the end back to the start if `backward`. Decodes a few seconds at a time. `lag` as above."""
    path = norm(path)
    lrf = sidecar(path, ".LRF") if path.lower().endswith(".osv") else None
    lag = lag if lrf else 0.0
    start, end = max(0.0, start - lag), max(0.0, end - lag)
    src = lrf or path
    scale = f"scale={2 * lens}:{lens}" if lrf or path.lower().endswith(".lrf") else None
    edges = [x for x in np.arange(start, end, chunk)] or [start]
    spans = [(x, min(end, x + chunk)) for x in edges]
    if backward:
        spans = spans[::-1]
    need = 2 * lens * lens * 3
    for lo, hi in spans:
        pick = (f"select='gte(t\\,{lo - 0.02:.3f})*lte(t\\,{hi + 0.02:.3f})*"
                f"(isnan(prev_selected_t)+gte(t-prev_selected_t\\,{step * 0.9:.3f}))'")
        if scale:
            graph = f"[0:v:0]{pick},showinfo,{scale},format=rgb24"
        else:
            graph = (f"[0:v:0]{pick},showinfo,scale={lens}:{lens}[a];[0:v:1]{pick},scale={lens}:{lens}[b];"
                     f"[a][b]hstack,format=rgb24")
        cmd = [FFMPEG, "-v", "info", "-copyts", "-ss", f"{max(0.0, lo - 0.5):.3f}", "-t", f"{hi - lo + 0.6:.3f}",
               "-i", src, "-filter_complex", graph, "-fps_mode", "passthrough", "-f", "rawvideo", "-"]
        r = run(cmd, 600, binary=True)
        times = [float(x) for x in re.findall(rb"pts_time:\s*([\d.]+)", r.stderr)]
        n = min(len(times), len(r.stdout) // need)
        if r.returncode or not n:
            raise RuntimeError(f"ffmpeg could not read frames {lo:.1f}-{hi:.1f}s: "
                               f"{r.stderr.decode('utf-8', 'replace')[-300:]}")
        pairs = [(times[i] + lag, np.frombuffer(r.stdout[i * need:(i + 1) * need], np.uint8).reshape(lens, 2 * lens, 3))
                 for i in range(n)]
        yield from (pairs[::-1] if backward else pairs)
