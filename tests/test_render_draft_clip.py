"""Single-shot drafts must use the same plan and colour grade as the full MCP render."""
import asyncio
import io
import json
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

from dji360 import render, server
from dji360.specs import Clip


@pytest.mark.parametrize("value", [-1, 0, 2, True, False, 1.0, 1.5, "1"])
def test_clip_number_is_a_strict_one_based_integer(monkeypatch, value):
    monkeypatch.setattr(server, "sequence", lambda *_: pytest.fail("invalid selection reached planning"))
    clip = Clip(file="a.OSV", in_=0, out=2)
    with pytest.raises(server.ToolError, match="clip_number"):
        server.render_draft([clip], "draft.mp4", clip_number=value)
    args = dict(clips=[clip.model_dump(by_alias=True)], output="draft.mp4", clip_number=value)
    with pytest.raises(server.ToolError, match="clip_number"):
        asyncio.run(server.mcp.call_tool("render_draft", args))


def test_mcp_selects_the_planned_clip_with_both_transitions(monkeypatch):
    monkeypatch.setattr(server.media, "require_osv", lambda _: SimpleNamespace(duration=10))
    calls = []

    def encode(clips, output, aspect, long_side, **kwargs):
        calls.append((clips, kwargs))
        assert (aspect, long_side) == ("9:16", 960)
        return {"frames": 90 * len(clips), "output": output}

    monkeypatch.setattr(render, "render", encode)
    clips = [Clip(file="a.OSV", in_=0, out=3, transition="roll", stabilize=False),
             Clip(file="b.OSV", in_=7, out=15, transition="planet"),
             Clip(file="a.OSV", in_=5, out=8)]
    options = dict(aspect="9:16", long_side=960, use_proxy=True, overwrite=True)
    full = json.loads(server.render_draft(clips, "all.mp4", **options))
    assert full["frames"] == 270 and "clip_number" not in full and "total_clips" not in full
    args = dict(clips=[c.model_dump(by_alias=True) for c in clips], clip_number=2, output="one.mp4", **options)
    response = asyncio.run(server.mcp.call_tool("render_draft", args))
    single = json.loads(response.content[0].text)
    assert (single["clip_number"], single["total_clips"], single["frames"]) == (2, 3, 90)
    whole, first_options = calls[0]
    (shot,), selected_options = calls[1]
    assert selected_options == dict(timeline=whole, **first_options)
    assert first_options == {"use_proxy": True, "overwrite": True}
    assert shot == whole[1] and shot.source_out == 10 and clips[1].out == 15
    assert abs(shot.keyframes[0].view.roll) == 180 and shot.keyframes[-1].view.pitch == -90
    assert "gyro" in str(full["notes"]) and "gyro" not in str(single["notes"])


def test_selected_shot_uses_full_timeline_for_rough_levels_only(tmp_path, monkeypatch):
    # Substitute a single pair of 2x2 lenses per shot. Exercise the real grading
    # path through the MCP tool without any OSV files, Studio or ffmpeg processes.
    monkeypatch.setattr(server.media, "require_osv", lambda _: SimpleNamespace(duration=10))
    monkeypatch.setattr(server.media, "frame_grid", lambda _: (Fraction(30), 300))
    monkeypatch.setattr(render, "_encoder", lambda *_: ["-c:v", "libx264"])
    monkeypatch.setattr(render.color, "has_lut", lambda: False)
    monkeypatch.setattr(render.color, "is_log", lambda _: True)
    monkeypatch.setattr(render, "world_equirect", lambda path, t, *a, **kw: t)
    monkeypatch.setattr(render.color, "log_levels", lambda t: (t, 2 * t))
    att = SimpleNamespace(rig=None, cam_matrix=lambda t: None, body_rate=lambda t: None, ref_heading=0)
    monkeypatch.setattr(render.telemetry.Attitude, "of", lambda _: att)
    monkeypatch.setattr(render.P, "view_lens_maps", lambda *_: None)
    monkeypatch.setattr(render.P, "remap_dual", lambda raw, maps: raw)
    original = render.render
    monkeypatch.setattr(render, "render", lambda *args, **kw: original(*args, lens=2, **kw))
    decoded, grades = [], []
    monkeypatch.setattr(render.color, "grade", lambda raw, lv: grades.append(lv) or raw)

    @contextmanager
    def pipe(cmd, source=None):
        if source:
            decoded.append(source)
            yield io.BytesIO(bytes(24))
        else:
            with Path(cmd[-1]).open("wb") as stream:
                yield stream

    monkeypatch.setattr(render, "_pipe", pipe)
    clips = [Clip(file=f"{name}.OSV", in_=t, out=t + 1 / 30) for name, t in (("a", 0), ("b", 2), ("a", 5))]
    server.render_draft(clips, str(tmp_path / "all.mp4"))
    assert decoded == ["a.OSV", "b.OSV", "a.OSV"]
    whole = grades[-1]
    assert whole == pytest.approx((2.5 + 1 / 60, 5 + 1 / 30))
    decoded.clear()
    grades.clear()
    server.render_draft(clips, str(tmp_path / "one.mp4"), clip_number=3)
    assert decoded == ["a.OSV"] and grades == [whole]


def test_selected_shot_still_protects_other_source_files(tmp_path, monkeypatch):
    monkeypatch.setattr(server.media, "require_osv", lambda _: SimpleNamespace(duration=10))
    other = tmp_path / "other.mp4"
    other.write_bytes(b"source")
    clips = [Clip(file="a.OSV", in_=0, out=2), Clip(file=str(other), in_=0, out=2)]
    with pytest.raises(server.ToolError, match="source files"):
        server.render_draft(clips, str(other), clip_number=1, overwrite=True)
    assert other.read_bytes() == b"source"
