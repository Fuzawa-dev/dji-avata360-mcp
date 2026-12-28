"""Which frame is on screen when, and what happens with files that cannot be read."""
import json
import shutil
import subprocess
from fractions import Fraction

import numpy as np
import pytest

from dji360 import media, render, telemetry


@pytest.mark.parametrize("missing", [True, False])
def test_unusable_proxy_telemetry_falls_back_to_original(monkeypatch, missing):
    monkeypatch.setattr(media, "sidecar", lambda *args: "copy.LRF")
    calls = []

    def read(path, proxy):
        calls.append((path, proxy))
        if proxy and missing:
            raise RuntimeError("no djmd metadata stream")
        return {"cam": [] if proxy else [1], "lag": .02 if proxy else 0}

    monkeypatch.setattr(telemetry, "_read_series", read)
    assert telemetry.attitude_series("copy.OSV") == {"cam": [1], "lag": 0}
    assert calls == [("copy.OSV", "copy.LRF"), ("copy.OSV", None)]


@pytest.mark.parametrize("t, want", [(0, 0), (0.016, 0), (0.0167, 1), (1.0, 59), (1.001, 60), (99, 599)])
def test_the_frame_on_screen_is_the_last_that_has_begun(monkeypatch, t, want):
    monkeypatch.setattr(media, "frame_grid", lambda src: (Fraction(60000, 1001), 600))
    k, at, seek = media.frame_at("x", t)
    assert k == want and at == pytest.approx(want * 1001 / 60000)
    assert seek == pytest.approx(max(0, (want - 0.5) * 1001 / 60000))  # half a frame early: ffmpeg starts with frame k


RATES = [("60000/1001", "30000/1001"), ("30000/1001", "60000/1001"), ("60000/1001", "24"), ("60000/1001", "60")]


@pytest.mark.parametrize("src, out", RATES)
@pytest.mark.parametrize("begin", [0.0, 0.3, 0.97])
def test_frames_shown_are_the_ones_that_have_begun(src, out, begin):
    s, o = float(Fraction(src)), float(Fraction(out))
    shown, _ = render.frames_shown(begin, s, o, 200)
    at = begin + np.arange(200) * s / o  # in source frames
    assert np.all(shown <= at + 1e-6) and np.all(shown > at - 1 - 1e-6)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")
@pytest.mark.parametrize("src, out", RATES)
def test_ffmpeg_lets_exactly_those_frames_through(src, out):
    s, o = float(Fraction(src)), float(Fraction(out))
    n = int(1.5 * o)
    shown, pick = render.frames_shown(0.3, s, o, n)
    want = np.unique(shown)
    r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=s=16x16:r={src}:d=3", "-filter_complex",
                        f"[0:v]geq=lum='mod(N,256)':cb=128:cr=128,select='{pick}',format=gray", "-fps_mode", "passthrough",
                        "-frames:v", str(len(want)), "-f", "rawvideo", "-"], capture_output=True)
    got = np.frombuffer(r.stdout, np.uint8).reshape(-1, 256)[:, 0]
    # grey values may be off by the range conversion, the order and number of frames may not
    level = np.frombuffer(subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=s=16x16:r={src}:d=3", "-vf",
         "geq=lum='mod(N,256)':cb=128:cr=128,format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout,
        np.uint8).reshape(-1, 256)[:, 0]
    assert np.array_equal(got, level[want])


def test_one_broken_file_does_not_hide_the_others(monkeypatch, tmp_path):
    for name in ("a.OSV", "b.osv", "c.OSV", "d.OSV", "note.txt"):
        (tmp_path / name).write_bytes(b"x")

    def probe(path):
        name = path.replace("\\", "/").rsplit("/", 1)[-1]
        if name == "b.osv":
            raise RuntimeError("ffprobe failed: moov atom not found")
        if name == "c.OSV":
            raise RuntimeError("Permission denied")
        info = media.OsvInfo.__new__(media.OsvInfo)
        info.path, info.size_mb, info.duration, info.video_streams = path, 1.0, 5.0, 1 if name == "d.OSV" else 2
        return info

    monkeypatch.setattr(media, "probe", probe)
    good, bad = media.list_osv(str(tmp_path))
    assert [g.path[-5:] for g in good] == ["a.OSV"]
    assert {b["path"][-5:]: b["error"] for b in bad} == {
        "b.osv": "damaged or unfinished recording", "c.OSV": "Permission denied", "d.OSV": "no 360° video in this file"}


def test_cache_tracks_file_replacements_and_sidecars(tmp_path, monkeypatch):
    path = tmp_path / "a.OSV"
    path.write_bytes(b"original")
    calls = []

    def fake_run(cmd, *args, **kwargs):
        calls.append(cmd[0])
        if cmd[0] == media.FFMPEG:
            return subprocess.CompletedProcess(cmd, 0, bytes(96), b"")
        data = {"streams": [{"codec_type": "video", "width": 3840, "height": 3840,
                             "r_frame_rate": "30/1", "nb_frames": "60"}] * 2, "format": {"duration": "2"}}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")

    monkeypatch.setattr(media, "run", fake_run)
    monkeypatch.setattr(telemetry.Attitude, "__init__", lambda self, path: None)
    src = str(path)
    first = telemetry.Attitude.of(src)
    assert media.probe(src).color_mode is None
    path.with_suffix(".SRT").write_text("color_md: dlog_m")
    assert media.require_osv(src).color_mode == "dlog_m"
    frame = media.dual_fisheye_frame(src, 0.01, lens=4)[0]
    assert media.dual_fisheye_frame(src, 0.02, lens=4)[0] is frame
    assert first is telemetry.Attitude.of(src)
    assert calls == [media.FFPROBE, media.FFMPEG]
    path.write_bytes(b"changed recording")
    media.probe(src)
    assert media.dual_fisheye_frame(src, 0.01, lens=4)[0] is not frame
    assert calls.count(media.FFPROBE) == 2 and calls.count(media.FFMPEG) == 2
    second = telemetry.Attitude.of(src)
    assert first is not second
    path.with_suffix(".LRF").write_bytes(b"proxy")
    assert second is not telemetry.Attitude.of(src)
    assert media.probe(src).lrf and calls.count(media.FFPROBE) == 2


def test_last_pair_of_lens_frames_sets_duration(monkeypatch, tmp_path):
    path = tmp_path / "short.OSV"
    path.touch()
    lens = {"codec_type": "video", "width": 3840, "height": 3840, "r_frame_rate": "30000/1001"}
    data = {"streams": [{"codec_type": "audio"}, dict(lens, nb_frames="302"), dict(lens, nb_frames="301")],
            "format": {"duration": "10.078"}}
    monkeypatch.setattr(media, "_probe_video", lambda stamp: data)
    assert media.probe(path).duration == pytest.approx(301 * 1001 / 30000)
    assert media.frame_grid(path) == (Fraction(30000, 1001), 302)


def test_timeout_does_not_hide_good_files(tmp_path, monkeypatch):
    for name in ("a.OSV", "b.OSV"):
        (tmp_path / name).touch()

    def probe(path):
        if path.endswith("a.OSV"):
            raise subprocess.TimeoutExpired("ffprobe", 60)
        return media.OsvInfo(path, 2, 30, 3840, 2, None, None, None, None, 1)

    monkeypatch.setattr(media, "probe", probe)
    good, bad = media.list_osv(str(tmp_path))
    assert len(good) == len(bad) == 1 and "timed out" in bad[0]["error"]
