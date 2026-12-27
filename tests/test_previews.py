import json
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from dji360 import media, previews, projection as P, server, telemetry
from dji360.specs import Clip, View, sequence


@pytest.fixture
def tiles(monkeypatch):
    calls = []

    def tile(path, t, view, aspect, long_side, title=None, *, boost=None):
        calls.append((path, t, view, boost))
        return Image.new("RGB", (64, 36))

    monkeypatch.setattr(previews, "view_tile", tile)
    monkeypatch.setattr(media, "probe", lambda p: SimpleNamespace(duration=10, video_streams=2))
    return calls


def test_timeline_samples_both_sides_of_the_actual_cut(tiles):
    clips = [Clip(file="a.OSV", in_=8, out=15, transition="planet", dlogm_lut=False),
             Clip(file="b.OSV", in_=3, out=7, dlogm_lut=True)]
    text, _ = server.preview_timeline(clips, times=[0, 1.99, 2, 5.9])
    r = json.loads(text)
    assert r["cuts"] == [2] and r["duration"] == 6 and "stops" in r["notes"][0]
    assert [s["clip"] for s in r["samples"]] == [1, 1, 2, 2]
    assert [x[1] for x in tiles] == pytest.approx([8, 9.99, 3, 6.9])
    assert [x[3] for x in tiles] == [False, False, True, True]
    assert tiles[1][2].pitch < -89 and tiles[2][2].pitch == -90
    assert clips[0].out == 15  # planning never rewrites a caller's input


@pytest.mark.parametrize("n", [1, 2, 5, 6, 8, 9, 16, 31])
def test_automatic_sheet_is_bounded_and_spans_the_edit(n):
    times = server._timeline_times(list(range(n + 1)))
    assert 1 <= len(times) <= 16 and times == sorted(set(times))
    assert 0 <= times[0] < 1 and n - 1 <= times[-1] < n
    if n <= 8:
        for cut in range(1, n):
            assert cut in times and cut - 1 / 30 in times


def test_render_uses_trimmed_clips_and_lut(tiles, monkeypatch):
    def render(clips, *args, **kwargs):
        assert clips[0].source_out == 10 and clips[0].dlogm_lut is False
        return {"frames": 60}

    monkeypatch.setattr(server.R, "render", render)
    r = server.render_draft([Clip(file="x.OSV", in_=8, out=1234, dlogm_lut=False)], "draft.mp4")
    assert "stops" in json.loads(r)["notes"][0]


def test_invalid_ranges_rejected_before_decoding(tiles):
    with pytest.raises(ValueError, match="empty"):
        sequence([])
    with pytest.raises(ValueError, match="outside"):
        sequence([Clip(file="x.OSV", in_=10, out=11)])
    for times in ([], [-0.1], [float("nan")], [1], [0] * 17):
        with pytest.raises(server.ToolError, match="timeline times"):
            server.preview_timeline([Clip(file="x.OSV", in_=1, out=2)], times=times)
    with pytest.raises(server.ToolError, match="duration"):
        server.preview_views("x.OSV", [View(t=11)])
    with pytest.raises(server.ToolError, match="12"):
        server.panorama_sheet("x.OSV", times=[1] * 13)
    assert not tiles


@pytest.mark.parametrize("aspect", ["0:9", "16:-1", "1:2:3", "nan:2", "9:inf", "10000:1"])
def test_impossible_preview_dimensions(aspect):
    with pytest.raises(ValueError, match="aspect"):
        previews.aspect_size(aspect, 512)


def test_direct_view_uses_capture_time_and_matches_spherical_view(monkeypatch):
    # A continuous gradient within each lens, including the left/right seam.
    y, x = np.indices((480, 960))
    raw = np.stack([x // 4, y // 2, (x + y) // 6], axis=-1).astype(np.uint8)
    used = []
    att = SimpleNamespace(lag=0.016, ref_heading=30, rig=None, body_rate=lambda t: np.zeros(3),
                          cam_matrix=lambda t: used.append(t) or np.eye(3))
    monkeypatch.setattr(telemetry.Attitude, "of", lambda path: att)
    monkeypatch.setattr(media, "dual_fisheye_frame", lambda *a, **kw: (raw, 1.016))
    view = P.View(30, -10, 5, 74, 0.8)
    direct = previews.reframe("x.OSV", 1.02, view, 320, 180, False)
    assert used == [1.016]
    eq = previews.world_equirect("x.OSV", 1.02, 2048, False)
    reference = P.render_view(eq, view, 320, 180)
    assert np.abs(reference.astype(float) - direct).mean() < 1
