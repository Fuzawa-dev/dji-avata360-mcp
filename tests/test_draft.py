import json
import zlib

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
    monkeypatch.setattr(draft, "PROJECTS", tmp_path)
    (tmp_path / "7").mkdir()
    file = tmp_path / "7" / "abc.proj"
    file.write_text(json.dumps(legacy_project()), encoding="utf-8")
    before = file.read_bytes()
    with pytest.raises(FileNotFoundError, match="read, not written"):
        draft.write_timeline(7, [draft.ClipSpec("C:/x.OSV", 0, 1, [])])
    assert file.read_bytes() == before and [p.name for p in (tmp_path / "7").iterdir()] == ["abc.proj"]
    assert draft.legacy_file(7) == file
