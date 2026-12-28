"""Loopback-only workbench. The MCP stdio entry point remains independent."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import threading
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from . import draft, install, media, projection, specs
from .workbench_engine import Engine, _local

WEB = Path(__file__).with_name("web")
ASPECTS = ("16:9", "9:16", "1:1", "4:3")
ACTIONS = {"suggest", "camera", "save", "render", "preview_clip", "track", "studio"}
MAX_BODY = 2 * 1024 * 1024


class Jobs:
    """One writer per process. A reloaded browser can reattach to its current job."""

    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="workbench")
        self.lock = threading.Lock()
        self.tasks: dict[str, dict] = {}

    def get(self, key: str = "") -> dict:
        with self.lock:
            if not key:
                return next(reversed(self.tasks.values()), {}).copy()
            return self.tasks[key].copy()

    def submit(self, execute: Callable, action: str, data: dict) -> str:
        if action not in ACTIONS:
            raise ValueError("不支持的操作")
        key = secrets.token_hex(12)
        with self.lock:
            if any(job["status"] == "running" for job in self.tasks.values()):
                raise ValueError("还有任务正在进行，请稍后再试")
            if len(self.tasks) >= 12:
                self.tasks.pop(next(iter(self.tasks)))
            self.tasks[key] = dict(id=key, action=action, status="running", message="准备中")

        def update(message="", **values):
            with self.lock:
                self.tasks[key].update(message=message, **values)

        def run():
            try:
                result = execute(action, data, update)
                json.dumps(result, allow_nan=False)
                update("已完成", status="done", result=result)
            except Exception as exc:
                update(str(exc)[:1800] or type(exc).__name__, status="error")

        self.pool.submit(run)
        return key


def safe_folder(root: Path, *parts: str) -> Path:
    """Disallow junctions or symlinked destinations even inside the workspace."""
    current = root
    for part in parts:
        current /= part
        _local(current).mkdir(exist_ok=True)
    return current


def import_target(root: Path, filename: str, length: int) -> Path:
    if (not re.fullmatch(r'[^<>:"/\\|?*\x00-\x1f]{1,175}\.(?:osv|lrf|srt)', filename, re.I)
            or filename.startswith((".", " ")) or Path(filename).is_reserved()):
        raise ValueError("请选择文件名有效的 OSV、LRF 或 SRT 文件")
    folder = safe_folder(root, "footage", "imports")
    path = folder / filename
    if _local(path).exists():
        raise ValueError(f"{filename} 已存在，没有覆盖")
    if not 0 < length <= shutil.disk_usage(folder).free - 128 * 1024 * 1024:
        raise ValueError("文件为空或工作盘剩余空间不足")
    return path


async def copy_upload(request: Request, root: Path) -> dict:
    length = int(request.headers.get("content-length", "0"))
    target = import_target(root, request.query_params["name"], length)
    tmp = target.with_name(secrets.token_hex(12) + ".part")
    stream = tmp.open("xb")
    try:
        with stream:
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > length:
                    raise ValueError("文件大小不匹配")
                if chunk:
                    await run_in_threadpool(stream.write, chunk)
        if size != length:
            raise ValueError("文件复制不完整")
        # rename() refuses to replace an existing file on Windows.
        if os.name == "nt":
            tmp.rename(target)
        else:
            os.link(tmp, target)
        return {"name": target.name, "size": size}
    finally:
        tmp.unlink(missing_ok=True)


def planned_frame(engine, frames, payload: dict) -> bytes:
    """Use the same transition, smoothing and camera interpolation as the renderer."""
    shots = payload["clips"]
    aspect = payload["aspect"]
    t = float(payload["time"])
    i = int(payload["index"])
    if (not isinstance(shots, list) or not 1 <= len(shots) <= 3 or not 0 <= i < len(shots)
            or aspect not in ASPECTS or not math.isfinite(t)):
        raise ValueError("预览参数无效")
    clips = [specs.Clip.model_validate({**c, "file": str(engine.path_for(c["file"]))}) for c in shots]
    plan, _ = specs.sequence(clips, aspect)
    current = plan[i]
    t = max(0, min(t, current.clip.length - 0.001))
    view = projection.view_at(current.keyframes, t)
    return frames.frame(Path(current.clip.file), current.clip.in_ + t, aspect, view.as_dict())


def sample_key(engine, payload: dict, *, read_only: bool = False) -> dict:
    """Sample the authored motion, before adding any transition at the cut."""
    raw = payload["clip"]
    clip = specs.Clip.model_validate({**raw, "file": str(engine.path_for(raw["file"]))})
    t = float(payload["time"])
    aspect = payload.get("aspect", "16:9")
    if (clip.follow and not read_only) or not math.isfinite(t) or not 0 <= t <= clip.length + 0.001 or aspect not in ASPECTS:
        raise ValueError("请在没有跟踪目标的片段内添加关键帧")
    keys, _ = clip.path(aspect)
    view = projection.view_at(keys, t)
    result = view.as_dict()
    result["yaw"] = round((view.yaw + 180) % 360 - 180, 3)
    return {"t": round(t, 6), "ease": 3, "locked": not read_only, **result}


def filmstrip(path: Path, cache: Path, duration: float) -> Path:
    """One JPEG strip of 72 evenly spaced frames. Keep the entire video local."""
    if not 0.1 <= duration <= 3600:
        raise ValueError("预览时长无效")
    stamp = f"{path}|{path.stat().st_mtime_ns}|{duration:.3f}"
    out = _local(cache / (hashlib.sha256(stamp.encode()).hexdigest() + ".jpg"))
    if not out.is_file():
        vf = (f"fps=fps=72/{duration:.3f}:round=up,scale=128:72:force_original_aspect_ratio=increase,"
              "crop=128:72,setsar=1,tile=72x1")
        tmp = cache / (secrets.token_hex(12) + ".jpg")
        try:
            subprocess.run([media.FFMPEG, "-v", "error", "-nostdin", "-threads", "3", "-i", str(path),
                            "-vf", vf, "-frames:v", "1", "-q:v", "3", str(tmp)],
                           check=True, capture_output=True, timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            tmp.replace(out)
        finally:
            tmp.unlink(missing_ok=True)
    return out


async def body(request: Request) -> dict:
    if not 0 < int(request.headers.get("content-length", "0")) <= MAX_BODY:
        raise ValueError("请求过大或为空")
    data = await request.json()
    if not isinstance(data, dict):
        raise ValueError("无效的请求")
    return data


def create_app(root: Path, port: int, engine=None, frames=None) -> Starlette:
    root = _local(root.absolute())
    safe_folder(root, "footage")
    cache = safe_folder(root, ".workbench", "strips")
    if engine is None:
        engine = Engine(root)
    if frames is None:
        from .workbench_frames import Frames
        frames = Frames(root)
    jobs = Jobs()
    origin = f"http://127.0.0.1:{port}"
    token = secrets.token_urlsafe(24)
    copy_lock = asyncio.Lock()
    strip_lock = threading.Lock()

    @asynccontextmanager
    async def lifespan(_):
        yield
        jobs.pool.shutdown(wait=True)

    def assets(request):
        filename = request.path_params.get("filename", "index.html")
        if filename not in ("index.html", "app.css", "app.js", "viewer.js", "framing.js", "review.js",
                            "curves.js", "curves.css", "mark.svg"):
            return Response(status_code=404)
        return FileResponse(WEB / filename, headers={"Cache-Control": "no-cache"})

    def ping(request):
        return JSONResponse({"app": "dji360-workbench", "root": str(root), "api": 4})

    def library(request):
        files = engine.library()
        return JSONResponse({"files": files, "projects": engine.projects(), "token": token,
                             "folder": str(root / "footage"), "last": jobs.get()})

    def status(request):
        blocked = None
        try:
            folder = str(Engine._studio_folder())
        except (RuntimeError, OSError, ValueError, sqlite3.Error) as exc:
            folder = None
            blocked = str(exc)
        return JSONResponse({"version": install.version(), "running": draft.studio_running(),
                             "untested": bool(install.version_warning()), "output": folder, "blocked": blocked})

    def project(request):
        return JSONResponse(engine.load(request.path_params["key"]))

    def execute(action, data, progress):
        if action == "track":
            from .workbench_tracking import track_point
            return track_point(engine, data, progress)
        return engine.run(action, data, progress)

    async def post(request):
        action = request.path_params["action"]
        if action == "import":
            async with copy_lock:
                return JSONResponse(await copy_upload(request, root))
        data = await body(request)
        if action == "frame":
            return Response(await run_in_threadpool(planned_frame, engine, frames, data), media_type="image/jpeg")
        if action in {"key", "view"}:
            return JSONResponse(await run_in_threadpool(sample_key, engine, data, read_only=action == "view"))
        if action == "panorama":
            from .workbench_tracking import panorama
            return Response(await run_in_threadpool(panorama, engine, data), media_type="image/jpeg")
        key = jobs.submit(execute, action, data)
        return JSONResponse({"id": key}, status_code=202)

    def job(request):
        return JSONResponse(jobs.get(request.path_params["key"]))

    def thumbnail(request):
        t = request.query_params.get("t")
        data = frames.thumbnail(engine.path_for(request.path_params["key"]), None if t is None else float(t))
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private,max-age=900"})

    def video(request):
        path = engine.video_path(request.path_params["key"])
        return FileResponse(path, media_type="video/mp4", filename=path.name if "download" in request.query_params else None)

    def strip(request):
        path = engine.video_path(request.path_params["key"])
        with strip_lock:
            result = filmstrip(path, cache, round(float(request.query_params["duration"]), 3))
        return FileResponse(result, media_type="image/jpeg", headers={"Cache-Control": "private,max-age=86400"})

    app = Starlette(lifespan=lifespan, routes=[
        Route("/", assets), Route("/web/{filename}", assets), Route("/api/ping", ping),
        Route("/api/library", library), Route("/api/status", status),
        Route("/api/projects/{key}", project), Route("/api/jobs/{key}", job),
        Route("/api/thumb/{key}", thumbnail), Route("/api/strip/{key}", strip),
        Route("/api/video/{key}", video), Route("/api/{action}", post, methods=["POST"]),
    ])

    async def local_only(request, call_next):
        headers = request.headers
        if (headers.get("host") != origin[7:] or headers.get("origin", origin) != origin
                or headers.get("sec-fetch-site", "none") not in {"none", "same-origin"}
                or (request.method != "GET" and request.method != "HEAD" and
                    (headers.get("origin") != origin or headers.get("x-workbench") != token))):
            return JSONResponse({"error": "请从本机工作台页面操作或刷新后重试"}, status_code=403)
        try:
            response = await call_next(request)
        except (KeyError, FileNotFoundError):
            response = JSONResponse({"error": "资源不存在，请刷新素材库"}, status_code=404)
        except Exception as exc:
            response = JSONResponse({"error": str(exc)[:700] or "请求失败"}, status_code=400)
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' blob:; "
                                                      "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; "
                                                      "object-src 'none'; base-uri 'none'; form-action 'self'")
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=local_only)
    return app


def main():
    parser = argparse.ArgumentParser(description="Avata 360 本地剪辑工作台")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    root = _local(Path.cwd())
    install.exclude_drives("E", "F")
    with socket.socket() as sock:
        for port in range(args.port, args.port + 10):
            url = f"http://127.0.0.1:{port}"
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                try:
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    with opener.open(url + "/api/ping", timeout=0.5) as resp:
                        if json.loads(resp.read(2048)) == {"app": "dji360-workbench", "root": str(root), "api": 4}:
                            print(url, flush=True)
                            if not args.no_browser:
                                webbrowser.open(url)
                            return
                except (OSError, ValueError):
                    pass
                continue
            break
        else:
            parser.error("端口已被占用，请指定其他 --port")
        app = create_app(root, port)
        print(f"Avata 360  {url}   Ctrl+C 关闭服务", flush=True)
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", proxy_headers=False)
        if not args.no_browser:
            sock.listen(128)
            threading.Timer(0.5, webbrowser.open, args=(url,)).start()
        uvicorn.Server(config).run(sockets=[sock])


if __name__ == "__main__":
    main()
