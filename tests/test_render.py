"""Draft export without DJI Studio, a GPU or real footage."""
import io
import subprocess
import sys
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

from dji360 import render


@pytest.mark.parametrize("status, codec", [(0, "h264_nvenc"), (1, "libx264"), (None, "libx264")])
def test_nvenc_must_actually_encode_one_frame(monkeypatch, status, codec):
    def run(cmd, timeout):
        assert "color=s=1080x1920:r=30000/1001" in cmd
        assert "h264_nvenc" in cmd and cmd[cmd.index("-frames:v") + 1] == "1"
        if status is None:
            raise subprocess.TimeoutExpired(cmd, timeout)
        return subprocess.CompletedProcess(cmd, status)

    monkeypatch.setattr(render.media, "run", run)
    assert render._encoder(1080, 1920, "30000/1001")[1] == codec


def test_concurrent_output_is_not_overwritten(tmp_path):
    path = tmp_path / "result.mp4"
    with pytest.raises(FileExistsError):
        with render._output(path, overwrite=False) as first:
            first.write_bytes(b"slow")
            with render._output(path, overwrite=False) as second:
                second.write_bytes(b"fast")
    assert path.read_bytes() == b"fast" and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("source", [None, "clip.osv"])
def test_failed_process_reports_stderr_even_after_passing_pixels(source):
    cmd = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'x'); "
           "sys.stderr.write('!' * 200000 + 'bad frame'); sys.exit(2)"]
    with pytest.raises(RuntimeError, match="(decoder for clip.osv|encoder).*bad frame"):
        with render._pipe(cmd, source) as stream:
            if source:
                assert stream.read() == b"x"


def test_proxy_can_start_late_or_end_one_frame_early(monkeypatch):
    monkeypatch.setattr(render.media, "frame_grid", lambda src: (Fraction(30), 3))
    clip = render.RenderClip("clip.OSV", 0, 4 / 30, [])
    _, times, _ = render._clip_frames(clip, "clip.LRF", 1 / 60, True, 30, 4)
    assert times == pytest.approx([1 / 60, 1 / 60, 3 / 60, 5 / 60])
    _, times, _ = render._clip_frames(clip, "clip.LRF", 0, True, 30, 4)
    assert times == pytest.approx([0, 1 / 30, 2 / 30, 2 / 30])
    with pytest.raises(ValueError, match="beyond"):
        render._clip_frames(clip, "clip.OSV", 0, False, 30, 4)


@pytest.fixture
def fake_render(monkeypatch):
    """Each decoded frame is a pair of 2x2 lenses. The fake LUT doubles pixel values."""
    att = SimpleNamespace(rig=None, cam_matrix=lambda t: None, body_rate=lambda t: None, ref_heading=0)
    monkeypatch.setattr(render.telemetry.Attitude, "of", lambda path: att)
    monkeypatch.setattr(render.media, "frame_grid", lambda src: (Fraction(30), 30))
    monkeypatch.setattr(render.P, "view_lens_maps", lambda *a: None)
    monkeypatch.setattr(render.P, "remap_dual", lambda raw, maps: raw)
    monkeypatch.setattr(render.color, "has_lut", lambda: True)
    monkeypatch.setattr(render.color, "grade", lambda frame, lv: frame * 2)
    monkeypatch.setattr(render, "_encoder", lambda *a: ["-c:v", "libx264"])

    @contextmanager
    def pipe(cmd, source=None):
        if source:
            yield io.BytesIO(bytes([1]) * 24)
        else:
            with Path(cmd[-1]).open("wb") as out:
                yield out

    monkeypatch.setattr(render, "_pipe", pipe)


def test_partial_decode_preserves_existing_files(tmp_path, fake_render):
    out = tmp_path / "test.mp4"
    other = tmp_path / "test.rendering.mp4"
    out.write_bytes(b"previous")
    other.write_bytes(b"unrelated")
    with pytest.raises(RuntimeError, match="got 1/2"):
        render.render([render.RenderClip("clip.OSV", 0, 2 / 30, [])], str(out), lens=2, overwrite=True)
    assert out.read_bytes() == b"previous" and other.read_bytes() == b"unrelated"
    assert set(tmp_path.iterdir()) == {out, other}


def test_per_clip_lut_overrides_automatic_grading(tmp_path, fake_render, monkeypatch):
    monkeypatch.setattr(render.color, "is_log", lambda path: True)
    out = tmp_path / "test.mp4"
    clips = [render.RenderClip("clip.OSV", 0, 1 / 30, [], lut) for lut in (False, True, None)]
    result = render.render(clips, str(out), lens=2)
    assert out.read_bytes() == bytes([1]) * 24 + bytes([2]) * 48
    assert result["frames"] == 3 and result["encoder"] == "libx264"
