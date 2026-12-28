"""Reusable, independently seekable H.264 segments for the local workbench."""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import color, install, media, render, verify
from .workbench_engine import _digest, _file_state, _local, _source

_RATE = Fraction(render.DEFAULT_FPS)
_VERSION = 1  # Bump when the draft's pixel or encoding pipeline changes.


def _key(clip: render.RenderClip, state: tuple, aspect: str, long_side: int, use_proxy: bool, grade: tuple) -> str:
    # Use unrounded, post-sequence values. A transition can change *both* sides
    # of a cut, while a lock or a reordering of unrelated shots changes neither.
    keys = [(float(k.t), k.ease, float(k.view.yaw), float(k.view.pitch), float(k.view.roll),
             float(k.view.fov), float(k.view.distortion)) for k in clip.keyframes]
    return _digest([_VERSION, render.DEFAULT_FPS, aspect, long_side, use_proxy, state,
                    clip.source_in, clip.source_out, keys, clip.dlogm_lut, grade])


def _lut() -> tuple | None:
    path = install.dlogm_lut()
    if path is None:
        return None
    stamp = media.file_stamp(str(_local(path)))
    return stamp if color.has_lut() else None


def _check(path: Path, frames: int, size: str) -> None:
    duration = float(frames / _RATE)
    report = verify.check(str(_local(path)), duration, size)
    if (not report["ok"] or report.get("codec") != "h264" or report.get("frames", frames) != frames
            or abs(report.get("fps", float(_RATE)) - float(_RATE)) > 0.01
            or abs(report.get("duration", duration) - duration) > 0.5 / float(_RATE)):
        raise RuntimeError("草样验证失败，" + ("；".join(report.get("errors", [])) or "编码、帧数或帧率不符"))


def _cached(path: Path, record: Path) -> str | None:
    """Only use segments with a matching receipt written after verification."""
    if not path.is_file() or not record.is_file() or record.stat().st_size > 1024:
        return None
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
        stamp = media.file_stamp(str(path))[1:]
        if (stamp[0] and isinstance(data, dict) and data.get("key") == path.stem and data.get("stamp") == list(stamp)
                and isinstance(data.get("encoder"), str) and data["encoder"]):
            return data["encoder"]
    except (OSError, ValueError):
        pass
    return None


def _receipt(path: Path, record: Path, encoder: str) -> None:
    temp = NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8")
    tmp = Path(temp.name)
    try:
        with temp:
            json.dump(dict(key=path.stem, stamp=media.file_stamp(str(path))[1:], encoder=encoder), temp)
        tmp.replace(_local(record))
    finally:
        tmp.unlink(missing_ok=True)


def _concat(parts: list[tuple[Path, int]], output: Path) -> None:
    """Keep concat's microsecond rounding error below one tick over the whole timeline."""
    stream = NamedTemporaryFile("w", dir=parts[0][0].parent, suffix=".ffconcat", delete=False,
                                encoding="ascii", newline="\n")
    listing = Path(stream.name)
    try:
        with stream:
            stream.write("ffconcat version 1.0\n")
            total = previous = 0
            for path, count in parts:
                total += count
                end = round(total * 1_000_000 / _RATE)
                # Only hex filenames generated here; no paths from project data.
                stream.write(f"file {_local(path).name}\nduration {end - previous}us\n")
                previous = end
        cmd = [media.FFMPEG, "-nostdin", "-n", "-v", "error", "-xerror", "-protocol_whitelist", "file",
               "-format_whitelist", "concat,mov", "-f", "concat", "-safe", "1", "-i", str(listing),
               "-map", "0:v:0", "-c:v", "copy", "-movflags", "+faststart", str(output)]
        result = media.run(cmd, 600)
        error = (result.stderr or "").strip()
        if result.returncode or error:
            raise RuntimeError(f"FFmpeg 拼接失败，{error[-500:]}")
    finally:
        listing.unlink(missing_ok=True)


