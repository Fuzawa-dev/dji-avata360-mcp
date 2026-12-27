import json
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from dji360 import draft


def test_signature_matches_what_load_checks():
    text = draft.dump_signed({"nodes": [{"id": "a", "名": "灯塔"}]})
    doc = json.loads(text)
    body = text[text.index('"data":') + len('"data":'):text.rindex("}")].strip()
    assert format(zlib.crc32(body.encode("utf-8")), "08x") == doc["signature"]
    assert doc["signature_method"] == "crc32"


@pytest.mark.parametrize("k", [{"t": 1.5, "yaw": 30, "pitch": -10, "roll": 5, "fov": 80, "distortion": 0.5, "ease": 1},
                               {"t": 0, "yaw": -170, "pitch": 0, "roll": 0, "fov": 60, "distortion": 1, "ease": 0}])
def test_keyframes_survive_a_round_trip(k):
    back = draft._kf_out(draft._kf_in(k, 2_000_000), 2_000_000)
    for name in ("t", "yaw", "pitch", "roll", "fov", "distortion", "ease"):
        assert back[name] == pytest.approx(k[name], abs=0.01)


def test_unwrap_takes_the_short_way():
    out = draft.unwrap_yaw([{"t": 0, "yaw": 170}, {"t": 1, "yaw": -170}, {"t": 2, "yaw": -100}])
    assert [k["yaw"] for k in out] == [170, 190, 260]


def test_written_clip_reads_back():
    spec = draft.ClipSpec("C:/x.OSV", 10, 14, [{"t": 0, "yaw": 0, "fov": 70, "ease": 1},
                                                {"t": 4, "yaw": 350, "pitch": 10, "fov": 90}])
    cid, nodes = draft._clip_nodes(spec, "track", 0, 4_000_000, 10_000_000, 14_000_000, "asset", "lut")
    doc = {"data": {"nodes": [
        {"__type__": "Draft", "id": "d", "tracks": ["track"], "draft_settings": "s"},
        {"__type__": "DraftSettings", "id": "s", "fps": [30, 1], "ratio": [9, 16]},
        {"__type__": "Track", "id": "track", "type": 1, "clips": [{"id": cid, "s": 0, "e": 4_000_000}]},
        {"__type__": "Asset", "id": "asset", "locator": "C:/x.OSV"}, *nodes]}}
    s = draft.summarize(doc)
    assert s["ratio"] == [9, 16]
    c = s["tracks"][0]["clips"][0]
    assert c["source_in"] == 10 and c["source_out"] == 14 and c["dlogm_lut"]
    assert [k["yaw"] for k in c["keyframes"]] == [0, -10]  # the short way round
    assert [k["ease"] for k in c["keyframes"]] == [1, 3]


class FakeProcess:
    def __init__(self, pid, name, cmdline):
        self.pid, self.info = pid, {"name": name, "cmdline": cmdline}

    def cmdline(self):
        assert self.info["name"].lower() == "dji studio.exe"
        return self.info["cmdline"]


def test_helpers_do_not_count_as_dji_studio(monkeypatch):
    exe = "D:/DJI Studio/1.2/DJI Studio.exe"
    procs = [FakeProcess(1, "DJI Studio.exe", [exe, "--type=quicklook"]), FakeProcess(2, "explorer.exe", ["explorer.exe"])]
    monkeypatch.setattr(draft.psutil, "process_iter", lambda attrs=None: iter(procs))
    assert not draft.studio_running()
    procs.append(FakeProcess(3, "DJI Studio.exe", [exe]))
    assert [p.pid for p in draft.studio_processes()] == [3]


def legacy_project():
    view = {"distortion": 0.2, "fov": 77.16, "hDegree": -14.45, "rotationZ": 18, "vDegree": -5}
    keys = [{"position": 90000 + 30000 * i, "transition": 3, "params": {**view, "hDegree": 10.0 * i}} for i in range(2)]
    def clip(start, a, b, mode, para, **kw):
        return {"path": "C:/x.OSV", "framein": start, "in": a, "out": b - 1, "length": b - a, "speed": 1, "filters": [
            {"id": "mika.panorama", "para": [{"name": "panorama_cus_viewing_mode", "value": mode}, *para]},
            {"id": "mika.json", "slug": "LOG_SomeLUT"}], **kw}
    return {"profile": {"width": 1080, "height": 1920, "framerate": 30}, "video": {"tractor": [{"fragments": [
        clip(0, 60000, 180000, "1", [{"name": "panorama_cus_key_Frames_1", "value": json.dumps(keys)},
                                     {"name": "panorama_cus_preview_params_1", "value": json.dumps(view)}]),
        clip(120000, 0, 60000, "1", [{"name": "panorama_cus_preview_params_1", "value": json.dumps(view)}], speed=2),
        clip(180000, 0, 30000, "2", [])]}]}}


