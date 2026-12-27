"""Tracking samples use one frame grid across decode batches, in either direction."""
import shutil
import subprocess
from fractions import Fraction

import numpy as np
import pytest

from dji360 import media


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg is not installed")
@pytest.mark.parametrize("rate, proxy", [("30000/1001", True), ("60000/1001", False)])
def test_chunk_boundaries_do_not_reset_sampling(tmp_path, rate, proxy):
    # Tiny lossless frames labelled by index, either side-by-side or in two streams.
    path = tmp_path / "flight.OSV"
    src = path.with_suffix(".LRF") if proxy else path
    w = 32 if proxy else 16
    pixels = np.arange(540, dtype=np.uint8)[:, None, None, None]
    subprocess.run([media.FFMPEG, "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x16",
                    "-framerate", rate, "-i", "-", "-map", "0:v", *([] if proxy else ["-map", "0:v"]),
                    "-c:v", "png", "-f", "mov", str(src)],
                   input=np.broadcast_to(pixels, (540, 16, w, 3)).tobytes(), check=True)
    lag = 0.01668 if proxy else 0.0
    args = dict(path=str(path), start=0.123, end=8.236, step=0.25, lens=16, lag=lag)
    forward = list(media.dual_fisheye_frames(**args))
    reverse = list(media.dual_fisheye_frames(**args, chunk=2.7, backward=True))
    assert len(forward) == len(reverse) == 33
    dt = np.diff([t for t, _ in forward])
    assert np.all((dt > 0.2) & (dt < 0.3))
    for (t, img), (rt, rimg) in zip(forward, reversed(reverse)):
        assert t == rt and np.array_equal(img, rimg)
        assert img.shape == (16, 32, 3)
        assert np.all(img == round((t - lag) * float(Fraction(rate))) % 256)
    for (t, _), mark in [(forward[0], args["start"]), (forward[-1], args["end"])]:
        assert t == media.frame_at(str(src), mark - lag)[1] + lag


def test_short_windows_deduplicate_frames_and_share_the_decode_buffer(monkeypatch):
    monkeypatch.setattr(media, "frame_grid", lambda src: (Fraction(30), 30))
    raw = bytes(2 * 4 * 4 * 3)
    monkeypatch.setattr(media, "run", lambda *a, **kw: subprocess.CompletedProcess([], 0, raw, b""))
    for start, end in [(0, 0), (0.001, 0.02), (0.99, 1.0)]:
        (t, img), = media.dual_fisheye_frames("flight.LRF", start, end, 0.25, lens=4)
        assert t == media.frame_at("flight.LRF", start)[1]
        assert np.shares_memory(img, np.frombuffer(raw, np.uint8))


def test_truncated_decode_is_not_assigned_the_wrong_times(monkeypatch):
    monkeypatch.setattr(media, "frame_grid", lambda src: (Fraction(30), 30))
    monkeypatch.setattr(media, "run", lambda *a, **kw: subprocess.CompletedProcess([], 0, bytes(96), b""))
    with pytest.raises(RuntimeError, match="could not read frames"):
        list(media.dual_fisheye_frames("flight.LRF", 0, 0.5, 0.25, lens=4))
