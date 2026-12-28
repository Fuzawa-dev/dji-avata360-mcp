"""Local panorama and click-to-follow, without Studio, FFmpeg or private footage."""
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from threading import Lock
from time import sleep
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from conftest import FakeAttitude, straight_pass
from dji360 import color, media, previews, specs, telemetry, track, workbench_tracking as wt
from dji360.workbench_engine import Engine


@pytest.fixture
def engine(tmp_path, monkeypatch):
    folder = tmp_path / "footage"
    folder.mkdir()
    (folder / "flight.OSV").write_bytes(b"video")
    (folder / "flight.LRF").write_bytes(b"proxy")
    monkeypatch.setattr(media, "require_osv", lambda p: SimpleNamespace(path=p, duration=200))
    monkeypatch.setattr(color, "_table", lambda: pytest.fail("Studio LUT lookup"))
    return Engine(tmp_path)


@pytest.fixture
def frame(engine):
    key, = engine._scan()
    clip = {"file": key, "in": 17, "out": 23, "smooth": True, "horizon_correct": False,
            "transition": "roll", "transition_seconds": 0.7, "stabilize": False, "dlogm_lut": True,
            "keyframes": [{"t": 0, "fov": 70, "roll": 5, "distortion": 0.4, "locked": True},
                          {"t": 6, "fov": 80, "roll": -5, "distortion": 0.6}]}
    return {"clip": clip, "time": 3}


def test_panorama_cache_is_for_one_source_frame_and_tracks_sidecars(engine, frame, monkeypatch):
    source = engine.path_for(frame["clip"]["file"])
    calls = []

    def image(path, t, width, boost, prefer_proxy):
        calls.append((Path(path), t, width, boost, prefer_proxy))
        return np.full((width // 2, width, 3), 128, np.uint8)

    monkeypatch.setattr(previews, "world_equirect", image)
    jpeg = wt.panorama(engine, frame)
    with Image.open(BytesIO(jpeg)) as im:
        assert im.format == "JPEG" and im.size == (2048, 1024)
    frame["clip"]["keyframes"][0]["yaw"] = 68  # pan locally on the same sphere
    assert wt.panorama(engine, frame) == jpeg
    assert calls == [(source, 20, 2048, False, True)]
    source.with_suffix(".SRT").write_text("color_md: dlog_m")
    assert wt.panorama(engine, frame) != jpeg
    source.with_suffix(".LRF").unlink()
    wt.panorama(engine, frame)
    source.write_bytes(b"new original")
    wt.panorama(engine, frame)
    wt.panorama(engine, dict(frame, time=0))
    assert len(calls) == 5 and calls[-1][1] == 17


def test_parallel_seeks_bound_panorama_decodes(engine, frame, monkeypatch):
    lock = Lock()
    active = high = 0

    def image(*args, **kwargs):
        nonlocal active, high
        with lock:
            active += 1
            high = max(high, active)
        sleep(0.01)
        with lock:
            active -= 1
        return np.zeros((16, 32, 3), np.uint8)

    monkeypatch.setattr(previews, "world_equirect", image)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda t: wt.panorama(engine, dict(frame, time=t)), range(6)))
    assert 1 <= high <= 2