def test_projects_of_older_versions_can_be_read():
    s = draft.summarize_legacy(legacy_project())
    a, b, c = s["tracks"][0]["clips"]
    assert s["ratio"] == [9, 16] and s["fps"] == 30
    assert a["timeline"] == [0, 4] and a["source_in"] == 2 and a["source_out"] == pytest.approx(6, abs=0.001)
    assert [(k["t"], k["yaw"], k["roll"], k["ease"]) for k in a["keyframes"]] == [(1, 0, 18, 3), (2, 10, 18, 3)]
    assert "static_view" not in a and a["lut"] == "LOG_SomeLUT" and "speed" not in a
    assert b["static_view"]["yaw"] == -14.45 and b["static_view"]["pitch"] == -5 and b["speed"] == 2
    assert "camera view" in c["view_mode"] and c["keyframes"] == []


def test_projects_of_older_versions_are_never_written(monkeypatch, tmp_path):
    monkeypatch.setattr(draft, "studio_running", lambda: False)
    monkeypatch.setattr(draft, "PROJECTS", tmp_path)
    (tmp_path / "7").mkdir()
    file = tmp_path / "7" / "abc.proj"
    file.write_text(json.dumps(legacy_project()), encoding="utf-8")
    before = file.read_bytes()
    with pytest.raises(FileNotFoundError, match="read, not written"):
        draft.write_timeline(7, [draft.ClipSpec("C:/x.OSV", 0, 1, [])])
    assert file.read_bytes() == before and [p.name for p in (tmp_path / "7").iterdir()] == ["abc.proj"]
    assert draft.legacy_file(7) == file