def build(clips: list[render.RenderClip], states: list[tuple], folder: Path, output: Path | None, *,
          aspect: str, long_side: int, use_proxy: bool, index: int | None, notes: list[str],
          progress: Callable[[str], None]) -> dict:
    started = time.monotonic()
    if output is not None:
        _local(output).parent.mkdir(parents=True, exist_ok=True)
    _local(folder).mkdir(parents=True, exist_ok=True)
    size = "x".join(map(str, render.aspect_size(aspect, long_side)))
    indices = [index] if index is not None else range(len(clips))
    parts, encoders, levels, samples = [], set(), {}, {}
    # Read each SRT once. A LUT change midway must not mix grades across cuts.
    auto = {f: color.is_log(f) for f in {clips[i].file for i in indices if clips[i].dlogm_lut is None}}
    logs = {i: clips[i].dlogm_lut if clips[i].dlogm_lut is not None else auto[clips[i].file] for i in indices}
    lut = _lut() if any(logs.values()) else None
    hits = 0
    for i in indices:
        clip, state = clips[i], states[i]
        source = media.norm(clip.file)
        count = media.output_frames(clip.source_in, clip.source_out, float(_RATE))
        log = logs[i]
        if log and not lut and source not in samples:
            samples[source] = render.level_samples(source, clips)
        grade = (lut, samples.get(source)) if log else ()
        key = _key(clip, state, aspect, long_side, use_proxy, grade)
        path = _local(folder / f"{key}.mp4")
        record = _local(path.with_suffix(".json"))
        encoder = _cached(path, record)
        if encoder:
            hits += 1
            progress(f"已复用第 {i + 1}/{len(clips)} 段草样，累计命中 {hits} 段")
        else:
            progress(f"正在渲染第 {i + 1}/{len(clips)} 段 H.264 草样，长边 {long_side} 像素")
            if log and not lut:
                if source not in levels:
                    levels[source] = render._boost_levels(source, clips)
                clip = replace(clip, boost_levels=levels[source])
            with render._output(path, overwrite=True) as tmp:
                result = render.render([clip], str(tmp), aspect, long_side, use_proxy=use_proxy)
                encoder = result["encoder"]
                _check(tmp, count, size)
                if _file_state(_source(Path(source))) != state or (log and _lut() != lut):
                    raise RuntimeError("渲染期间素材或调色文件发生变化，请重新渲染")
            _receipt(path, record, encoder)
        encoders.add(encoder)
        parts.append((path, count))

    frames = sum(count for _, count in parts)
    encoder = next(iter(encoders))
    if output is None:
        output = parts[0][0]
    else:
        with render._output(_local(output), overwrite=False) as tmp:
            if len(parts) == 1:
                shutil.copyfile(_local(parts[0][0]), tmp)
            else:
                progress(f"正在无损拼接 {len(parts)} 段草样，复用 {hits} 段")
                try:
                    if len(encoders) > 1:
                        raise RuntimeError("片段编码器不同")
                    _concat(parts, tmp)
                    _check(tmp, frames, size)
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    tmp.unlink(missing_ok=True)
                    notes.append("分段拼接未通过检查，已重新渲染完整草样。")
                    progress("分段拼接未通过检查，正在重新渲染完整草样")
                    result = render.render(clips, str(tmp), aspect, long_side, use_proxy=use_proxy)
                    encoder, hits = result["encoder"], 0
                    _check(tmp, frames, size)

    if any(logs.values()) and _lut() != lut:
        raise RuntimeError("渲染期间调色文件发生变化，请重新渲染")
    return dict(path=str(output), duration=round(float(frames / _RATE), 3), size=size, fps=render.DEFAULT_FPS,
                encoder=encoder, frames=frames, seconds_taken=round(time.monotonic() - started, 2),
                cache_hits=hits, rendered_clips=len(parts) - hits, total_clips=len(parts))
