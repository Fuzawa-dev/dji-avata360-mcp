"""Conservative rejection and sparse decoding, independent of Studio and camera files."""
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from dji360 import quality as q


SHAPE = (q._SIDE, q._SIDE * 2)


@pytest.fixture
def file(tmp_path, monkeypatch):
    path = tmp_path / "flight.OSV"
    path.write_bytes(b"recording")
    monkeypatch.setattr(q.telemetry.FlightPath, "of", lambda _: None)
    return str(path)


def _decode(monkeypatch, frames):
    calls = []

    def run(cmd, timeout, binary):
        assert binary and timeout <= 15
        assert cmd[cmd.index("-skip_frame") + 1] == "nokey"
        assert cmd[cmd.index("-fps_mode") + 1] == "passthrough"
        assert cmd[cmd.index("-protocol_whitelist") + 1] == "file"
        path = Path(cmd[cmd.index("-i") + 1])
        begin = int(cmd[cmd.index("-ss") + 1])
        calls.append(path)
        photos = frames(path) if callable(frames) else frames
        times = "".join(f"[showinfo] n:{i} pts_time:{t-begin}\n" for i, (t, _) in enumerate(photos))
        return subprocess.CompletedProcess(cmd, 0, b"".join(im.tobytes() for _, im in photos), times.encode())

    monkeypatch.setattr(q.media, "run", run)
    return calls


def _solid(value):
    frame = np.full(SHAPE, value, np.uint8)
    frame[~q._INSIDE] = 0
    return frame


@pytest.mark.parametrize("value, reason", [(0, "black"), (255, "overexposed")])
def test_bad_exposure_is_sustained_and_ignores_the_fisheye_corners(file, monkeypatch, value, reason):
    frame = _solid(value)
    _decode(monkeypatch, [(t, frame) for t in range(5)])
    report = q.assess(file, 0, 5)
    assert report == dict(status="reject", reasons=[reason], score=0, samples=5, source="osv")


def test_balanced_tolerates_a_brief_problem_and_strict_rejects_more(file, monkeypatch):
    calls = _decode(monkeypatch, [(t, _solid(0 if t < 3 else 128)) for t in range(5)])
    assert q.assess(file, 0, 5)["status"] == "pass"
    assert q.assess(file, 0, 5, mode="strict")["reasons"] == ["black"]
    assert len(calls) == 1  # Switching thresholds never re-decodes.


@pytest.mark.parametrize("kind", ["night", "sky", "horizon", "one_lens", "shutter"])
def test_dark_scenes_sky_and_directional_motion_survive(file, monkeypatch, kind):
    y, x = np.indices(SHAPE)
    if kind == "night":
        image = np.where((x % 12 == 1) & (y % 9 == 1), 180, 3)
    elif kind == "sky":
        image = 100 + y // 2
    elif kind == "horizon":
        image = np.where(y < 100, 203, 49)
    elif kind == "one_lens":
        image = np.where(x < q._SIDE, 255, 90)
    else:
        image = 128 + np.sin(y / 6) * 62
    frame = image.astype(np.uint8)
    _decode(monkeypatch, [(t, frame) for t in range(5)])
    assert q.assess(file, 0, 5, mode="strict")["status"] == "pass"


def test_sharpness_distinguishes_texture_from_severe_defocus(file, monkeypatch):
    rng = np.random.default_rng(79)
    texture = rng.integers(0, 256, (24, 48), dtype=np.uint8)
    scene = cv2.resize(texture, SHAPE[::-1])
    blurred = cv2.GaussianBlur(scene, (0, 0), 6)
    frames = [(t, np.roll(scene if t < 5 else blurred, t, axis=1)) for t in range(10)]
    _decode(monkeypatch, frames)
    assert q.assess(file, 0, 5)["status"] == "pass"
    assert q.assess(file, 5, 10)["reasons"] == ["severe_blur"]


