"""Local, unlabelled stills for the workbench's bin, timeline and monitor."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import BoundedSemaphore, Lock

import cv2
import numpy as np

from . import color, media, previews, projection as P, telemetry
from .specs import View
from .workbench_engine import _local, _source


def _stamp(path: str | None) -> tuple | None:
    if path is None:
        return None
    full, size, modified = media.file_stamp(path)
    return Path(full).name, size, modified


def _poster_time(att: telemetry.Attitude, duration: float) -> float:
    """Choose a mid-flight frame, favouring higher vantage points over takeoff."""
    middle = 0.46 * duration
    if not len(att.gps):
        return middle
    time, altitude = att.gps[:, 0], att.gps[:, 3]
    usable = (time >= 0.2 * duration) & (time <= 0.8 * duration) & np.isfinite(altitude)
    if not usable.any():
        return middle
    time, altitude = time[usable], altitude[usable]
    high = np.percentile(altitude, 85)
    score = np.minimum(altitude, high) - max(10, np.ptp(altitude)) * np.abs(time - middle) / duration
    return float(time[score.argmax()])


def _forward(att: telemetry.Attitude, t: float, portrait: bool) -> P.View:
    yaw = att.ref_heading - att.heading(t) if len(att.aircraft) else 0
    return P.View(yaw=yaw, pitch=-14, fov=74 if portrait else 57, distortion=0.32)


def _detail(rgb: np.ndarray) -> float:
    """Prefer exposed, detailed terrain to empty water, sky and clipped highlights."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    centre = gray[30:150, 40:280]
    detail = cv2.convertScaleAbs(cv2.Laplacian(centre, cv2.CV_16S)).mean()
    clipped = np.mean((centre < 12) | (centre > 245))
    return float(centre.std() + min(detail, 32) - 75 * clipped)


def _render(path: str, t: float | None, size: tuple[int, int], view: P.View | None) -> bytes:
    poster = t is None
    if poster or view is None:
        att = telemetry.Attitude.of(path)
        if t is None:
            t = _poster_time(att, media.require_osv(path).duration)
        if view is None:
            view = _forward(att, t, size[1] > size[0])
    thumb = size == (320, 180)
    w, h = (640, 360) if thumb else size
    log = color.is_log(path)

    def project(camera: P.View) -> np.ndarray:
        # The workbench must run without probing for a Studio installation or LUT.
        rgb = previews.reframe(path, t, camera, w, h, boost=False)
        if thumb:
            rgb = cv2.resize(rgb, size, interpolation=cv2.INTER_AREA)
        return color._rough(rgb) if log else rgb

    best = project(view)
    if poster:
        # All directions reuse the same decoded dual-lens frame in media's LRU.
        score = _detail(best) + 6
        for turn in (-90, 90, 180):
            alternate = project(P.View(view.yaw + turn, -14, 0, view.fov, view.distortion))
            quality = _detail(alternate)
            if quality > score:
                best, score = alternate, quality
    return previews.to_jpeg(best, quality=91)


class Frames:
    """One instance per project. Disk hits never wait for a running FFmpeg process."""

    def __init__(self, root: Path):
        self.footage = _local(root.absolute()) / "footage"
        self.cache = self.footage.parent / ".workbench"
        self._slots = BoundedSemaphore(2)
        # One cold lookup per source at a time, including the initial gyro parse.
        self._locks = [Lock() for _ in range(64)]
        self._trim_lock = Lock()
        self._until_trim = 1

    def _recording(self, path: Path) -> tuple[Path, tuple]:
        if not path.is_absolute():
            if path.anchor:
                raise ValueError("expected a filename or a full path in footage")
            path = (self.footage.parent if path.parts[:1] == ("footage",) else self.footage) / path
        if path.suffix.lower() != ".osv" or not path.is_relative_to(self.footage):
            raise ValueError("expected an OSV in footage")
        src = str(_source(path))
        return path, (_stamp(src), _stamp(media.sidecar(src, ".LRF")), _stamp(media.sidecar(src, ".SRT")))

    def thumbnail(self, path: Path, t: float | None = None) -> bytes:
        """A representative bin poster, or the forward view at a timeline sample."""
        return self._get(Path(path), t, (320, 180), None)

    def frame(self, path: Path, t: float, aspect: str, view: dict | None = None) -> bytes:
        """A monitor JPEG using absolute recording time and the project's view convention."""
        size = previews.aspect_size(aspect, 960)
        camera = None if view is None or view == {} else View.model_validate(view).view()
        return self._get(Path(path), float(t), size, camera)

    @staticmethod
    def _read(file: Path) -> bytes | None:
        try:
            data = file.read_bytes()
        except FileNotFoundError:
            return None
        return data if data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9") else None

    def _get(self, path: Path, t: float | None, size: tuple[int, int], view: P.View | None) -> bytes:
        if t is not None:
            t = float(t)
            if not math.isfinite(t) or t < 0:
                raise ValueError("expected a non-negative, finite source time")
        path, stamps = self._recording(path)
        key = (1, path.relative_to(self.footage).as_posix(), stamps, t, size, view)
        digest = hashlib.sha256(repr(key).encode()).hexdigest()
        directory = self.cache / ("thumbs" if t is None else "frames")
        file = _local(directory / f"{digest}.jpg")
        cached = self._read(file)
        if cached:
            return cached
        with self._locks[hash(path) % len(self._locks)]:
            cached = self._read(file)
            if cached:
                return cached
            with self._slots:
                data = _render(str(path), t, size, view)
            directory.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=directory, delete=False) as temp:
                temp.write(data)
            try:
                Path(temp.name).replace(file)
            finally:
                Path(temp.name).unlink(missing_ok=True)
            if t is not None:
                self._trim(directory)
            return data

    def _trim(self, directory: Path) -> None:
        """Bound scrub history independently of the bin's persistent posters."""
        with self._trim_lock:
            self._until_trim -= 1
            if self._until_trim:
                return
            self._until_trim = 32
            try:
                files = sorted(directory.glob("*.jpg"), key=lambda f: f.stat().st_mtime_ns)
                for old in files[:-384]:
                    old.unlink(missing_ok=True)
            except OSError:
                pass  # a second server or image viewer can hold a cache entry open
