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


def file_stamp(path: str) -> tuple[str, int, int]:
    """Identify the current contents for in-process caches, including after replacing an OSV or LRF."""
    full = os.path.abspath(path)
    stat = os.stat(full)
    return full, stat.st_size, stat.st_mtime_ns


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


@lru_cache(maxsize=256)
def _probe_video(stamp: tuple[str, int, int]) -> dict:
    path = stamp[0]
    r = run([FFPROBE, "-v", "error", "-show_entries",
             "stream=index,codec_type,width,height,r_frame_rate,nb_frames,duration:format=duration,size",
             "-of", "json", path], 60)
    if r.returncode:
        raise RuntimeError(f"ffprobe failed: {r.stderr.strip()[:400]}")
    return json.loads(r.stdout)


def _grid(stream: dict) -> tuple[Fraction, int]:
    rate = Fraction(stream["r_frame_rate"])
    count = stream.get("nb_frames")
    count = round(float(stream["duration"]) * rate) if count in (None, "", "N/A") else int(count)
    if rate <= 0 or count <= 0:
        raise ValueError("invalid frame rate or count")
    return rate, count


def probe(path: str) -> OsvInfo:
    path = norm(path)
    j = _probe_video(file_stamp(path))
    vids = [s for s in j.get("streams", []) if s.get("codec_type") == "video" and s.get("width", 0) > 1000
            and s.get("width") == s.get("height")]
    # The container can end later than the last usable pair of lens frames.
    lengths = []
    for stream in vids[:2]:
        try:
            rate, count = _grid(stream)
            lengths.append(float(count / rate))
        except (KeyError, ValueError, ArithmeticError):
            pass
    srt = sidecar(path, ".SRT")
    return OsvInfo(
        path=path,
        duration=min(lengths) if lengths else float(j["format"].get("duration", 0)),
        fps=_fps(vids[0]["r_frame_rate"]) if vids else 0.0,
        lens_size=vids[0]["width"] if vids else 0,
        video_streams=len(vids),
        lrf=sidecar(path, ".LRF"),
        srt=srt,
        recorded_at=recorded_time(path),
        color_mode=color_mode(srt),
        size_mb=round(int(j["format"].get("size", 0)) / 1e6, 1),
    )


def require_osv(path: str) -> OsvInfo:
    info = probe(path)
    if info.video_streams < 2 or not info.duration > 0:
        raise ValueError(f"{path}: no 360° video in this file")
    return info


def list_osv(folder: str, recursive: bool = False) -> tuple[list[OsvInfo], list[dict]]:
    """The readable .OSV files of a folder, and those that are not (a recording cut short by a crash or a flat
    battery has no index and cannot be opened)."""
    root = Path(folder)
    if not root.is_dir():
        raise NotADirectoryError(folder)
    it = root.rglob("*") if recursive else root.iterdir()
    files = sorted(p for p in it if p.suffix.lower() == ".osv" and p.is_file())

    def look(p: Path) -> OsvInfo | dict:
        try:
            info = probe(str(p))
            if info.video_streams >= 2 and info.duration > 0:
                return info
            return {"path": info.path, "size_mb": info.size_mb, "error": "no 360° video in this file"}
        except (RuntimeError, KeyError, ValueError, OSError, subprocess.TimeoutExpired) as e:
            cut = "moov atom not found" in str(e)
            try:
                size = round(p.stat().st_size / 1e6, 1)
            except OSError:
                size = None
            return {"path": norm(p), "size_mb": size,
                    "error": "damaged or unfinished recording" if cut else str(e)[:200]}

    with ThreadPoolExecutor(4) as pool:
        found = list(pool.map(look, files))
    return [x for x in found if isinstance(x, OsvInfo)], [x for x in found if isinstance(x, dict)]


def frame_grid(src: str) -> tuple[Fraction, int]:
    """Frame rate and number of frames of the first video stream; frame k is shown at k / rate."""
    data = _probe_video(file_stamp(src))
    try:
        return _grid(next(s for s in data["streams"] if s.get("codec_type") == "video"))
    except (StopIteration, KeyError, ValueError, ArithmeticError) as e:
        raise RuntimeError(f"cannot read the frame rate of {src}") from e