@pytest.mark.parametrize("metres_per_second, reject", [(None, True), (0.05, False), (4, True)])
def test_frozen_subject_with_and_without_flight_data(file, monkeypatch, rng, metres_per_second, reject):
    sharp = rng.integers(0, 256, SHAPE, dtype=np.uint8)
    _decode(monkeypatch, [(t, sharp) for t in range(5)])
    if metres_per_second is not None:
        track = SimpleNamespace(t=np.array([0, 10]), at=lambda ts: np.array(ts)[:, None] * metres_per_second)
        monkeypatch.setattr(q.telemetry.FlightPath, "of", lambda _: track)
    result = q.assess(file, 0, 5)
    assert result["reasons"] == (["frozen"] if reject else [])
    assert result["status"] == ("reject" if reject else "pass")


def test_near_stationary_pixels_alone_do_not_prove_freeze(file, monkeypatch, rng):
    sharp = rng.integers(0, 256, SHAPE, dtype=np.uint8)
    frames = []
    for t in range(5):
        image = sharp.copy()
        image[90, 90] = t
        frames.append((t, image))
    _decode(monkeypatch, frames)
    assert q.assess(file, 0, 5, mode="strict")["status"] == "pass"


def test_recut_uses_timestamped_proxy_cache_and_invalidates_on_replacement(file, monkeypatch):
    proxy = Path(file).with_suffix(".LRF")
    proxy.write_bytes(b"proxy")
    calls = _decode(monkeypatch, [(t, _solid(0 if t < 4 else 128)) for t in range(11)])
    assert q.assess(file, 0, 4)["status"] == "reject"
    second = q.assess(file, 4, 8)
    assert second["source"] == "lrf" and second["status"] == "pass" and second["samples"] == 4
    assert calls == [proxy]
    proxy.write_bytes(b"new proxy")
    q.assess(file, 4, 8)
    Path(file).write_bytes(b"new source")
    q.assess(file, 4, 8)
    assert calls == [proxy] * 3


@pytest.mark.parametrize("times", [[0, 1], [0, 1, 4]])
def test_truncated_proxy_cannot_condemn_a_good_source(file, monkeypatch, times):
    proxy = Path(file).with_suffix(".LRF")
    proxy.write_bytes(b"partial")
    calls = _decode(monkeypatch, lambda path: [(t, _solid(0)) for t in times] if path == proxy else
                    [(t, _solid(110)) for t in range(5)])
    result = q.assess(file, 0, 5)
    assert result["status"] == "pass" and result["source"] == "osv"
    assert calls == [proxy, Path(file)]


def test_source_replaced_during_sampling_does_not_return_a_verdict(file, monkeypatch):
    def replace(path):
        path.write_bytes(b"new recording")
        return [(t, _solid(0)) for t in range(5)]

    _decode(monkeypatch, replace)
    assert q.assess(file, 0, 5)["status"] == "unknown"


@pytest.mark.parametrize("failure", ["timeout", "short", "empty", "unreadable"])
def test_missing_or_insufficient_evidence_is_unknown(file, monkeypatch, failure):
    if failure == "timeout":
        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired("ffmpeg", 12)
        monkeypatch.setattr(q.media, "run", timeout)
    elif failure == "unreadable":
        Path(file).unlink()
    else:
        _decode(monkeypatch, [] if failure == "empty" else [(0, _solid(0))])
    result = q.assess(file, 0, 3)
    assert result["status"] == "unknown" and result["score"] is None
    assert result["reasons"] == ["insufficient_samples" if failure == "short" else "sample_unavailable"]


@pytest.mark.parametrize("start, end, mode", [(0, 1, "off"), (-1, 2, "balanced"), (0, 0, "strict"),
                                               (0, float("inf"), "strict"), (float("nan"), 1, "balanced")])
def test_invalid_intervals_fail_before_any_sampling(file, monkeypatch, start, end, mode):
    monkeypatch.setattr(q, "_window", lambda *_: pytest.fail("decoded invalid input"))
    with pytest.raises(ValueError):
        q.assess(file, start, end, mode=mode)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires ffmpeg")
def test_real_keyframe_only_proxy_decode(file):
    proxy = Path(file).with_suffix(".LRF")
    proc = q.media.run([q.media.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:s=384x192:r=10:d=5",
                        "-threads", "1", "-c:v", "mpeg4", "-g", "10", "-f", "mp4", str(proxy)], 15)
    assert proc.returncode == 0, proc.stderr
    report = q.assess(file, 1, 4)
    assert report["source"] == "lrf" and report["samples"] == 3
    assert report["reasons"] == ["overexposed"]