@pytest.fixture
def subject(monkeypatch, frame):
    flight = straight_pass()
    fit = track.Fit(0, 0, 0, 0, 0, flight, 0)
    monkeypatch.setattr(telemetry.FlightPath, "of", lambda path: flight)
    monkeypatch.setattr(telemetry.Attitude, "of", lambda path: FakeAttitude())
    times = np.arange(17, 23.01, track.STEP)
    yaw, pitch, _ = fit.at(times)
    result = track.Result(times, {float(t): (y, p, 0.95) for t, y, p in zip(times, yaw, pitch)}, fit)
    point = dict(frame, yaw=float(yaw[12]), pitch=float(pitch[12]), aspect="9:16", style="orbit")

    def textured(path, t, view, w, h, boost):
        assert Path(path).name == "flight.OSV" and not boost
        image = np.zeros((h, w, 3), np.uint8)
        image[:h // 2, :w // 2] = 255
        return image

    def match(path, t0, yaw0, pitch0, start, end):
        assert Path(path).name == "flight.OSV"
        assert (t0, yaw0, pitch0, start, end) == pytest.approx((20, point["yaw"], point["pitch"], 17, 23))
        return result

    monkeypatch.setattr(previews, "reframe", textured)
    monkeypatch.setattr(track, "track", match)
    return point, result


@pytest.mark.parametrize("style", ["center", "flyby", "orbit", "reveal"])
def test_click_computes_follow_and_retarget_preserves_original_keys(engine, subject, style):
    request, _ = subject
    request["style"] = style
    original = deepcopy(request)
    progress = []
    report = wt.track_point(engine, request, progress.append)
    assert request == original and len(progress) >= 2
    assert report["verified"] and report["status"] == "locked" and report["style"] == style
    assert report["found_share"] == 1 and not report["lost"] and report["samples"] == 25
    assert str(engine.root) not in json.dumps(report, allow_nan=False)
    before, after = map(specs.Clip.model_validate, [request["clip"], report["clip"]])
    assert after.tracking_backup == before.keyframes and not after.keyframes
    assert after.tracking_backup[0].locked and after.follow.style == style
    assert (after.follow.fov, after.follow.distortion, after.follow.roll) == pytest.approx((75, 0.5, 0))
    assert any(s.t == 20 and s.yaw == pytest.approx(request["yaw"]) for s in after.follow.sightings)
    assert before == after.model_copy(update={"follow": None, "keyframes": after.tracking_backup,
                                             "tracking_backup": None})
    report["clip"]["follow"]["bank"] = 0.4
    new = wt.track_point(engine, dict(request, clip=report["clip"], style="center"), progress.append)
    assert new["clip"]["tracking_backup"] == report["clip"]["tracking_backup"]
    assert new["clip"]["follow"]["bank"] == 0.4


def test_partial_tracking_reports_relative_gaps_and_no_gps_fallback(engine, subject, monkeypatch):
    request, result = subject
    result.fit = None
    result.seen = {t: p for t, p in result.seen.items() if not 17.5 < t < 19}
    monkeypatch.setattr(telemetry.FlightPath, "of", lambda path: None)
    report = wt.track_point(engine, request, lambda msg: None)
    assert report["status"] == "partial" and not report["verified"]
    assert report["found_share"] == 0.75 and report["lost"] == [[0.5, 2]]
    assert report["style"] == report["clip"]["follow"]["style"] == "center" and report["notes"]


def test_proxy_samples_clamp_to_cut_without_duplicate_or_missing_mark(engine, subject):
    request, result = subject
    result.seen[16.98] = result.seen.pop(17)
    result.seen[19.99] = (0, 0, 1)
    result.seen[23.01] = result.seen.pop(23)
    report = wt.track_point(engine, request, lambda msg: None)
    times = [s["t"] for s in report["clip"]["follow"]["sightings"]]
    assert times[0] == 17 and times[-1] == 23 and 20 in times and 19.99 not in times
    assert np.min(np.diff(times)) >= 0.05


@pytest.mark.parametrize("reason", ["flat", "mark_only", "mark_rejected", "half_lost", "source_replaced"])
def test_unreliable_or_stale_track_cannot_replace_clip(engine, subject, monkeypatch, reason):
    request, result = subject
    before = deepcopy(request)
    if reason == "flat":
        monkeypatch.setattr(previews, "reframe", lambda *a, **kw: np.zeros((256, 256, 3), np.uint8))
        monkeypatch.setattr(track, "track", lambda *a: pytest.fail("flat template"))
    elif reason == "mark_only":
        result.seen = {20.0: result.seen[20]}
    elif reason == "mark_rejected":
        result.seen.pop(20)
    elif reason == "half_lost":
        result.seen = {t: p for t, p in result.seen.items() if abs(t - 20) < 1.5}

    def progress(message):
        if reason == "source_replaced":
            engine.path_for(request["clip"]["file"]).write_bytes(b"changed source")

    with pytest.raises(ValueError, match="细节|锁定|素材"):
        wt.track_point(engine, request, progress)
    assert request == before and not engine.work.exists()


@pytest.mark.parametrize("invalid", [
    {"time": True}, {"time": -0.1}, {"time": 6.5}, {"time": float("nan")}, {"yaw": float("inf")},
    {"pitch": -90.1}, {"style": "unknown"}, {"aspect": "2:1"}, {"path": "unregistered"},
    {"file": "../outside.OSV"}, {"out": 240}, {"out": 139}, {"out": 17.25, "time": 0},
])
def test_validate_before_decode(engine, frame, monkeypatch, invalid):
    monkeypatch.setattr(previews, "reframe", lambda *a, **kw: pytest.fail("invalid tracking request"))
    monkeypatch.setattr(previews, "world_equirect", lambda *a, **kw: pytest.fail("invalid panorama request"))
    frame["clip"]["keyframes"] = []
    for key, value in invalid.items():
        (frame["clip"] if key in ("file", "out") else frame)[key] = value
    with pytest.raises(ValueError):
        wt.track_point(engine, {"yaw": 0, "pitch": 0, **frame}, lambda msg: None)
    if "out" not in invalid or invalid["out"] > 200:
        with pytest.raises(ValueError):
            wt.panorama(engine, frame)
