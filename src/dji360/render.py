"""Fallback renderer: keyframed reframe straight from the OSV with ffmpeg + OpenCV.

Uses the same view maths and gyro levelling as the previews, so a path that looks right
here frames the same subject in DJI Studio. DJI Studio's own export stays the reference
render (its stitcher, stabiliser and D-Log M LUT); this is for quick drafts and for when
DJI Studio is not available.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import color, media, projection as P, telemetry
from .previews import aspect_size, world_equirect

DEFAULT_FPS = "30000/1001"


@dataclass
class RenderClip:
    file: str
    source_in: float
    source_out: float
    keyframes: list[P.Keyframe]
    dlogm_lut: bool | None = None
    # A separately rendered preview segment may share the timeline's rough grade.
    boost_levels: tuple[float, float] | None = None


def _encoder(w: int, h: int, fps: str) -> list[str]:
    # Many Windows builds list NVENC even on machines with no NVIDIA GPU or an incompatible driver.
    nvenc = ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "19", "-b:v", "0"]
    try:
        r = media.run([media.FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"color=s={w}x{h}:r={fps}",
                       "-frames:v", "1", *nvenc, "-pix_fmt", "yuv420p", "-f", "null", "-"], 15)
        if not r.returncode:
            return nvenc
    except subprocess.TimeoutExpired:
        pass
    return ["-c:v", "libx264", "-preset", "fast", "-crf", "18"]


@contextmanager
def _pipe(cmd: list[str], source: str | None = None):
    """Stream pixels in one direction. Keep stderr off the pipes so a full error log cannot stall ffmpeg."""
    encode = source is None
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if encode else subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL if encode else subprocess.PIPE,
                                stderr=log, creationflags=media.NO_WINDOW)
        stream = proc.stdin if encode else proc.stdout
        try:
            broken = False
            try:
                yield stream
                stream.close()
            except BrokenPipeError:
                if not encode:  # encoder's write failed while reading this clip
                    raise
                broken = True
            if proc.wait(timeout=600 if encode else 30) == 0 and not broken:
                return
            log.seek(max(0, log.tell() - 800))
            detail = log.read().decode("utf-8", "replace").strip()
            what = "encoder" if encode else f"decoder for {source}"
            raise RuntimeError(f"{what} failed (exit {proc.returncode}): {detail}")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            with suppress(OSError):
                stream.close()


def _safe_output(out: str, clips: list[RenderClip], overwrite: bool) -> Path:
    p = Path(out).resolve()
    if p.suffix.lower() not in (".mp4", ".mov"):
        raise ValueError(f"output must be an .mp4 or .mov file, not {p.name}")
    if any(p == Path(c.file).resolve() for c in clips):
        raise ValueError(f"{p} is one of the source files")
    if p.exists() and not overwrite:
        raise FileExistsError(f"{p} already exists. Choose another name, or pass overwrite=true to replace it")
    return p


@contextmanager
def _output(path: Path, overwrite: bool):
    """Stage on the destination volume, then publish without clobbering a concurrent render."""
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".dji360-") as folder:
        tmp = Path(folder) / ("draft" + path.suffix)
        yield tmp
        if overwrite:
            os.replace(tmp, path)
        elif os.name == "nt":
            os.rename(tmp, path)  # Windows rename fails if the destination already exists
        else:
            os.link(tmp, path)


def frames_shown(begin: float, src_rate: float, out_rate: float, count: int) -> tuple[np.ndarray, str]:
    """Which source frames output frames 0..count-1 show, counted from the one on screen at the start, and the
    ffmpeg select expression that lets exactly those through. `begin` is how far into its first source frame the
    clip starts (0..1). The frame on screen is the last one that has begun."""
    step = src_rate / out_rate
    shown = np.floor(begin + np.arange(count) * step + 1e-6).astype(int)
    return shown, f"lt(ceil((n-{begin:.9f})/{step:.12f}-1e-6)*{step:.12f}+{begin:.9f}+1e-6\\,n+1)"


def _clip_frames(clip: RenderClip, src: str, lag: float, proxy: bool, rate: float, n: int) -> tuple[float, np.ndarray, str]:
    """Seek, original capture time per output frame and matching ffmpeg select expression."""
    first, _, seek = media.frame_at(src, clip.source_in - lag)
    src_fps, count = media.frame_grid(src)
    src_rate = float(src_fps)
    # Some 60 fps recordings have a proxy one frame shorter than the original.
    if clip.source_out > (count + int(proxy)) / src_rate + lag + 1e-5:
        raise ValueError(f"clip ends beyond the available frames in {src}")
    begin = min((clip.source_in - lag) * src_rate - first, 0.999)
    if clip.source_in >= lag:
        begin = max(0.0, begin)
    shown, pick = frames_shown(begin, src_rate, rate, n)
    if shown[0] < 0:  # the proxy starts half a frame late
        shown = np.maximum(shown, 0)
        pick = f"max(eq(n\\,0)\\,{pick})"
    last = count - first - 1
    if shown[-1] > last:
        shown = np.minimum(shown, last)
        pick = f"max(eq(n\\,{last})\\,{pick})"
    return seek, (first + shown) / src_rate + lag, pick


def level_samples(path: str, clips: list[RenderClip]) -> list[float]:
    # Reordering the same five samples does not change the shared grade.
    return sorted([(c.source_in + c.source_out) / 2 for c in clips if media.norm(c.file) == path][:5])


def _boost_levels(path: str, clips: list[RenderClip]) -> tuple[float, float]:
    """One set of levels for every clip cut from a file, so the draft neither flickers nor jumps."""
    mids = level_samples(path, clips)
    ls = [color.log_levels(world_equirect(path, t, 1024, boost=False)) for t in mids]
    return float(np.mean([l[0] for l in ls])), float(np.mean([l[1] for l in ls]))


def render(clips: list[RenderClip], out: str, aspect: str = "16:9", long_side: int = 1920,
           fps: str = DEFAULT_FPS, lens: int | None = None, boost: bool | None = None,
           use_proxy: bool = False, overwrite: bool = False, *, timeline: list[RenderClip] | None = None) -> dict:
    """Encode only clips. A parent timeline supplies shared grading samples and protected source paths."""
    if not clips or any(c.source_in < 0 or c.source_out <= c.source_in for c in clips):
        raise ValueError("give at least one clip, each with 0 <= in < out")
    out_p = _safe_output(out, clips if timeline is None else [*clips, *timeline], overwrite)
    w, h = aspect_size(aspect, long_side)
    if min(w, h) <= 0 or w % 2 or h % 2:
        raise ValueError("draft width and height must be positive even numbers")
    lens = lens or min(3840, max(1440, long_side // 2 * 2))
    if use_proxy:
        lens = 960
    num, den = (int(x) for x in fps.split("/")) if "/" in fps else (int(float(fps) * 1000), 1000)
    rate = num / den
    out_p.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    codec = _encoder(w, h, fps)
    encode = [media.FFMPEG, "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", fps,
              "-i", "-", *codec, "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    frames_total = 0
    levels: dict[str, tuple[float, float]] = {}
    workers = max(2, min(8, (os.cpu_count() or 4) // 2))
    with _output(out_p, overwrite) as tmp, _pipe([*encode, str(tmp)]) as enc, ThreadPoolExecutor(workers) as pool:
        for clip in clips:
            path = media.norm(clip.file)
            att = telemetry.Attitude.of(path)
            log = clip.dlogm_lut if clip.dlogm_lut is not None else boost
            if log is None:
                log = color.is_log(path)
            if log and clip.boost_levels is None and not color.has_lut() and path not in levels:
                levels[path] = _boost_levels(path, timeline or clips)
            lv = clip.boost_levels or levels.get(path)
            dur = clip.source_out - clip.source_in
            n = media.output_frames(clip.source_in, clip.source_out, rate)
            lrf = media.sidecar(path, ".LRF")
            src, lag = (lrf, att.lag) if use_proxy and lrf else (path, 0.0)
            seek, times, pick = _clip_frames(clip, src, lag, src == lrf, rate, n)
            if src == lrf:
                graph = f"[0:v:0]select='{pick}',scale={2 * lens}:{lens},format=rgb24"
            else:
                graph = (f"[0:v:0]select='{pick}',scale={lens}:{lens}[a];[0:v:1]select='{pick}',scale={lens}:{lens}[b];"
                         f"[a][b]hstack,format=rgb24")
            decode = [media.FFMPEG, "-nostdin", "-v", "error", "-xerror", "-ss", f"{seek:.4f}", "-t", f"{dur + 1:.3f}",
                      "-i", src, "-filter_complex", graph, "-fps_mode", "passthrough",
                      "-frames:v", str(len(np.unique(times))), "-f", "rawvideo", "-"]

            def make(buf: bytes, t_rel: float, t_src: float, clip=clip, att=att, log=log, lv=lv) -> bytes:
                raw = np.frombuffer(buf, np.uint8).reshape(lens, 2 * lens, 3)
                maps = P.view_lens_maps(P.view_at(clip.keyframes, t_rel), att.cam_matrix(t_src), att.ref_heading,
                                        w, h, raw.shape[1], raw.shape[0], att.rig, att.body_rate(t_src))
                frame = P.remap_dual(raw, maps)
                return (color.grade(frame, lv) if log else frame).tobytes()

            pending: deque = deque()
            got = 0
            fsize = 2 * lens * lens * 3
            with _pipe(decode, src) as dec:
                for i in range(n):
                    if i == 0 or times[i] != times[i - 1]:
                        buf = dec.read(fsize)
                    if len(buf) < fsize:
                        break
                    got += 1
                    pending.append(pool.submit(make, buf, i / rate, times[i]))
                    if len(pending) >= workers + 2:
                        enc.write(pending.popleft().result())
            if got != n:
                raise RuntimeError(f"incomplete decode from {src} at {clip.source_in}s: got {got}/{n} output frames")
            while pending:
                enc.write(pending.popleft().result())
            frames_total += got
    return {"output": str(out_p), "frames": frames_total, "duration": round(frames_total / rate, 3),
            "size": f"{w}x{h}", "fps": fps, "encoder": codec[1], "seconds_taken": round(time.monotonic() - started, 1),
            "note": "Draft render (gyro-levelled, without DJI's stitcher). Use dji_export for the final."}
