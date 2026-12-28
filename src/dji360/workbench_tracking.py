"""Pick a fixed subject in the workbench's heading-locked panorama."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore
from typing import Literal

import cv2
import numpy as np
from pydantic import Field

from . import color, previews, projection as P, track
from .specs import Clip, Follow
from .workbench_engine import Engine, Progress, _Cut, _Options, _Strict, _file_state


class _Frame(_Strict):
    clip: Clip
    time: float = Field(ge=0)  # seconds from the cut, not the start of the OSV

    def source(self, engine: Engine) -> tuple[Clip, float]:
        if self.time > self.clip.length + 0.001:
            raise ValueError("请在当前片段内选取画面")
        clip, = engine._materialize(_Cut(clips=[self.clip]))
        return clip, min(clip.in_ + self.time, clip.out)


class _Point(_Frame, _Options):
    yaw: float = Field(ge=-3600, le=3600)
    pitch: float = Field(ge=-90, le=90)
    style: Literal["center", "flyby", "reveal", "orbit"] = "center"


_panorama_slots = BoundedSemaphore(2)


@lru_cache(maxsize=16)
def _jpeg(state: tuple, t: float) -> bytes:
    # All three stamps are part of the cache key. The SRT determines D-Log M handling.
    path = state[0][0]
    image = previews.world_equirect(path, t, width=2048, boost=False, prefer_proxy=True)
    if color.is_log(path):
        image = color._rough(image)  # no Studio installation or LUT lookup
    return previews.to_jpeg(image, quality=91)


def panorama(engine: Engine, payload: dict) -> bytes:
    """Unlabelled world texture, u = .5 - DJI yaw/360, v = .5 - pitch/180."""
    request = _Frame.model_validate(payload, strict=True)
    # A burst of seeks must not queue unbounded old frames or FFmpeg processes.
    if not _panorama_slots.acquire(timeout=3):
        raise ValueError("正在读取其他全景画面，请稍后重试")
    try:
        clip, t = request.source(engine)
        return _jpeg(_file_state(Path(clip.file)), t)
    finally:
        _panorama_slots.release()


def _check_patch(path: str, t: float, yaw: float, pitch: float) -> None:
    # Normalized template matching can give a perfect score for a constant patch.
    # Inspect the actual angular support of the template before contrast enhancement.
    view = P.View(yaw, pitch, 0, track.FOV, 0)
    rgb = previews.reframe(path, t, view, track.SIZE, track.SIZE, boost=False)
    patch = track._centre(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), track.PATCH)
    corners = cv2.cornerMinEigenVal(cv2.GaussianBlur(patch, (3, 3), 0.8), 3)
    if patch.std() < 6 or corners.max() < 0.001:
        raise ValueError("选中的位置缺少清晰细节，请点选楼房、树木或礁石等固定物体的边角")


def _measure(result: track.Result, clip: Clip, mark: float) -> tuple[float, list[list[float]]]:
    """Report clip-relative gaps. The user mark alone is never evidence of a lock."""
    lost = []
    for a, b in result.lost(clip.in_, clip.out):
        start, end = max(a, clip.in_), min(b, clip.out)
        if end > start:
            lost.append([round(start - clip.in_, 3), round(end - clip.in_, 3)])
    # Decoding starts in both directions from the mark. Include sparse failures
    # shorter than Result.lost's 0.8 s threshold in the sample coverage.
    expected = round((mark - clip.in_) / track.STEP) + round((clip.out - mark) / track.STEP)
    coverage = 1 - sum(b - a for a, b in lost) / clip.length
    share = min(coverage, (len(result.seen) - 1) / max(1, expected))
    if mark not in result.seen or len(result.seen) < 3 or share < 0.5:
        raise ValueError("未能持续锁定固定主体，请缩短片段或在主体清晰可见时重新选点")
    return round(share, 3), lost


def _sightings(result: track.Result, clip: Clip, mark: float) -> list[dict]:
    """Keep the precise click and spread the remaining observations across the cut."""
    # The on-screen proxy frame can begin just before the cut or coincide with
    # the mark. follow.aim requires at least 50 ms between observations.
    seen = {min(clip.out, max(clip.in_, t)): value for t, value in result.seen.items()}
    seen[mark] = result.seen[mark]
    times = np.array(sorted(seen))
    chosen = {mark}
    for t in np.linspace(times[0], times[-1], min(24, len(times))):
        at = float(times[np.abs(times - t).argmin()])
        if all(abs(at - other) >= 0.05 for other in chosen):
            chosen.add(at)
    if len(chosen) < 3:
        raise ValueError("跟踪点不足，请延长片段或重新选点")
    return [dict(t=t, yaw=float((seen[t][0] + 180) % 360 - 180), pitch=float(seen[t][1])) for t in sorted(chosen)]


def track_point(engine: Engine, payload: dict, progress: Progress) -> dict:
    """Return a validated replacement for this one clip. Never write the timeline."""
    request = _Point.model_validate(payload, strict=True)
    clip, mark = request.source(engine)
    if not 0.5 <= clip.length <= 120:
        raise ValueError("请选择 0.5 到 120 秒的片段进行跟踪")
    original = request.clip
    cut = _Cut(clips=[original], aspect=request.aspect)
    state = engine._state(cut)
    yaw = (request.yaw + 180) % 360 - 180
    progress("正在检查所选位置的画面细节")
    _check_patch(clip.file, mark, yaw, request.pitch)
    progress(f"正在从选点向前后跟踪主体，片段长 {clip.length:g} 秒")
    result = track.track(clip.file, mark, yaw, request.pitch, clip.in_, clip.out)
    share, lost = _measure(result, clip, mark)
    progress("正在用飞行轨迹校验固定主体并计算运镜")
    points = _sightings(result, clip, mark)
    if original.follow:
        settings = original.follow.model_dump()
    else:
        view = P.view_at(clip.path(request.aspect)[0], request.time)
        settings = dict(fov=view.fov, distortion=view.distortion, roll=view.roll)
    follow = Follow.model_validate({**settings, "sightings": points, "style": request.style})
    shot = clip.model_copy(update={"keyframes": [], "follow": follow}).shot(request.aspect)
    verified = result.fit is not None and shot.report["method"] == "flight path"
    notes = []
    if not verified:
        notes.append("飞行轨迹不足以确认主体的固定位置，请检查画面中的跟踪点。")
    if shot.report["style"] != request.style:
        follow.style = shot.report["style"]
        notes.append("当前航迹无法支持所选运镜，已改用居中跟随。")
    if lost:
        notes.append("部分时段未匹配到主体，已用飞行轨迹或相邻跟踪点估算位置。")
    if engine._state(cut) != state:
        raise ValueError("跟踪期间素材已变化，请刷新素材库后重新选点")
    backup = original.tracking_backup if original.follow and original.tracking_backup is not None else original.keyframes
    replacement = Clip.model_validate({**original.model_dump(by_alias=True), "keyframes": [],
                                       "tracking_backup": backup, "follow": follow})
    return dict(clip=replacement.model_dump(by_alias=True), found_share=share, lost=lost, notes=notes,
                status="locked" if verified and not lost and share >= 0.8 else "partial", verified=verified,
                samples=len(result.seen), style=shot.report["style"])
