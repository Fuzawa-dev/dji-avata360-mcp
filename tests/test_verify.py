"""Export verification without DJI Studio or camera footage."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from dji360 import verify


@pytest.fixture
def export(tmp_path, monkeypatch):
    path = tmp_path / "Test export.MP4"
    path.write_bytes(b"export")
    video = {"index": 1, "codec_type": "video", "codec_name": "hevc", "width": 3840, "height": 2160,
             "avg_frame_rate": "60/1", "r_frame_rate": "60/1", "duration": "9.000", "nb_frames": "540"}
    streams = [{"index": 0, "codec_type": "video", "disposition": {"attached_pic": 1}}, video,
               {"index": 2, "codec_type": "audio", "codec_name": "aac"}]

    def probe(cmd, timeout):
        assert cmd[0] == verify.media.FFPROBE and cmd[-1] == str(path)
        assert "-count_frames" not in cmd and timeout > 0
        data = {"streams": streams, "format": {"duration": "9.1"}}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")

    monkeypatch.setattr(verify.media, "run", probe)
    return str(path), video


def test_metadata_only_skips_cover_art_and_uses_video_duration(export, monkeypatch):
    monkeypatch.setattr(verify, "_decode", lambda *_: pytest.fail("unexpected decode"))
    result = verify.check(export[0], 9, "3840 × 2160", 60)
    assert result["ok"] and not result["errors"] and not result["warnings"]
    assert result["duration"] == 9 and result["size"] == "3840x2160" and result["fps"] == 60
    assert result["codec"] == "hevc" and result["frames"] == 540 and result["decoded_frames"] is None
    assert result["audio_streams"] == 1 and result["audio_codecs"] == ["aac"]


def test_fractional_rate_and_one_frame_tolerance(export):
    file, video = export
    video.update(avg_frame_rate="30000/1001", duration="9.009", nb_frames="270")
    report = verify.check(file, 9, expected_fps=29.97)
    assert report["ok"] and report["fps_ratio"] == "30000/1001"
    assert report["fps"] == pytest.approx(30000 / 1001)
    wrong = verify.check(file, 8.97, "1280x720", 30)
    assert not wrong["ok"] and len(wrong["errors"]) == 3
    assert all(key in str(wrong["errors"]) for key in ("duration", "size", "fps"))


@pytest.mark.parametrize("args", [{"file": "a.osv"}, {"expected_duration": float("nan")}, {"expected_fps": 0},
                                  {"expected_size": "4K"}, {"expected_size": "0x720"}])
def test_rejects_invalid_request(args):
    with pytest.raises(ValueError):
        verify.check(**{"file": "out.mov", **args})


def test_missing_empty_and_unreadable_exports(tmp_path, monkeypatch):
    path = tmp_path / "bad.mov"
    assert not verify.check(str(path))["ok"]
    path.touch()
    assert "empty" in str(verify.check(str(path))["errors"])
    path.write_bytes(b"unfinished")
    for failed in (subprocess.CompletedProcess([], 1, "", "moov atom not found"),
                   subprocess.CompletedProcess([], 0, '{"streams":[{"codec_type":"audio"}]}', ""),
                   subprocess.CompletedProcess([], 0, "bad json", "")):
        monkeypatch.setattr(verify.media, "run", lambda *_: failed)
        result = verify.check(str(path))
        assert not result["ok"] and result["errors"]


def test_missing_count_is_not_estimated_and_rate_can_fall_back(export, monkeypatch):
    file, video = export
    video.update(avg_frame_rate="0/0", nb_frames="N/A")
    report = verify.check(file)
    assert report["frames"] is None and report["warnings"] and report["fps"] == 60
    monkeypatch.setattr(verify, "_decode", lambda *_: 540)
    report = verify.check(file, full_decode=True)
    assert report["ok"] and report["decoded_frames"] == 540
    video["r_frame_rate"] = "0/0"
    assert not verify.check(file)["ok"]


def test_export_still_being_written_cannot_pass(export, monkeypatch):
    def decode(path, index):
        Path(path).write_bytes(b"export still growing")
        return 540

    monkeypatch.setattr(verify, "_decode", decode)
    report = verify.check(export[0], full_decode=True)
    assert not report["ok"] and "changed" in str(report["errors"])


@pytest.mark.parametrize("progress, error, status, expected", [
    (b"frame=3\nprogress=continue\nframe=540\nprogress=end\n", b"", 0, None),
    (b"frame=539\nprogress=end\n", b"", 0, "decoded 539"),
    (b"frame=540\nprogress=continue\n", b"", 0, "did not finish"),
    (b"progress=end\n", b"", 0, "frame count"),
    (b"", b"bad frame", 1, "bad frame"),
    (b"", b"", None, "timed out"),
])
def test_strict_decode_counts_without_resampling(export, monkeypatch, progress, error, status, expected):
    def run(cmd, *, stdout, stderr, timeout, **kwargs):
        assert cmd[0] == verify.media.FFMPEG and "-xerror" in cmd and "explode" in cmd
        assert "0:1" in cmd and "0:a?" in cmd and "passthrough" in cmd
        assert timeout > 0 and cmd[-2:] == ["null", "-"]
        if status is None:
            raise subprocess.TimeoutExpired(cmd, timeout)
        stdout.write(progress)
        if error:
            stderr.write(b"x" * 10000 + error)
        return subprocess.CompletedProcess(cmd, status)

    monkeypatch.setattr(verify.subprocess, "run", run)
    report = verify.check(export[0], full_decode=True)
    if expected is None:
        assert report["ok"] and report["decoded_frames"] == 540
    else:
        assert not report["ok"] and expected in report["errors"][0] and len(report["errors"][0]) < 1000


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="requires ffmpeg and ffprobe")
def test_real_silent_export_and_truncation(tmp_path):
    path = tmp_path / "tiny.mov"
    proc = verify.media.run([verify.media.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x64:r=25",
                             "-frames:v", "10", "-c:v", "mpeg4", "-movflags", "+faststart", str(path)], 30)
    assert proc.returncode == 0, proc.stderr
    report = verify.check(str(path), 0.4, "64x64", 25, full_decode=True)
    assert report["ok"] and report["frames"] == report["decoded_frames"] == 10
    assert report["audio_streams"] == 0 and report["audio_codecs"] == []
    path.write_bytes(path.read_bytes()[:-100])
    damaged = verify.check(str(path), full_decode=True)
    assert not damaged["ok"] and damaged["errors"]
