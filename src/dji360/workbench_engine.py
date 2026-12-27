"""Local workbench operations. Requests carry registered IDs, never filesystem paths."""
from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import camera, draft, gui, highlights, media, render, shots, verify
from .specs import Clip, sequence

Progress = Callable[[str], None]
_READ_ERRORS = (OSError, ValueError, KeyError, RuntimeError, ArithmeticError, subprocess.SubprocessError)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class _Options(_Strict):
    aspect: Literal["16:9", "9:16", "1:1", "4:3"] = "16:9"


class _Motion(_Strict):
    camera_style: Literal["steady", "fpv", "freestyle"] = "steady"
    intensity: float = Field(0.8, ge=0, le=1)
    auto_roll: bool = True


class _Settings(_Motion):
    target_seconds: float = Field(30, ge=1, le=180)
    shot_seconds: float = Field(5, ge=2, le=20)
    transition: Literal["cut", "whip", "planet", "roll", "auto"] = "cut"


class _Suggest(_Settings, _Options):
    files: list[str] = Field(min_length=1, max_length=32)


class _Cut(_Options):
    clips: list[Clip] = Field(min_length=1, max_length=512)


class _Camera(_Cut, _Motion):
    pass


class _Save(_Cut):
    name: str = Field(min_length=1, max_length=100)
    video: str | None = None
    settings: _Settings | None = None


class _Render(_Cut):
    long_side: Literal[960, 1280, 1920] = 960
    use_proxy: bool = True


class _Studio(_Cut):
    resolution: Literal["720P", "1080P", "2.7K", "4K"] = "4K"
    fps: Literal[24, 25, 30, 48, 50, 60] = 60


def _digest(value) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:32]


def _plain(path: Path) -> os.stat_result:
    """lstat is important here. Resolving even a rejected junction could visit a card."""
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("工作台不能通过链接或目录联接访问文件")
    return info


def _local(path: Path) -> Path:
    """Reject removable-drive and network paths lexically before touching any component."""
    if (not path.is_absolute() or ".." in path.parts or path.drive.upper() in {"E:", "F:"}
            or (os.name == "nt" and (len(path.drive) != 2 or any(":" in s for s in path.parts[1:])))):
        raise ValueError("请使用 E、F 盘以外的本机绝对路径")
    for part in [*reversed(path.parents), path]:
        try:
            _plain(part)
        except FileNotFoundError:
            break
    return path


def _files(folder: Path, suffix: str) -> Iterator[Path]:
    """Do not descend into links, including Windows directory junctions."""
    _local(folder)
    if not folder.is_dir():
        return
    pending = [folder]
    while pending:
        parent = pending.pop()
        for path in parent.iterdir():
            try:
                mode = _plain(path).st_mode
            except (OSError, ValueError):
                continue
            if stat.S_ISDIR(mode):
                pending.append(path)
            elif stat.S_ISREG(mode) and path.suffix.lower() == suffix:
                yield path


def _source(path: Path) -> Path:
    if not _local(path).is_file():
        raise ValueError("素材已移动或删除，请刷新素材库")
    # media and telemetry look for these automatically, including lower-case spellings.
    for ext in {".LRF", ".lrf", ".SRT", ".srt"}:
        try:
            info = _plain(path.with_suffix(ext))
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("素材的代理或字幕文件无效")
    return path


def _describe(item: tuple[str, Path]) -> dict:
    key, path = item
    result = dict(id=key, name=path.name, duration=0.0, fps=0.0, proxy=False, color_mode="",
                  size_mb=0.0, recorded_at=media.recorded_time(str(path)), error=None)
    try:
        _source(path)
        result["size_mb"] = round(path.stat().st_size / 1e6, 1)
        info = media.require_osv(str(path))
        if not math.isfinite(info.duration) or not math.isfinite(info.fps) or info.fps <= 0:
            raise ValueError("无法读取素材的时长或帧率")
        result.update(duration=info.duration, fps=round(info.fps, 3), proxy=bool(info.lrf),
                      recorded_at=info.recorded_at, color_mode=info.color_mode or "", size_mb=info.size_mb)
    except _READ_ERRORS as exc:
        result["error"] = ("录制中断或文件损坏" if "moov atom not found" in str(exc)
                           else f"无法读取全景素材，{str(exc)[:200]}")
    return result


