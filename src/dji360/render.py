"""Fallback renderer: keyframed reframe straight from the OSV with ffmpeg + OpenCV.

Uses the same view maths and gyro levelling as the previews, so a path that looks right
here frames the same subject in DJI Studio. DJI Studio's own export stays the reference
render (its stitcher, stabiliser and D-Log M LUT); this is for quick drafts and for when
DJI Studio is not available.
"""
from __future__ import annotations

import math
import os
import subprocess
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import color, media, projection as P, telemetry
from .previews import aspect_size, world_equirect


@dataclass
class RenderClip:
    file: str
    source_in: float
    source_out: float
    keyframes: list[P.Keyframe]


def _encoder() -> list[str]:
    r = media.run([media.FFMPEG, "-hide_banner", "-encoders"], 30)
    if "h264_nvenc" in r.stdout:
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "19", "-b:v", "0"]
    return ["-c:v", "libx264", "-preset", "fast", "-crf", "18"]


def _safe_output(out: str, clips: list[RenderClip], overwrite: bool) -> Path:
    p = Path(out).resolve()
    if p.suffix.lower() not in (".mp4", ".mov"):
        raise ValueError(f"output must be an .mp4 or .mov file, not {p.name}")
    if any(p == Path(c.file).resolve() for c in clips):
        raise ValueError(f"{p} is one of the source files")
    if p.exists() and not overwrite:
        raise FileExistsError(f"{p} already exists. Choose another name, or pass overwrite=true to replace it")
    return p


def frames_shown(begin: float, src_rate: float, out_rate: float, count: int) -> tuple[np.ndarray, str]:
    """Which source frames output frames 0..count-1 show, counted from the one on screen at the start, and the
    ffmpeg select expression that lets exactly those through. `begin` is how far into its first source frame the
    clip starts (0..1). The frame on screen is the last one that has begun."""
    step = src_rate / out_rate
    shown = np.floor(begin + np.arange(count) * step + 1e-6).astype(int)
    return shown, f"lt(ceil((n-{begin:.9f})/{step:.12f}-1e-6)*{step:.12f}+{begin:.9f}+1e-6\\,n+1)"


def _boost_levels(path: str, clips: list[RenderClip]) -> tuple[float, float]:
    """One set of levels for every clip cut from a file, so the draft neither flickers nor jumps."""
    mids = [(c.source_in + c.source_out) / 2 for c in clips if media.norm(c.file) == path][:5]
    ls = [color.log_levels(world_equirect(path, t, 1024, boost=False)) for t in mids]
    return float(np.mean([l[0] for l in ls])), float(np.mean([l[1] for l in ls]))


def render(clips: list[RenderClip], out: str, aspect: str = "16:9", long_side: int = 1920,
           fps: str = "30000/1001", lens: int | None = None, boost: bool | None = None,
           use_proxy: bool = False, overwrite: bool = False) -> dict:
    out_p = _safe_output(out, clips, overwrite)
    tmp = out_p.with_name(f"{out_p.stem}.rendering{out_p.suffix}")
    w, h = aspect_size(aspect, long_side)
    lens = lens or min(3840, max(1440, long_side // 2 * 2))
    if use_proxy:
        lens = 960
    num, den = (int(x) for x in fps.split("/")) if "/" in fps else (int(float(fps) * 1000), 1000)
    rate = num / den
    out_p.parent.mkdir(parents=True, exist_ok=True)
    enc = subprocess.Popen(
        [media.FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", fps,
         "-i", "-", *_encoder(), "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp)],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=media.NO_WINDOW)
    started = time.time()
    frames_total = 0
    levels: dict[str, tuple[float, float]] = {}
    workers = max(2, min(8, (os.cpu_count() or 4) // 2))
    pool = ThreadPoolExecutor(workers)
    dec = None
    try:
        for clip in clips:
            path = media.norm(clip.file)
            att = telemetry.Attitude.of(path)
            log = color.is_log(path) if boost is None else boost
            if log and not color.has_lut() and path not in levels:
                levels[path] = _boost_levels(path, clips)
            lv = levels.get(path)
            dur = clip.source_out - clip.source_in
            n = max(1, int(round(dur * rate)))
            lrf = media.sidecar(path, ".LRF")
            src, lag = (lrf, att.lag) if use_proxy and lrf else (path, 0.0)
            first, _, seek = media.frame_at(src, clip.source_in - lag)
            src_rate = float(media.frame_grid(src)[0])
            begin = float(np.clip((clip.source_in - lag) * src_rate - first, 0, 0.999))
            shown, pick = frames_shown(begin, src_rate, rate, n)
            if src == lrf:
                graph = f"[0:v:0]select='{pick}',scale={2 * lens}:{lens},format=rgb24"
            else:
                graph = (f"[0:v:0]select='{pick}',scale={lens}:{lens}[a];[0:v:1]select='{pick}',scale={lens}:{lens}[b];"
                         f"[a][b]hstack,format=rgb24")
            dec = subprocess.Popen(
                [media.FFMPEG, "-nostdin", "-v", "error", "-ss", f"{seek:.4f}", "-t", f"{dur + 1:.3f}",
                 "-i", src, "-filter_complex", graph, "-fps_mode", "passthrough",
                 "-frames:v", str(len(np.unique(shown))), "-f", "rawvideo", "-"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=media.NO_WINDOW)

            def make(buf: bytes, t_rel: float, t_src: float, clip=clip, att=att, log=log, lv=lv) -> bytes:
                raw = np.frombuffer(buf, np.uint8).reshape(lens, 2 * lens, 3)
                maps = P.view_lens_maps(P.view_at(clip.keyframes, t_rel), att.cam_matrix(t_src), att.ref_heading,
                                        w, h, raw.shape[1], raw.shape[0], att.rig, att.body_rate(t_src))
                frame = P.remap_dual(raw, maps)
                return (color.grade(frame, lv) if log else frame).tobytes()

            pending: deque = deque()
            got = 0
            fsize = 2 * lens * lens * 3
            for i in range(n):
                if i == 0 or shown[i] != shown[i - 1]:
                    buf = dec.stdout.read(fsize)
                if len(buf) < fsize:
                    break
                got += 1
                pending.append(pool.submit(make, buf, i / rate, (first + shown[i]) / src_rate + lag))
                if len(pending) >= workers + 2:
                    enc.stdin.write(pending.popleft().result())
            while pending:
                enc.stdin.write(pending.popleft().result())
            dec.stdout.close()
            dec.wait(timeout=30)
            if not got:
                raise RuntimeError(f"no frames decoded from {src} at {clip.source_in}s")
            frames_total += got
        enc.stdin.close()
        err = enc.stderr.read().decode("utf-8", "replace")
        if enc.wait(timeout=600):
            raise RuntimeError(f"encoder failed: {err[-500:]}")
        os.replace(tmp, out_p)
    except BaseException:
        for proc in (dec, enc):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait()
        tmp.unlink(missing_ok=True)
        raise
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return {"output": str(out_p), "frames": frames_total, "duration": round(frames_total / rate, 3),
            "size": f"{w}x{h}", "fps": fps, "seconds_taken": round(time.time() - started, 1),
            "note": "Draft render (gyro-levelled, without DJI's stitcher). Use dji_export for the final."}
