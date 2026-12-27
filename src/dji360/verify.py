"""Read-only checks on a finished MP4 or MOV export."""
from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

from . import media

_LOCAL_MOV = ["-protocol_whitelist", "file", "-format_whitelist", "mov"]


def _decode(path: str, index: int) -> int:
    """Count actual frames without duplicating or dropping any to fit a frame rate."""
    cmd = [media.FFMPEG, "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
           *_LOCAL_MOV, "-i", path, "-map", f"0:{index}", "-map", "0:a?", "-fps_mode", "passthrough",
           "-nostats", "-progress", "pipe:1", "-f", "null", "-"]
    # Even a long or damaged export only needs the tail of each log in memory.
    with tempfile.TemporaryFile() as progress, tempfile.TemporaryFile() as log:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=progress, stderr=log,
                                timeout=3600, creationflags=media.NO_WINDOW)
        if result.returncode or log.tell():
            log.seek(max(0, log.tell() - 800))
            detail = log.read().decode("utf-8", "replace").strip()
            raise RuntimeError(f"ffmpeg decode failed (exit {result.returncode}): {detail}")
        progress.seek(max(0, progress.tell() - 4096))
        tail = progress.read().splitlines()
    if not tail or tail[-1] != b"progress=end":
        raise RuntimeError("ffmpeg did not finish decoding")
    for line in reversed(tail):
        if line.startswith(b"frame="):
            return int(line[6:])
    raise RuntimeError("ffmpeg did not report a decoded frame count")


def _rate(video: dict) -> Fraction:
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            rate = Fraction(video.get(key) or 0)
            if rate > 0:
                return rate
        except (ValueError, ZeroDivisionError):
            pass
    raise ValueError("missing or invalid video frame rate")


def _probe(path: str, report: dict) -> int:
    entries = ("stream=index,codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate,duration,nb_frames"
               ":stream_disposition=attached_pic:format=duration")
    result = media.run([media.FFPROBE, "-v", "error", *_LOCAL_MOV, "-show_entries", entries,
                        "-of", "json", "-i", path], 60)
    if result.returncode or result.stderr.strip():
        raise RuntimeError(f"ffprobe failed: {result.stderr.strip()[-500:]}")
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    audio = [s.get("codec_name", "unknown") for s in streams if s.get("codec_type") == "audio"]
    report.update(audio_streams=len(audio), audio_codecs=audio)
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise ValueError("no video stream in this file")
    w, h = video.get("width", 0), video.get("height", 0)
    if min(w, h) <= 0 or video.get("codec_name") in (None, "", "unknown"):
        raise ValueError("missing or invalid video dimensions or codec")
    rate = _rate(video)
    duration = video.get("duration")
    if duration in (None, "N/A"):
        duration = data.get("format", {}).get("duration", 0)
        report["warnings"].append("Video duration unavailable, using container duration.")
    duration = float(duration)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("missing or invalid video duration")
    count = video.get("nb_frames")
    frames = None if count in (None, "N/A") else int(count)
    report.update(size=f"{w}x{h}", duration=duration, fps=float(rate), fps_ratio=f"{rate.numerator}/{rate.denominator}",
                  codec=video["codec_name"], frames=frames)
    return video["index"]


def check(file: str, expected_duration: float | None = None, expected_size: str | None = None,
          expected_fps: float | None = None, full_decode: bool = False) -> dict:
    """Check the first video track. Allow one frame of duration rounding and 0.01 fps.

    The default reads metadata only. Full decode also checks every audio track and
    compares the decoded video count against the count declared by the container.
    """
    path = Path(file).absolute()
    if path.suffix.lower() not in (".mp4", ".mov"):
        raise ValueError("file must be an .mp4 or .mov export")
    for key, value in (("expected_duration", expected_duration), ("expected_fps", expected_fps)):
        if value is not None and (not math.isfinite(value) or value <= 0):
            raise ValueError(f"{key} must be finite and positive")
    if expected_size is not None:
        match = re.fullmatch(r"\s*([1-9]\d*)\s*[xX×]\s*([1-9]\d*)\s*", expected_size)
        if not match:
            raise ValueError("expected_size must be WIDTHxHEIGHT, e.g. 3840x2160")
        expected_size = "x".join(match.groups())

    errors, warnings = [], []
    report = {"file": media.norm(path), "full_decode": full_decode, "decoded_frames": None,
              "errors": errors, "warnings": warnings}
    try:
        if not path.is_file():
            raise FileNotFoundError(f"file not found: {path}")
        stamp = media.file_stamp(str(path))
        report["size_bytes"] = stamp[1]
        if not stamp[1]:
            raise ValueError("empty export file")
        index = _probe(str(path), report)
        size, fps, duration = report["size"], report["fps"], report["duration"]
        if expected_size is not None and size != expected_size:
            errors.append(f"size {size}, expected {expected_size}")
        if expected_fps is not None and abs(fps - expected_fps) > 0.01:
            errors.append(f"fps {fps:g}, expected {expected_fps:g}")
        if expected_duration is not None and abs(duration - expected_duration) > 1 / fps + 1e-6:
            errors.append(f"duration {duration:g}s, expected {expected_duration:g}s")
        frames = report["frames"]
        if frames is None:
            warnings.append("No frame count in metadata." if full_decode else
                            "No frame count in metadata. Use full_decode=True to count frames.")
        elif frames <= 0:
            errors.append("invalid video frame count")
        if full_decode:
            decoded = report["decoded_frames"] = _decode(str(path), index)
            if decoded <= 0:
                errors.append("no video frames decoded")
            elif frames is not None and decoded != frames:
                errors.append(f"decoded {decoded} frames, metadata declares {frames}")
        if media.file_stamp(str(path)) != stamp:
            errors.append("file changed during verification, check again after export finishes")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        errors.append(str(exc))
    report["ok"] = not errors
    return report