def _public(clips: list[Clip], aspect: str) -> dict:
    return dict(aspect=aspect, duration=round(sum(c.length for c in clips), 6),
                clips=[c.model_dump(by_alias=True) for c in clips])


def _settings(data: dict) -> dict | None:
    if data.get("settings") is not None:
        return _Settings.model_validate(data["settings"]).model_dump(exclude_unset=True)
    # Only restore fields actually recorded by older suggest_edit / auto_camera plans.
    legacy = {k: data[k] for k in _Settings.model_fields if k in data}
    if "style" in data:
        legacy["camera_style"] = data["style"]
    try:
        return _Settings.model_validate(legacy).model_dump(exclude_unset=True) or None
    except ValidationError:
        return None  # Unknown legacy metadata must not hide an otherwise usable timeline.


class Engine:
    def __init__(self, root: Path):
        self.root = _local(Path(root).absolute())
        self.footage = self.root / "footage"
        self.previews = self.footage / "previews"
        self.work = self.root / ".workbench"
        self.saved = self.work / "projects"
        self.renders = self.work / "previews"
        self._assets: dict[str, Path] | None = None
        self._videos: dict[str, tuple[Path, str]] = {}

    def _scan(self) -> dict[str, Path]:
        paths = sorted(_files(self.footage, ".osv"))
        assets = {_digest(p.relative_to(self.footage).as_posix()): p for p in paths}
        self._assets = assets
        return assets

    def library(self) -> list[dict]:
        assets = self._scan()
        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(_describe, assets.items()))

    def path_for(self, id: str) -> Path:
        assets = self._assets if self._assets is not None else self._scan()
        if not isinstance(id, str) or id not in assets:
            raise ValueError("找不到已登记的素材，请先将文件复制到工作区并刷新素材库")
        return _source(assets[id])

    def _materialize(self, cut: _Cut) -> list[Clip]:
        """Only this boundary converts client IDs to paths accepted by the editing core."""
        sources = {}
        clips = []
        for index, clip in enumerate(cut.clips, 1):
            if clip.file not in sources:
                path = self.path_for(clip.file)
                sources[clip.file] = media.require_osv(str(path))
            info = sources[clip.file]
            if clip.in_ >= info.duration or clip.out > info.duration + 0.005:
                raise ValueError(f"第 {index} 段超出素材时长 {info.duration:.3f} 秒")
            if clip.follow and any(s.t > info.duration + 0.05 for s in clip.follow.sightings):
                raise ValueError(f"第 {index} 段的跟踪点超出素材时长")
            clips.append(clip.model_copy(update={"file": info.path, "out": min(clip.out, info.duration)}))
        for index, (left, right) in enumerate(zip(clips, clips[1:]), 1):
            if left.transition != "cut":
                required = 2 * (left.transition_seconds or shots.TRANSITIONS[left.transition])
                if min(left.length, right.length) < required:
                    raise ValueError(f"第 {index} 个转场两侧的片段都需要至少 {required:g} 秒")
        return clips

    def _signature(self, cut: _Cut, *, preview_time: int | None = None) -> str:
        stamps = []
        for source in sorted({c.file for c in cut.clips}):
            path = self.path_for(source)
            for file in (str(path), media.sidecar(str(path), ".LRF"), media.sidecar(str(path), ".SRT")):
                stamps.append(media.file_stamp(file)[1:] if file else None)
        if preview_time is not None and any(s and s[1] > preview_time for s in stamps):
            raise ValueError("素材已更新，原预览已过期")
        # Browser JSON round trips materialize omitted defaults (including int/float zeros).
        clips = [c.model_dump(by_alias=True, exclude_defaults=True) for c in cut.clips]
        return _digest([cut.aspect, clips, stamps])

    @staticmethod
    def _video_key(path: Path, signature: str) -> str:
        if path.suffix.lower() != ".mp4" or not _local(path).is_file() or not path.stat().st_size:
            raise ValueError("预览视频无效或已被移除")
        return _digest([media.file_stamp(str(path)), signature])

    def _register(self, path: Path, signature: str, expected: str | None = None) -> str | None:
        token = self._video_key(path, signature)
        if expected is not None and token != expected:
            return None
        self._videos[token] = (path, signature)
        return token

    def video_path(self, token: str) -> Path:
        if not isinstance(token, str) or token not in self._videos:
            raise ValueError("找不到已登记的预览视频")
        path, signature = self._videos[token]
        if self._video_key(path, signature) != token:
            raise ValueError("视频已变更，请重新载入方案")
        return path

    def _project_files(self) -> dict[str, Path]:
        files = [*_files(self.saved, ".json"), *_files(self.previews, ".json")]
        return {_digest(p.relative_to(self.root).as_posix()): p
                for p in sorted(files, key=lambda p: p.stat().st_mtime_ns, reverse=True)
                if not p.name.lower().endswith(".qc.json")}

    def _preview(self, path: Path, data: dict, cut: _Cut) -> str | None:
        try:
            if path.is_relative_to(self.previews):
                video = path.with_suffix(".mp4")
                modified = _local(video).stat().st_mtime_ns
                if modified >= path.stat().st_mtime_ns:
                    return self._register(video, self._signature(cut, preview_time=modified))
            elif isinstance(data.get("video"), str) and isinstance(data.get("video_file"), str):
                rel = Path(data["video_file"])
                if rel.anchor or ".." in rel.parts:
                    return None
                video = self.root / rel
                if video.is_relative_to(self.renders) or video.is_relative_to(self.previews):
                    return self._register(video, self._signature(cut), data["video"])
        except (OSError, ValueError):
            pass  # A missing or obsolete video does not invalidate an editable timeline.
        return None

    def _read(self, key: str, path: Path) -> dict:
        data = json.loads(_local(path).read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("clips"), list):
            raise ValueError("缺少剪辑片段")
        if path.is_relative_to(self.previews):
            # Never resolve, probe, or even stat a path supplied by a legacy JSON file.
            assets = self._assets if self._assets is not None else self._scan()
            known = {ref: k for k, p in assets.items()
                     for ref in (p, p.relative_to(self.root), p.relative_to(self.footage))}
            for item in data["clips"]:
                if not isinstance(item, dict) or not isinstance(item.get("file"), str):
                    raise ValueError("剪辑片段缺少素材")
                item["file"] = known[Path(item["file"])]
        cut = _Cut.model_validate(dict(aspect=data.get("aspect", "16:9"), clips=data["clips"]), strict=True)
        self._materialize(cut)
        name = data.get("name")
        return dict(id=key, name=name if isinstance(name, str) and name.strip() else path.stem, settings=_settings(data),
                    video=self._preview(path, data, cut), **_public(cut.clips, cut.aspect))

    def projects(self) -> list[dict]:
        results = []
        for key, path in self._project_files().items():
            try:
                item = self._read(key, path)
            except _READ_ERRORS:
                continue
            results.append(dict(id=key, name=item["name"], aspect=item["aspect"], duration=item["duration"],
                                count=len(item["clips"]), preview=bool(item["video"])))
        return results

    def load(self, id: str) -> dict:
        projects = self._project_files()
        if not isinstance(id, str) or id not in projects:
            raise ValueError("找不到该剪辑方案")
        try:
            return self._read(id, projects[id])
        except _READ_ERRORS as exc:
            raise ValueError("方案已损坏或所引用的工作区素材不可用") from exc

    def _save(self, cut: _Save) -> dict:
        if not cut.name.strip():
            raise ValueError("请填写方案名称")
        data = dict(name=cut.name.strip(), **_public(cut.clips, cut.aspect))
        if cut.settings is not None:
            data["settings"] = cut.settings.model_dump(exclude_unset=True)
        if cut.video and cut.video in self._videos:
            video, signature = self._videos[cut.video]
            if (video.is_relative_to(self.renders) or video.is_relative_to(self.previews)) and (
                    signature == self._signature(cut)):
                try:
                    self.video_path(cut.video)
                except (OSError, ValueError):
                    pass
                else:
                    data.update(video=cut.video, video_file=video.relative_to(self.root).as_posix())
        _local(self.saved).mkdir(parents=True, exist_ok=True)
        path = self.saved / f"{uuid.uuid4().hex}.json"
        with path.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False, indent=2)
        return self._read(_digest(path.relative_to(self.root).as_posix()), path)

    def _motion(self, options: _Suggest | _Camera, progress: Progress) -> dict:
        notes, skipped, selections = [], [], None
        roll = options.auto_roll
        if isinstance(options, _Suggest):
            progress(f"正在分析 {len(options.files)} 份素材的飞行轨迹和精彩片段")
            files = [str(self.path_for(key)) for key in options.files]
            auto = options.transition == "auto"
            rough = highlights.suggest(files, options.target_seconds, options.shot_seconds, options.aspect,
                                       "cut" if auto else options.transition)
            notes.extend(rough["notes"])
            skipped = [Path(s["file"]).name for s in rough["skipped"]]
            if not rough["clips"]:
                raise ValueError("没有可用片段，请检查素材的录制时长和飞行数据")
            clips = [Clip.model_validate(c) for c in rough["clips"]]
            selections = rough["selections"]
            roll = auto and roll
        else:
            clips = self._materialize(options)
        progress(f"正在为 {len(clips)} 个片段规划运镜")
        motion = camera.plan(clips, options.aspect, options.camera_style, options.intensity, roll,
                             selections=selections)
        registered = {path: key for key, path in self._assets.items()}
        public = [Clip.model_validate({**c, "file": registered[Path(c["file"])]}) for c in motion["clips"]]
        if skipped:
            notes.append("已跳过重复或无法分析的素材，" + "、".join(skipped))
        return dict(**_public(public, options.aspect), moves=motion["moves"], skipped=skipped,
                    notes=notes + motion["notes"], style=options.camera_style, intensity=options.intensity)

    def _render(self, cut: _Render, clips: list[Clip], progress: Progress) -> dict:
        progress("正在计算运镜、跟踪与转场")
        signature = self._signature(cut)
        plan, notes = sequence(clips, cut.aspect)
        sources = [render.RenderClip(p.clip.file, p.clip.in_, p.clip.out, p.keyframes, p.clip.dlogm_lut)
                   for p in plan]
        if any(not c.stabilize or not c.horizon_correct for c in clips):
            notes.append("草样固定采用陀螺仪校平，关闭防抖或地平线修正的效果请在 DJI Studio 中查看。")
        _local(self.renders).mkdir(parents=True, exist_ok=True)
        output = self.renders / f"{uuid.uuid4().hex}.mp4"
        progress(f"正在渲染 {len(clips)} 段 H.264 草样，长边 {cut.long_side} 像素")
        result = render.render(sources, str(output), cut.aspect, cut.long_side, use_proxy=cut.use_proxy)
        if signature != self._signature(cut):
            raise RuntimeError("渲染期间素材发生变化，请重新渲染")
        progress("正在检查草样时长与画幅")
        report = verify.check(str(output), result["duration"], result["size"])
        if not report["ok"] or report.get("codec") != "h264":
            raise RuntimeError("草样验证失败，" + ("；".join(report["errors"]) or "未检测到 H.264 视频"))
        return dict(video=self._register(output, signature), path=str(output), notes=notes,
                    **{k: result[k] for k in ("duration", "size", "fps", "encoder", "frames", "seconds_taken")})

    @staticmethod
    def _studio_folder() -> Path:
        # The Studio project picker probes projectPath for all visible cards.
        for path in (draft.DJI_ROOT, draft.DATA_DB, draft.PROJECTS, draft.BACKUPS, draft.DJI_ROOT / "setting.ini"):
            _local(path)
        try:
            folder = _local(gui.export_folder())
        except (OSError, ValueError, gui.StudioError) as exc:
            raise ValueError("请先在 DJI Studio 设置有效的本机导出文件夹，避开 E、F 盘及链接目录") from exc
        if not folder.is_dir() or not os.access(folder, os.W_OK):
            raise ValueError("DJI Studio 的导出文件夹不存在或不可写")
        rows = draft._db_rows("select id, projectPath from project_draft_v2 where coalesce(is_deleted,0)=0")
        for pid, parent in rows:
            _local(Path(parent or draft.PROJECTS) / str(pid) / "nova" / "draft.proj")
        return folder

    def _studio(self, cut: _Studio, clips: list[Clip], progress: Progress) -> dict:
        progress("正在预检导出目录、素材、运镜和转场")
        folder = self._studio_folder()
        signature = self._signature(cut)
        plan, notes = sequence(clips, cut.aspect)
        specs = []
        for p in plan:
            c = p.clip
            keys = [dict(t=k.t, ease=k.ease, **k.view.as_dict()) for k in p.keyframes]
            specs.append(draft.ClipSpec(c.file, c.in_, c.out, keys, c.stabilize, c.horizon_correct, c.dlogm_lut))
        name = f"Avata-{time.strftime('%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        progress(f"正在创建独立的 DJI Studio 工程 {name}")
        with gui.studio() as st:
            pid = gui.new_project(st, name, ratio=cut.aspect)
        progress(f"正在对新工程 {pid} 试写并检查时间线")
        snapshot = draft.load_for_write(pid)
        # write_timeline mutates its in-memory snapshot, even in dry-run mode.
        draft.write_timeline(pid, specs, cut.aspect, cut.fps, dry_run=True, snapshot=deepcopy(snapshot))
        result = draft.write_timeline(pid, specs, cut.aspect, cut.fps, snapshot=snapshot)
        duration = result["duration"]
        draft.check_export_cut(pid, duration, len(clips))
        progress(f"工程 {pid} 已写入，正在启动 {cut.resolution} / {cut.fps} fps 导出")
        with gui.studio() as st:
            job = gui.start_export(st, pid, name, False, cut.resolution, cut.fps, None, duration, len(clips),
                                   output_folder=folder)
        deadline = time.monotonic() + 3600
        while job["status"] == "exporting" and time.monotonic() < deadline:
            progress(f"DJI Studio 正在导出工程 {pid}，已写入 {job.get('size_mb', 0)} MB")
            job = gui.wait_export(job["job"], 15, output_folder=folder)
        if job["status"] != "done":
            raise RuntimeError(f"未确认导出完成（{job['status']}），请在 DJI Studio 查看工程 {pid}")
        output = Path(job["output"])
        if output.parent != folder or output.stem != name or output.suffix.lower() != ".mp4":
            raise RuntimeError("导出文件与本次任务不匹配，已停止读取，请在 DJI Studio 检查")
        progress("正在核对成片时长、尺寸和帧率")
        size = None
        if cut.aspect in ("16:9", "9:16") and cut.resolution != "2.7K":
            w, h = {"720P": (1280, 720), "1080P": (1920, 1080), "4K": (3840, 2160)}[cut.resolution]
            size = f"{w}x{h}" if cut.aspect == "16:9" else f"{h}x{w}"
        report = verify.check(str(_local(output)), duration, size, cut.fps)
        if not report["ok"]:
            raise RuntimeError(f"工程 {pid} 导出验证失败，" + "；".join(report["errors"]))
        if size is None:
            w, h = map(int, report["size"].split("x"))
            a, b = draft.parse_ratio(cut.aspect)
            if abs(w - h * a / b) > 3:
                raise RuntimeError(f"工程 {pid} 导出画幅异常，成片尺寸为 {w}×{h}，预期画幅为 {cut.aspect}")
        if signature != self._signature(cut):
            raise RuntimeError(f"导出期间素材发生变化，请检查工程 {pid} 的成片")
        if result.get("warning"):
            notes.append(result["warning"])
        return dict(path=str(output), name=name, project_id=pid, duration=report["duration"], size=report["size"],
                    fps=report["fps"], verification=report, notes=notes,
                    video=self._register(output, signature))

    def run(self, action: str, payload: dict, progress: Progress) -> dict:
        models = {"suggest": _Suggest, "camera": _Camera, "save": _Save, "render": _Render, "studio": _Studio}
        if not isinstance(action, str) or action not in models:
            raise ValueError("未知工作台操作")
        try:
            options = models[action].model_validate(payload, strict=True)
        except ValidationError as exc:
            error = exc.errors(include_input=False)[0]
            field = ".".join(map(str, error["loc"]))
            raise ValueError(f"参数 {field} 无效，{error['msg']}") from exc
        if isinstance(options, _Motion):
            return self._motion(options, progress)
        clips = self._materialize(options)
        if isinstance(options, _Save):
            progress("正在保存新的剪辑方案")
            return self._save(options)
        if isinstance(options, _Render):
            return self._render(options, clips, progress)
        return self._studio(options, clips, progress)
