"""OSV / LRF probing and frame extraction with ffmpeg."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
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


def list_osv(folder: str, recursive: bool = False) -> list[OsvInfo]:
    root = Path(folder)
    if not root.is_dir():
        raise NotADirectoryError(folder)
    it = root.rglob("*") if recursive else root.iterdir()
    files = sorted(p for p in it if p.suffix.lower() == ".osv")
    return [probe(str(p)) for p in files]


def log_levels(img: np.ndarray) -> tuple[float, float]:
    """Black and white point of a D-Log M frame (0..255), for log_boost."""
    small = img[::4, ::4]
    return float(np.percentile(small, 1)), float(np.percentile(small, 99.5))


def log_boost(img: np.ndarray, levels: tuple[float, float] | None = None) -> np.ndarray:
    """Rough D-Log M -> display look for previews only (not a colour-accurate LUT).

    Pass fixed `levels` for video: levels taken per frame would flicker.
    """
    lo, hi = levels or log_levels(img)
    x = np.clip((np.arange(256) - lo) / max(1.0, hi - lo), 0, 1) ** 0.8  # stretch, then lift the shadows
    img = cv2.LUT(img, (x * 255 + 0.5).astype(np.uint8))
    saturate = 1.35 * np.eye(3) - 0.35 / 3
    return cv2.transform(img, saturate)


def dual_fisheye_frame(path: str, t: float, prefer_proxy: bool = True, lens: int = 960) -> np.ndarray:
    """Raw side-by-side dual-fisheye frame (H x 2H x 3 RGB) at source time t."""
    path = norm(path)
    lrf = sidecar(path, ".LRF") if path.lower().endswith(".osv") else None
    if (prefer_proxy and lrf) or path.lower().endswith(".lrf"):
        src = lrf if (prefer_proxy and lrf) else path
        graph = f"[0:v:0]scale={2 * lens}:{lens}"
    else:
        src = path
        graph = f"[0:v:0]scale={lens}:{lens}[a];[0:v:1]scale={lens}:{lens}[b];[a][b]hstack"
    cmd = [FFMPEG, "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", src, "-filter_complex",
           graph + ",format=rgb24", "-frames:v", "1", "-f", "rawvideo", "-"]
    r = run(cmd, 120, binary=True)
    need = 2 * lens * lens * 3
    if r.returncode or len(r.stdout) < need:
        raise RuntimeError(f"ffmpeg frame extraction failed at {t}s: {r.stderr.decode('utf-8', 'replace')[-400:]}")
    return np.frombuffer(r.stdout[:need], np.uint8).reshape(lens, 2 * lens, 3)
