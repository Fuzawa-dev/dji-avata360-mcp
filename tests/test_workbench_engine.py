"""Exercise the local workbench without launching Studio, ffmpeg, or an HTTP server."""
import json
import stat
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from dji360 import workbench_engine as wb


@pytest.fixture
def engine(tmp_path, monkeypatch):
    source = tmp_path / "footage" / "flight" / "clip.OSV"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"footage")
    source.with_suffix(".LRF").touch()

    def probe(path):
        file = Path(path)
        assert file.is_relative_to(tmp_path / "footage")
        if file.name == "broken.osv":
            raise RuntimeError("moov atom not found")
        return wb.media.OsvInfo(file.as_posix(), 10, 30, 3840, 2, wb.media.sidecar(path, ".LRF"),
                                None, None, "DLog-M", 7.0)

    monkeypatch.setattr(wb.media, "require_osv", probe)
    monkeypatch.setattr(wb.gui, "studio", lambda: pytest.fail("unexpected Studio access"))
    return wb.Engine(tmp_path)


def edit(engine):
    key = engine.library()[0]["id"]
    return {"aspect": "9:16", "clips": [{"file": key, "in": 1, "out": 7,
                                       "keyframes": [{"t": 0, "pitch": -30}], "smooth": True}]}


def test_review_notes_and_protected_keys_survive_saving_a_followed_clip(engine):
    payload = edit(engine)
    clip = payload["clips"][0]
    clip["tracking_backup"] = clip.pop("keyframes")
    clip["tracking_backup"][0]["locked"] = True
    clip["follow"] = {"sightings": [{"t": t, "yaw": 3, "pitch": 0} for t in (1, 4, 7)]}
    report = dict(found_share=.78, notes=["请检查跟踪点"], lost=[[1.0, 2.3]], samples=21, verified=False)
    saved = engine.run("save", dict(**payload, reports=[report], name="主体"), print)
    loaded = wb.Engine(engine.root).load(saved["id"])
    assert loaded["reports"] == [report]
    assert loaded["clips"][0]["tracking_backup"][0]["locked"] is True
    for invalid in ([report, None], [{**report, "lost": [[2, 10]]}], [{**report, "found_share": 2}]):
        with pytest.raises(ValueError):
            engine.run("save", dict(**payload, reports=invalid, name="主体"), print)
    assert len(list(engine.saved.glob("*.json"))) == 1


def test_recursive_library_bad_files_and_refresh(engine):
    item, = engine.library()
    assert item["name"] == "clip.OSV" and item["proxy"] and not item["error"]
    assert item["fps"] == 30 and item["duration"] == 10
    (engine.footage / "broken.osv").touch()
    (engine.footage / "clip.OSV").touch()
    found = engine.library()
    assert len({r["id"] for r in found}) == 3
    assert next(r for r in found if r["name"] == "broken.osv")["error"]
    assert engine.path_for(item["id"]) == engine.footage / "flight" / "clip.OSV"
    for key in ("../secret", str(engine.path_for(item["id"])), None):
        with pytest.raises(ValueError):
            engine.path_for(key)
        with pytest.raises(ValueError):
            engine.video_path(key)