def output_frames(start: float, end: float, fps: float) -> int:
    """Quantize each trimmed clip once, the same way in drafts and in Studio."""
    return max(1, round(round((end - start) * fps, 9)))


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
        proxy = True
    else:
        src, lag = path, 0.0
        proxy = False
    _, at, seek = frame_at(src, t - lag)
    # Cache only preview-sized frames (at most 16 x 6 MiB). Reframing the same
    # instant, even via another tool, needs neither a new seek nor a new decode.
    decode = _preview_frame if lens <= 1024 else _decode_frame
    return decode(file_stamp(src), seek, proxy, lens), at + lag


def _decode_frame(stamp: tuple[str, int, int], seek: float, proxy: bool, lens: int) -> np.ndarray:
    src = stamp[0]
    graph = (f"[0:v:0]scale={2 * lens}:{lens}" if proxy else
             f"[0:v:0]scale={lens}:{lens}[a];[0:v:1]scale={lens}:{lens}[b];[a][b]hstack")
    cmd = [FFMPEG, "-v", "error", "-ss", f"{seek:.4f}", "-i", src, "-filter_complex",
           graph + ",format=rgb24", "-frames:v", "1", "-f", "rawvideo", "-"]
    r = run(cmd, 120, binary=True)
    need = 2 * lens * lens * 3
    if r.returncode or len(r.stdout) < need:
        raise RuntimeError(f"ffmpeg frame extraction failed for {src} at {seek:.3f}s: "
                           f"{r.stderr.decode('utf-8', 'replace')[-400:]}")
    return np.frombuffer(r.stdout[:need], np.uint8).reshape(lens, 2 * lens, 3)


_preview_frame = lru_cache(maxsize=16)(_decode_frame)


def dual_fisheye_frames(path: str, start: float, end: float, step: float, lens: int = 960, chunk: float = 4.0,
                        backward: bool = False, lag: float = 0.0):
    """Raw dual-fisheye frames about every `step` seconds from start to end, as (time, frame) with each frame's own
    time; from the end back to the start if `backward`. Decodes a few seconds at a time. `lag` as above."""
    path = norm(path)
    lrf = sidecar(path, ".LRF") if path.lower().endswith(".osv") else None
    lag = lag if lrf else 0.0
    src = lrf or path
    scale = f"scale={2 * lens}:{lens}" if lrf or path.lower().endswith(".lrf") else None
    if end < start or step <= 0 or chunk <= 0:
        raise ValueError("expected start <= end and positive step and chunk")
    rate, count = frame_grid(src)
    fps = float(rate)
    # Both ends can be a tracking mark. Space samples across the entire interval, then
    # use the same on-screen frame rule as frame_at before splitting into batches.
    intervals = max(1, round((end - start) / step))
    times = np.linspace(start, end, intervals + 1)
    indices = np.unique(np.clip(np.floor((times - lag) * fps + 0.02), 0, count - 1).astype(int))
    batch = min(128, int(chunk / step) + 1)  # cap the length of ffmpeg's select expression
    offsets = range(0, len(indices), batch)
    need = 2 * lens * lens * 3
    for offset in (reversed(offsets) if backward else offsets):
        ks = indices[offset:offset + batch]
        seek = max(0.0, (ks[0] - 0.5) / fps)
        duration = (ks[-1] + 1) / fps - seek
        pick = "select='" + "+".join(f"eq(round(t*{rate})\\,{k})" for k in ks) + "'"
        if scale:
            graph = f"[0:v:0]{pick},{scale},format=rgb24"
        else:
            graph = (f"[0:v:0]{pick},scale={lens}:{lens}[a];[0:v:1]{pick},scale={lens}:{lens}[b];"
                     f"[a][b]hstack,format=rgb24")
        cmd = [FFMPEG, "-v", "error", "-copyts", "-ss", f"{seek:.6f}", "-t", f"{duration:.6f}",
               "-i", src, "-filter_complex", graph, "-fps_mode", "passthrough", "-f", "rawvideo", "-"]
        r = run(cmd, 600, binary=True)
        if r.returncode or len(r.stdout) != len(ks) * need:
            raise RuntimeError(f"ffmpeg could not read frames {ks[0] / fps:.1f}-{ks[-1] / fps:.1f}s: "
                               f"{r.stderr.decode('utf-8', 'replace')[-300:]}")
        frames = np.frombuffer(r.stdout, np.uint8).reshape(len(ks), lens, 2 * lens, 3)
        for i in (reversed(range(len(ks))) if backward else range(len(ks))):
            yield float(int(ks[i]) / rate) + lag, frames[i]
