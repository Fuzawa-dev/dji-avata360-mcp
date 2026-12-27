"""Local workbench previews, without FFmpeg, Studio or private recordings."""
import stat
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Lock
from time import sleep
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from dji360 import color, media, previews, projection as P, telemetry, workbench_frames as wf


@pytest.fixture
def source(tmp_path):
    folder = tmp_path / "footage"
    folder.mkdir()
    path = folder / "flight.OSV"
    path.write_bytes(b"original")
    return path


@pytest.fixture
def camera(monkeypatch):
    calls = []
    att = SimpleNamespace(gps=np.array([[0, 1, 1, 2], [4, 1, 1, 20], [9, 1, 1, 3]]),
                          ref_heading=33, aircraft=[1], heading=lambda t: 20)
    monkeypatch.setattr(telemetry.Attitude, "of", lambda path: att)
    monkeypatch.setattr(media, "require_osv", lambda path: SimpleNamespace(duration=10))
    monkeypatch.setattr(color, "_table", lambda: pytest.fail("must not search for Studio"))

    def reframe(path, t, view, w, h, boost):
        calls.append((path, t, view, w, h, boost))
        # A mostly empty view except for an island off the right side.
        image = np.full((h, w, 3), 150, np.uint8)
        if view.yaw == -77:
            image[h // 2:] = (30, 80, 45)
        return image

    monkeypatch.setattr(previews, "reframe", reframe)
    return calls


def test_bin_chooses_a_detailed_view_and_timeline_honours_zero(tmp_path, source, camera):
    frames = wf.Frames(tmp_path)
    poster = frames.thumbnail(source)
    with Image.open(BytesIO(poster)) as im:
        assert im.format == "JPEG" and im.size == (320, 180)
        assert im.getpixel((160, 120))[0] < 40
    assert {c[1] for c in camera} == {4}
    camera.clear()
    timeline = frames.thumbnail(source, 0)
    assert timeline != poster and Image.open(BytesIO(timeline)).size == (320, 180)
    assert camera == [(str(source), 0, P.View(13, -14, 0, 57, 0.32), 640, 360, False)]


@pytest.mark.parametrize("aspect, size", [("16:9", (960, 540)), ("9:16", (540, 960)),
                                          ("4:3", (960, 720)), ("1:1", (960, 960))])
def test_monitor_honours_view_and_aspect(tmp_path, source, camera, aspect, size):
    source.with_suffix(".SRT").write_text("color_md: dlog_m")
    view = P.View(-15, -22, 29, 81, 0.67)
    frames = wf.Frames(tmp_path)
    data = frames.frame(source, 1.5, aspect, view.as_dict())
    assert Image.open(BytesIO(data)).size == size
    assert camera == [(str(source), 1.5, view, *size, False)]
    frames.frame(source, 1.5, aspect, dict(view.as_dict(), roll=0))
    assert len(camera) == 2


def test_cache_survives_restart_and_tracks_proxy_original_and_srt(tmp_path, source, camera):
    data = wf.Frames(tmp_path).thumbnail(source)
    camera.clear()
    new = wf.Frames(tmp_path)
    assert new.thumbnail(Path("footage") / source.name) == new.thumbnail(Path(source.name)) == data
    assert not camera
    for ext in (".LRF", ".OSV", ".SRT"):
        source.with_suffix(ext).write_bytes(b"replacement")
        new.thumbnail(source)
        assert camera
        camera.clear()
    source.with_suffix(".LRF").unlink()
    new.thumbnail(source)
    assert camera


def test_cache_miss_is_coalesced_and_decodes_are_bounded(tmp_path, source, monkeypatch):
    frames = wf.Frames(tmp_path)
    guard = Lock()
    active = high = 0
    calls = []
    payload = previews.to_jpeg(Image.new("RGB", (320, 180)))

    def render(path, *args):
        nonlocal active, high
        with guard:
            calls.append(path)
            active += 1
            high = max(high, active)
        sleep(0.015)
        with guard:
            active -= 1
        return payload

    monkeypatch.setattr(wf, "_render", render)
    paths = [source.with_name(f"{i}.OSV") for i in range(8)]
    for path in paths:
        path.touch()
    with ThreadPoolExecutor(12) as pool:
        assert list(pool.map(frames.thumbnail, paths * 3)) == [payload] * 24
    assert len(calls) == len(paths) and high <= 2


def test_path_and_parameter_checks_precede_decode(tmp_path, source, camera):
    frames = wf.Frames(tmp_path)
    for bad in (tmp_path / "outside.OSV", Path("../outside.OSV"), source.with_suffix(".SRT")):
        with pytest.raises(ValueError):
            frames.thumbnail(bad)
    for t in (-0.1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            frames.thumbnail(source, t)
    for view in ({"pitch": -100}, {"fov": 0}, {"yaw": float("inf")}, {"distortion": 2}):
        with pytest.raises(ValueError):
            frames.frame(source, 0, "16:9", view)
    with pytest.raises(ValueError):
        frames.frame(source, 1, "0:1")
    assert not camera


@pytest.mark.parametrize("entry", ["footage", "flight.OSV", "flight.LRF", "flight.SRT", "thumbs"])
def test_rejects_linked_media_including_sidecars(tmp_path, source, camera, monkeypatch, entry):
    # Creating Windows junctions or symlinks can require elevated privileges.
    lstat = Path.lstat

    def linked(path):
        if path.name == entry:
            return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return lstat(path)

    (tmp_path / ".workbench").mkdir()
    monkeypatch.setattr(Path, "lstat", linked)
    with pytest.raises(ValueError):
        wf.Frames(tmp_path).thumbnail(source)
    assert not camera