def test_linked_directories_and_sidecars_are_not_followed(engine, monkeypatch):
    key = engine.library()[0]["id"]
    source = engine.path_for(key)
    real_stat = Path.lstat
    blocked = set()

    def lstat(path):
        if path in blocked:
            return SimpleNamespace(st_mode=stat.S_IFLNK)
        return real_stat(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    blocked.add(source.with_suffix(".LRF"))
    with pytest.raises(ValueError, match="链接"):
        engine.path_for(key)
    assert engine.library()[0]["error"]
    blocked.add(source.parent)
    with pytest.raises(ValueError, match="链接"):
        engine.path_for(key)
    assert not engine.library()


def test_legacy_projects_only_reuse_registered_files(engine, monkeypatch):
    engine.previews.mkdir()
    source = engine.footage / "flight" / "clip.OSV"
    key = engine.library()[0]["id"]
    legacy = engine.previews / "flight.json"
    doc = {"style": "freestyle", "intensity": 0.85, "target_seconds": 4,
           "clips": [{"file": source.as_posix(), "in": 0, "out": 4, "stabilize": False,
                      "dlogm_lut": True, "keyframes": [{"t": 0, "yaw": 35}]}]}
    legacy.write_text(json.dumps(doc), encoding="utf-8")
    original = legacy.read_bytes()
    video = legacy.with_suffix(".mp4")
    video.write_bytes(b"video")
    (engine.previews / "report.qc.json").write_text(json.dumps(doc))
    (engine.previews / "damaged.json").write_text("{")
    (engine.previews / "empty.json").write_text("[]")
    doc["clips"][0]["file"] = "E:/outside/clip.OSV"
    (engine.previews / "unsafe.json").write_text(json.dumps(doc))
    real_stat = Path.stat

    def checked(path, **kwargs):
        assert path.drive.upper() not in {"E:", "F:"}
        return real_stat(path, **kwargs)

    monkeypatch.setattr(Path, "stat", checked)
    project, = engine.projects()
    assert project["name"] == "flight" and project["preview"] and project["duration"] == 4
    data = engine.load(project["id"])
    assert data["settings"] == {"camera_style": "freestyle", "intensity": 0.85, "target_seconds": 4}
    clip, = data["clips"]
    assert clip["file"] == key and not clip["stabilize"] and clip["dlogm_lut"]
    assert engine.video_path(data["video"]) == video
    saved = engine.run("save", {k: data[k] for k in ("name", "clips", "aspect", "video")}, print)
    assert saved["video"] == data["video"]
    assert saved["settings"] is None and original == legacy.read_bytes()
    assert wb.Engine(engine.root).load(saved["id"]) == saved
    video.write_bytes(b"replaced")
    with pytest.raises(ValueError):
        engine.video_path(data["video"])
    assert not engine.load(saved["id"])["video"]


@pytest.mark.parametrize("settings", [
    dict(camera_style="fpv", intensity=0.63, auto_roll=False, target_seconds=42, shot_seconds=3.5, transition="whip"),
    dict(camera_style="steady", intensity=0, auto_roll=False),
    {},
])
def test_saved_settings_round_trip_without_invented_defaults(engine, settings):
    saved = engine.run("save", dict(**edit(engine), name="预设", settings=settings), print)
    assert saved["settings"] == settings
    assert wb.Engine(engine.root).load(saved["id"])["settings"] == settings


@pytest.mark.parametrize("settings", [
    {"camera_style": "auto"}, {"intensity": True}, {"intensity": float("nan")}, {"intensity": 1.01},
    {"auto_roll": 1}, {"target_seconds": 181}, {"target_seconds": "30"}, {"shot_seconds": 1},
    {"transition": "zoom"}, {"aspect": "9:16"}, {"files": []}, [],
])
def test_invalid_settings_are_rejected_before_writing(engine, settings):
    with pytest.raises(ValueError, match="settings"):
        engine.run("save", dict(**edit(engine), name="预设", settings=settings), print)
    assert not engine.saved.exists()


@pytest.mark.parametrize("action, extra", [
    ("camera", {"intensity": float("nan")}), ("camera", {"camera_style": "unknown"}),
    ("render", {"long_side": 2048}), ("render", {"use_proxy": "false"}),
    ("render", {"output": "../file.mp4"}), ("save", {"name": " "}),
    ("studio", {"fps": 120}), ("studio", {"resolution": "8K"}),
    ("studio", {"project_id": 7}), ("studio", {"aspect": "0:1"}), ("unknown", {}),
])
def test_invalid_requests_are_rejected_without_side_effects(engine, action, extra):
    with pytest.raises(ValueError):
        engine.run(action, {**edit(engine), **extra}, print)
    assert not engine.work.exists()


def test_no_arbitrary_source_or_impossible_range(engine):
    cut = edit(engine)
    clip = cut["clips"][0]
    for change in ({"out": 20}, {"out": float("inf")}, {"in": -2},
                   {"file": str(engine.path_for(clip["file"]))}, {"file": "../clip.OSV"}):
        with pytest.raises(ValueError):
            engine.run("save", {"name": "bad", "clips": [{**clip, **change}]}, print)
    with pytest.raises(ValueError, match="转场"):
        engine.run("save", {"name": "bad", "clips": [{**clip, "out": 1.2, "transition": "roll"}, clip]}, print)
    assert not engine.work.exists()


@pytest.mark.parametrize("auto_roll, transition, count", [(False, "auto", 1), (True, "auto", 2), (True, "cut", 1)])
def test_suggest_returns_editable_ids_and_honors_roll(engine, monkeypatch, auto_roll, transition, count):
    key = engine.library()[0]["id"]

    def suggest(files, target, shot, aspect, effect, **options):
        assert files == [str(engine.path_for(key))] and effect == "cut"
        assert options["progress"] is print
        return dict(clips=[{"file": files[0], "in": 1, "out": 7,
                            "keyframes": [dict(t=t, yaw=t, pitch=-12, fov=60) for t in (0, 3, 6)]}],
                    selections=[{"type": "generic"}], notes=[], skipped=[], checked=0, filtered=[])

    monkeypatch.setattr(wb.planning.highlights, "suggest", suggest)
    plan = engine.run("suggest", dict(files=[key], camera_style="freestyle", transition=transition,
                                      auto_roll=auto_roll), print)
    assert plan["duration"] == 6 and len(plan["clips"]) == count
    assert all(c["file"] == key for c in plan["clips"])
    assert (plan["clips"][0]["transition"] == "roll") == (count == 2)
    monkeypatch.setattr(wb.camera, "_action", lambda clip: "generic")
    monkeypatch.setattr(wb.camera.flightview, "keyframes", lambda *args: ([{"t": 0, "yaw": 1}], []))
    revised = engine.run("camera", dict(clips=plan["clips"], camera_style="steady"), print)
    assert revised["clips"][0]["keyframes"][0]["yaw"] == 1
    assert revised["clips"][0]["file"] == key


def test_render_save_and_stale_preview(engine, monkeypatch):
    cut = edit(engine)

    def render(clips, output, aspect, long_side, use_proxy):
        assert Path(clips[0].file) == engine.path_for(cut["clips"][0]["file"])
        assert aspect == "9:16" and long_side == 1280 and not use_proxy
        Path(output).write_bytes(b"draft")
        return dict(duration=6, frames=180, size="720x1280", fps="30", encoder="libx264", seconds_taken=2)

    monkeypatch.setattr(wb.render, "render", render)
    monkeypatch.setattr(wb.verify, "check", lambda *args: {"ok": True, "codec": "h264"})
    result = engine.run("render", {**cut, "long_side": 1280, "use_proxy": False}, print)
    path = engine.video_path(result["video"])
    assert path == Path(result["path"]) and path.parent == engine.renders
    payload = dict(**cut, name="../same", video=result["video"])
    one, two = [engine.run("save", payload, print) for _ in range(2)]
    assert one["id"] != two["id"] and len(list(engine.saved.glob("*.json"))) == 2
    assert one["video"] == result["video"] and engine.load(two["id"]) == two
    assert wb.Engine(engine.root).load(one["id"]) == one
    payload["clips"][0]["keyframes"][0]["pitch"] += 1
    assert engine.run("save", payload, print)["video"] is None
    engine.path_for(payload["clips"][0]["file"]).write_bytes(b"changed footage")
    assert engine.load(one["id"])["video"] is None


def test_disallowed_studio_folder_is_rejected_before_stat_or_gui(engine, monkeypatch):
    cut = edit(engine)
    real = wb._plain

    def guard(path):
        assert path.drive.upper() not in {"E:", "F:"}
        return real(path)

    monkeypatch.setattr(wb, "_plain", guard)
    monkeypatch.setattr(wb.gui, "export_folder", lambda: Path("F:/exports"))
    with pytest.raises(ValueError, match="导出文件夹"):
        engine.run("studio", cut, print)


@pytest.mark.parametrize("fail", ["preflight", "verification", None])
def test_studio_is_independent_and_checked(engine, monkeypatch, fail):
    cut = edit(engine)
    folder = engine.root / "exports"
    folder.mkdir()
    events, output = [], []
    monkeypatch.setattr(wb.gui, "export_folder", lambda: folder)
    monkeypatch.setattr(wb.draft, "_db_rows", lambda sql: [])
    monkeypatch.setattr(wb.gui, "studio", lambda: nullcontext("window"))
    labels = []
    monkeypatch.setattr(wb.gui, "new_project", lambda st, name, ratio: labels.append(name) or 42)
    monkeypatch.setattr(wb.draft, "load_for_write", lambda pid: (Path("draft.json"), {}))

    def write(pid, specs, aspect, fps, *, dry_run=False, snapshot):
        assert pid == 42 and fps == 60 and aspect == "9:16" and not snapshot[1]
        snapshot[1]["mutated"] = True
        events.append("preflight" if dry_run else "write")
        if dry_run and fail == "preflight":
            raise ValueError("bad preflight")
        return {"duration": 6.0}

    def start(st, pid, name, panorama, resolution, fps, bitrate, duration, count, *, output_folder):
        assert pid == 42 and not panorama and resolution == "4K" and fps == 60
        assert (duration, count) == (6.0, 1) and output_folder == folder
        events.append("export")
        output.append(folder / f"{name}.mp4")
        return {"job": 1, "status": "exporting"}

    def wait(job, seconds, *, output_folder):
        assert job == 1 and output_folder == folder
        output[0].write_bytes(b"studio export")
        return {"job": 1, "status": "done", "output": str(output[0])}

    def check(path, duration, size, fps):
        assert (duration, size, fps) == (6.0, "2160x3840", 60)
        events.append("verify")
        return dict(ok=fail != "verification", duration=duration, size=size, fps=fps, errors=["bad video"])

    monkeypatch.setattr(wb.draft, "write_timeline", write)
    monkeypatch.setattr(wb.draft, "check_export_cut", lambda *args: events.append("readback"))
    monkeypatch.setattr(wb.gui, "start_export", start)
    monkeypatch.setattr(wb.gui, "wait_export", wait)
    monkeypatch.setattr(wb.verify, "check", check)
    if fail:
        with pytest.raises((RuntimeError, ValueError), match="bad"):
            engine.run("studio", cut, print)
    else:
        result = engine.run("studio", cut, print)
        assert result["path"] == str(output[0]) and engine.video_path(result["video"]) == output[0]
        assert labels == [result["project_name"]] and len(labels[0]) <= 13
        assert result["name"] == output[0].stem and result["name"].startswith("Avata-")
        assert labels[0].split("-")[-1] == result["name"].split("-")[-1]
    expected = ["preflight", "write", "readback", "export", "verify"]
    assert events == (expected[:1] if fail == "preflight" else expected)
