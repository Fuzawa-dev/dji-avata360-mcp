"""Incremental workbench drafts, including invalidation and stream-copy boundaries."""
import json
import shutil
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from dji360 import preview_cache as cache, workbench_engine as wb


@pytest.fixture
def bench(tmp_path, monkeypatch):
    engine = wb.Engine(tmp_path)
    engine.footage.mkdir()
    for name in ("a.OSV", "b.OSV"):
        (engine.footage / name).write_bytes(b"source")
    monkeypatch.setattr(wb.media, "require_osv", lambda path: SimpleNamespace(path=path, duration=30))
    monkeypatch.setattr(cache.install, "dlogm_lut", lambda: None)
    files = list(engine._scan())
    calls = []
    clips = [{"file": files[i % 2], "in": 3 * i, "out": 3 * i + 2,
              "keyframes": [{"t": 0, "yaw": 2}, {"t": 2, "yaw": 32}]} for i in range(3)]

    def render(sources, output, aspect, long_side, use_proxy):
        calls.append(sources)
        count = sum(wb.media.output_frames(c.source_in, c.source_out, float(cache._RATE)) for c in sources)
        Path(output).write_text(str(count))
        return {"encoder": "libx264", "frames": count}

    def check(path, duration, size):
        return dict(ok=True, codec="h264", frames=int(Path(path).read_text()), duration=duration, size=size)

    def concat(cmd, timeout):
        assert cmd[cmd.index("-c:v") + 1] == "copy" and "+faststart" in cmd
        assert cmd[cmd.index("-safe") + 1] == "1" and cmd[cmd.index("-protocol_whitelist") + 1] == "file"
        listing = Path(cmd[cmd.index("-i") + 1])
        lines = listing.read_text().splitlines()
        count = sum(int((listing.parent / x[5:]).read_text()) for x in lines if x.startswith("file "))
        durations = [int(x[9:-2]) for x in lines if x.startswith("duration ")]
        assert sum(durations) == round(count * 1_000_000 / cache._RATE)
        Path(cmd[-1]).write_text(str(count))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(wb.render, "render", render)
    monkeypatch.setattr(wb.verify, "check", check)
    monkeypatch.setattr(wb.media, "run", concat)
    return engine, clips, calls


def test_only_current_clip_is_rendered_and_whole_preview_can_reuse_it(bench):
    engine, clips, calls = bench
    clips[0]["transition"] = "roll"
    clips[1]["transition"] = "planet"
    current = engine.run("preview_clip", dict(clips=clips, index=1), print)
    assert (current["index"], current["total_clips"], current["rendered_clips"]) == (1, 1, 1)
    assert engine.video_path(current["video"]).parent == engine.work / "segments"
    assert len(calls) == len(calls[0]) == 1
    segment = calls[0][0]
    assert segment.source_in == 3 and abs(segment.keyframes[0].view.roll) == 180
    assert segment.keyframes[-1].view.pitch == -90
    assert not engine.run("save", dict(clips=clips, name="local", video=current["video"]), print)["video"]

    # Cache is reusable even after restarting the server.
    engine = wb.Engine(engine.root)
    full = engine.run("render", dict(clips=clips), print)
    assert (full["cache_hits"], full["rendered_clips"], full["total_clips"]) == (1, 2, 3)
    assert full["frames"] == 180 and full["duration"] == 6.006
    assert engine.video_path(full["video"]).parent == engine.renders
    clips[1]["keyframes"][0]["locked"] = True
    saved = engine.run("save", dict(clips=clips, name="full", video=full["video"]), print)
    assert saved["video"] == full["video"] and saved["clips"][1]["keyframes"][0]["locked"]
    assert engine.run("render", dict(clips=clips), print)["cache_hits"] == 3
    assert len(calls) == 3


def test_only_changed_paths_miss_including_both_sides_of_transition(bench):
    engine, clips, calls = bench
    run = lambda: engine.run("render", dict(clips=clips), print)
    assert run()["cache_hits"] == 0
    clips[2]["keyframes"][0]["yaw"] += 0.0001  # Finer than View.as_dict's display precision.
    assert run()["cache_hits"] == 2 and calls[-1][0].source_in == 6
    clips[0]["transition"] = "whip"
    assert run()["cache_hits"] == 1
    assert [batch[0].source_in for batch in calls[-2:]] == [0, 3]
    clips[0]["keyframes"][1]["yaw"] = -31  # Reverse the incoming spin on clip 2 as well.
    assert run()["cache_hits"] == 1
    clips[:] = [clips[2], clips[0], clips[1]]
    assert run()["cache_hits"] == 3


@pytest.mark.parametrize("ext", [".OSV", ".LRF", ".srt"])
def test_media_and_sidecar_changes_only_invalidate_their_source(bench, ext):
    engine, clips, calls = bench
    engine.run("render", dict(clips=clips), print)
    engine.path_for(clips[1]["file"]).with_suffix(ext).write_bytes(b"replaced")
    assert engine.run("render", dict(clips=clips), print)["cache_hits"] == 2
    assert calls[-1][0].source_in == 3


@pytest.mark.parametrize("change", [{"long_side": 1280}, {"aspect": "9:16"}, {"use_proxy": False}])
def test_draft_parameters_invalidate_all_segments(bench, change):
    engine, clips, _ = bench
    engine.run("render", dict(clips=clips), print)
    assert engine.run("render", dict(clips=clips, **change), print)["cache_hits"] == 0


