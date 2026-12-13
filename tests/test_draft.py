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