@pytest.fixture
def project(monkeypatch, tmp_path):
    monkeypatch.setattr(draft, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(draft, "BACKUPS", tmp_path / "backups")
    monkeypatch.setattr(draft, "OPEN_JSON", tmp_path / "project_json.json")
    monkeypatch.setattr(draft, "studio_running", lambda: True)
    monkeypatch.setattr(draft, "verified_open_ids", lambda: draft.open_project_ids(strict=True))
    monkeypatch.setattr(draft.install, "version_warning", lambda: None)
    monkeypatch.setattr(draft.media, "probe", lambda path: SimpleNamespace(
        path=path, duration=10, video_streams=2, color_mode=None, lens_size=3840))
    draft.OPEN_JSON.write_text('{"openedProject":[8, "9"]}', encoding="utf-8")
    path = draft.draft_dir(7) / "1" / "draft.json"
    path.parent.mkdir(parents=True)
    path.write_text(draft.dump_signed({"nodes": [
        {"__type__": "Draft", "id": "d", "tracks": ["v"], "draft_settings": "s"},
        {"__type__": "DraftSettings", "id": "s", "fps": [30, 1], "ratio": [16, 9]},
        {"__type__": "Track", "id": "v", "type": 1}
    ]}), encoding="utf-8")
    return path


def test_final_six_frames_are_preserved_at_the_end_of_a_file(project):
    clip = draft.ClipSpec("relative.OSV", 9.8, 10, [])
    result = draft.write_timeline(7, [clip], dry_run=True)
    assert result["duration"] == 0.2
    assert result["clips"][0]["source"] == [9.8, 10.0]


def test_export_preflight_catches_a_dropped_shot(project):
    clips = [draft.ClipSpec(f"flight-{i}.OSV", 2, 6, []) for i in range(4)]
    draft.write_timeline(7, clips)
    draft.check_export_cut(7, 16, 4)
    draft.write_timeline(7, clips[:1] + clips[2:])
    with pytest.raises(ValueError, match="3 clips, expected 4, 12s, expected 16s"):
        draft.check_export_cut(7, 16, 4)
    with pytest.raises(ValueError, match="expected 16s"):
        draft.check_export_cut(7, 16, None)
    with pytest.raises(ValueError, match="3 clips"):
        draft.check_export_cut(7, None, 4)
    draft.check_export_cut(7, 12 + 1/30, 3)
    with pytest.raises(ValueError, match="positive"):
        draft.check_export_cut(7, float("nan"), None)


def test_same_second_writes_keep_both_backups(project, monkeypatch):
    monkeypatch.setattr(draft.time, "strftime", lambda *args: "20260101-000000-")
    clip = draft.ClipSpec("relative.OSV", 0, 1, [])
    initial = project.read_bytes()
    assert draft.write_timeline(7, [clip], dry_run=True)["dry_run"]
    assert not draft.BACKUPS.exists()
    first = draft.write_timeline(7, [clip], " 9 / 16 ")
    after_first = project.read_bytes()
    second = draft.write_timeline(7, [clip], "16:9")
    assert first["ratio"] == [9, 16] and second["ratio"] == [16, 9]
    assert first["backup"] != second["backup"]
    for result, content in ((first, initial), (second, after_first)):
        assert (Path(result["backup"]) / "draft.proj" / "1" / "draft.json").read_bytes() == content
    clip_info = draft.summarize(draft.load_for_write(7)[1])["tracks"][0]["clips"][0]
    assert clip_info["file"] == Path(clip.file).resolve().as_posix()


@pytest.mark.parametrize("state", ["{", "{}", "null", '{"openedProject":"7"}', '{"openedProject":[true]}',
                                   '{"openedProject":[7.5]}', '{"openedProject":null}', None])
def test_unknown_open_state_blocks_writes(project, state):
    if state is None:
        draft.OPEN_JSON.unlink()
    else:
        draft.OPEN_JSON.write_text(state, encoding="utf-8")
    assert draft.open_project_ids() == []
    with pytest.raises(RuntimeError, match="Cannot verify"):
        draft.make_blank(7)
    assert not draft.BACKUPS.exists()


@pytest.mark.parametrize("change", ["in_place", "generation", "reopened"])
def test_project_changes_during_backup_block_replacement(project, monkeypatch, change):
    before = project.read_bytes()
    changed = draft.dump_signed({**draft.load(7)[1]["data"], "extra": 1}).encode()
    backup = draft.backup

    def concurrent_save(pid):
        saved = backup(pid)
        if change == "in_place":
            project.write_bytes(changed)
        elif change == "generation":
            other = project.parents[1] / "2" / "draft.json"
            other.parent.mkdir()
            other.write_bytes(before)
        else:
            draft.OPEN_JSON.write_text('{"openedProject":["7"]}', encoding="utf-8")
        return saved

    monkeypatch.setattr(draft, "backup", concurrent_save)
    with pytest.raises(RuntimeError, match="is open" if change == "reopened" else "changed"):
        draft.write_timeline(7, [draft.ClipSpec("x.OSV", 0, 1, [])])
    assert project.read_bytes() == (changed if change == "in_place" else before)
    assert not list(project.parents[2].rglob(".dji360-*"))


def test_only_one_writer_per_project(project):
    before = project.read_bytes()
    with draft._writer(7):
        with pytest.raises(RuntimeError, match="in progress"):
            draft.make_blank(7)
    assert project.read_bytes() == before
    draft.make_blank(7, "9:16")
    assert draft.summarize(draft.load_for_write(7)[1])["ratio"] == [9, 16]


def test_stale_plan_is_rejected_before_backup(project):
    snapshot = draft.load_for_write(7)
    draft.make_blank(7, "9:16")
    newer = project.read_bytes()
    with pytest.raises(RuntimeError, match="changed"):
        draft.write_timeline(7, [draft.ClipSpec("x.OSV", 0, 1, [])], snapshot=snapshot)
    assert project.read_bytes() == newer and not draft.BACKUPS.exists()


@pytest.mark.parametrize("failure", ["copy", "replace"])
def test_failed_commit_preserves_original(project, monkeypatch, failure):
    def fail(*args, **kwargs):
        raise OSError("disk full")

    before = project.read_bytes()
    if failure == "copy":
        monkeypatch.setattr(draft.shutil, "copytree", fail)
    else:
        monkeypatch.setattr(draft.os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        draft.write_timeline(7, [draft.ClipSpec("x.OSV", 0, 1, [])])
    assert project.read_bytes() == before
    assert not list(project.parents[2].rglob(".dji360-*"))
    assert len(list(draft.BACKUPS.rglob("draft.proj"))) == (0 if failure == "copy" else 1)


@pytest.mark.parametrize("problem", ["duplicate_id", "missing_track", "invalid_settings", "bad_signature"])
def test_invalid_structure_is_never_written(project, problem):
    data = draft.load(7)[1]["data"]
    root, settings, track = data["nodes"]
    if problem == "duplicate_id":
        data["nodes"].append(track)
    elif problem == "missing_track":
        root["tracks"] = ["missing"]
    elif problem == "invalid_settings":
        settings["__type__"] = "Track"
    text = draft.dump_signed(data)
    if problem == "bad_signature":
        text = text.replace("[16,9]", "[9,16]")
    project.write_text(text, encoding="utf-8")
    with pytest.raises(RuntimeError, match="project format"):
        draft.make_blank(7)
    assert project.read_text(encoding="utf-8") == text


def test_single_lens_video_never_written(project, monkeypatch):
    monkeypatch.setattr(draft.media, "probe", lambda path: SimpleNamespace(duration=3, video_streams=1))
    before = project.read_bytes()
    with pytest.raises(ValueError, match="360"):
        draft.write_timeline(7, [draft.ClipSpec("ordinary.mp4", 0, 1, [])])
    assert project.read_bytes() == before and not draft.BACKUPS.exists()


@pytest.mark.parametrize("ratio", ["", "9", "0:1", "-1:2", "1:2:3", "1.2/3", "abc"])
def test_invalid_ratio_never_saved(project, ratio):
    before = project.read_bytes()
    with pytest.raises(ValueError, match="aspect ratio"):
        draft.write_timeline(7, [draft.ClipSpec("x.OSV", 0, 1, [])], ratio)
    with pytest.raises(ValueError, match="aspect ratio"):
        draft.make_blank(7, ratio)
    assert project.read_bytes() == before and not draft.BACKUPS.exists()