def test_shared_rough_grade_and_lut_replacement(bench, monkeypatch):
    engine, clips, calls = bench
    preview = lambda: engine.run("preview_clip", dict(clips=clips, index=0), print)
    assert preview()["cache_hits"] == 0
    clips[0]["dlogm_lut"] = True
    monkeypatch.setattr(cache.render, "_boost_levels", lambda src, all_clips: tuple(
        cache.render.level_samples(src, all_clips)))
    assert preview()["cache_hits"] == 0 and calls[-1][0].boost_levels == (1, 7)
    clips[2]["out"] = 9
    assert preview()["cache_hits"] == 0 and calls[-1][0].boost_levels == (1, 7.5)
    lut = engine.root / "test.cube"
    lut.write_text("one")
    monkeypatch.setattr(cache.install, "dlogm_lut", lambda: lut)
    monkeypatch.setattr(cache.color, "has_lut", lambda: True)
    assert preview()["cache_hits"] == 0 and calls[-1][0].boost_levels is None
    assert preview()["cache_hits"] == 1
    lut.write_text("updated")
    assert preview()["cache_hits"] == 0


def test_colour_table_reloads_when_lut_changes_in_place(tmp_path, monkeypatch):
    path = tmp_path / "local.cube"
    monkeypatch.setattr(cache.install, "dlogm_lut", lambda: path)
    monkeypatch.setattr(cache.color, "_N", 2)
    path.write_text("LUT_3D_SIZE 2\n" + "0 0 0\n" * 8)
    dark = cache.color._table()
    assert dark is not None and cache.color._table() is dark
    path.write_text("LUT_3D_SIZE 2\n" + "1.0 1.0 1.0\n" * 8)
    bright = cache.color._table()
    assert bright is not None and (bright != dark).all()


@pytest.mark.parametrize("index", [-1, 3, True, 1.5, "0", None])
def test_preview_index_is_strict(bench, index):
    engine, clips, calls = bench
    with pytest.raises(ValueError, match="index"):
        engine.run("preview_clip", dict(clips=clips, index=index), print)
    assert not calls and not engine.work.exists()


def test_stale_segment_receipts_and_links_are_never_trusted(bench, monkeypatch):
    engine, clips, _ = bench
    preview = lambda: engine.run("preview_clip", dict(clips=clips, index=0), print)
    first = preview()
    path = engine.video_path(first["video"])
    path.write_bytes(b"broken")
    assert preview()["rendered_clips"] == 1
    path.with_suffix(".json").write_text("bad receipt")
    assert preview()["rendered_clips"] == 1
    original = Path.lstat
    monkeypatch.setattr(Path, "lstat", lambda p: SimpleNamespace(st_mode=stat.S_IFLNK) if p == path else original(p))
    with pytest.raises(ValueError, match="链接"):
        preview()


def test_changed_source_during_render_never_publishes_cache(bench, monkeypatch):
    engine, clips, _ = bench
    render = wb.render.render

    def change(*args, **kwargs):
        result = render(*args, **kwargs)
        engine.path_for(clips[0]["file"]).write_bytes(b"changed")
        return result

    monkeypatch.setattr(wb.render, "render", change)
    with pytest.raises(RuntimeError, match="发生变化"):
        engine.run("render", dict(clips=clips), print)
    assert not list(engine.work.rglob("*.mp4"))


@pytest.mark.parametrize("failure", ["timeout", "frames"])
def test_failed_concat_falls_back_to_verified_full_render(bench, monkeypatch, failure):
    engine, clips, calls = bench

    def fail(cmd, timeout):
        Path(cmd[-1]).write_text("179")
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd, timeout)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(wb.media, "run", fail)
    result = engine.run("render", dict(clips=clips), print)
    assert "拼接" in result["notes"][-1] and len(calls[-1]) == 3
    assert engine.video_path(result["video"]).read_text() == "180"
    assert not list(engine.work.rglob("*.ffconcat"))


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="requires ffmpeg and ffprobe")
def test_real_concat_keeps_frame_grid_and_seek_points(tmp_path):
    parts = []
    for i, count in enumerate((7, 11)):
        path = tmp_path / f"{i}.mp4"
        result = wb.media.run([wb.media.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=96x64:r=30000/1001",
                               "-frames:v", str(count), "-c:v", "libx264", str(path)], 30)
        if "Unknown encoder" in result.stderr:
            pytest.skip("FFmpeg was built without libx264")
        assert result.returncode == 0, result.stderr
        parts.append((path, count))
    out = tmp_path / "combined.mp4"
    cache._concat(parts * 5, out)
    report = wb.verify.check(str(out), 3.003, "96x64", 30000 / 1001, full_decode=True)
    assert report["ok"] and report["frames"] == report["decoded_frames"] == 90
    result = wb.media.run([wb.media.FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "packet=pts_time,flags", "-of", "json", str(out)], 30)
    packets = json.loads(result.stdout)["packets"]
    seek = [round(float(p["pts_time"]) * cache._RATE) for p in packets if "K" in p["flags"]]
    assert seek == [18 * i + offset for i in range(5) for offset in (0, 7)]
