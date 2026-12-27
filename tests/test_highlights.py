"""Selection invariants and hand-off of an edit to the existing timeline tools."""
import json
from pathlib import Path
from random import Random
from types import SimpleNamespace

import numpy as np
import pytest

from dji360 import camera, highlights as H, media, projection as P, server, telemetry
from dji360.specs import Clip, sequence


def event(kind, start, end, score):
    return {"type": kind, "in": start, "out": end, "score": score}


@pytest.fixture
def flights(tmp_path, monkeypatch):
    data = {
        "A.OSV": (20, [event("turn", 3, 7, 0.8), event("turn", 8, 12, 0.79)]),
        "B.OSV": (16, [event("dive", 8, 12, 0.9)]),
        "C.OSV": (10, [event("turn", 5, 10, 0.31)]),
        "no-gps.OSV": (6.125, []),
        "short.OSV": (1.5, []),
    }
    monkeypatch.chdir(tmp_path)
    for name in [*data, "missing.OSV"]:
        Path(name).touch()

    def info(file):
        if Path(file).name not in data:
            raise RuntimeError("ffprobe failed: moov atom not found")
        return SimpleNamespace(duration=data[Path(file).name][0], video_streams=2)

    def find(file, count):
        assert "no-gps" not in file
        return {"moments": data[Path(file).name][1], "flight": {"position_unreliable_near_s": [10.0]}}

    t = np.arange(0, 20, 0.1)
    att = SimpleNamespace(t=t, aircraft=np.tile([1, 0, 0, 0], (len(t), 1)), ref_heading=17)
    monkeypatch.setattr(media, "probe", info)
    monkeypatch.setattr(media, "frame_grid", lambda file: (30, 600))
    monkeypatch.setattr(telemetry.FlightPath, "of", lambda file: None if "no-gps" in file else att)
    monkeypatch.setattr(telemetry.Attitude, "of", lambda file: att)
    monkeypatch.setattr(H.moments, "find", find)
    return list(data)


def test_edit_keeps_input_order_and_avoids_a_near_repeat(flights):
    result = json.loads(server.suggest_edit(flights, 12, 4, "9:16", "planet"))
    assert result["duration"] == 12 and result["aspect"] == "9:16"
    clips = [Clip.model_validate(c) for c in result["clips"]]
    assert [Path(c.file).name for c in clips] == flights[:3]
    assert [c.transition for c in clips] == ["planet", "planet", "cut"]
    assert [e["at"] for e in result["selections"]] == [0, 4, 8]
    assert [e["type"] for e in result["selections"]] == ["turn", "dive", "turn"]
    assert all(c.smooth and c.keyframes[0].t == 0 and c.keyframes[-1].t == 4 for c in clips)
    assert any("Clip 2" in n and "GPS" in n for n in result["notes"])
    plan, notes = sequence(clips, result["aspect"])
    assert not notes and len(plan) == 3
    assert plan[0].keyframes[-1].view.pitch == pytest.approx(-90)


def test_duplicate_damage_shortfall_and_no_gps(flights):
    paths = ["missing.OSV", "no-gps.OSV", "./no-gps.OSV", "short.OSV"]
    result = H.suggest(paths, target_seconds=12, transition="planet")
    assert result["duration"] == 7.625
    assert [s["reason"] for s in result["skipped"]] == ["damaged or unfinished recording", "duplicate path"]
    assert all(c["type"] == "generic" and c["score"] is None for c in result["selections"])
    assert all("transition" not in c for c in result["clips"])
    assert any("Used a cut" in n for n in result["notes"])
    assert any("No source range" in n for n in result["notes"])
    assert H.suggest(paths[:1])["clips"] == []


def test_one_call_freestyle_and_reframing_an_existing_edit_agree(flights):
    paths = flights[:3]
    edit = json.loads(server.suggest_edit(paths, 12, 4, "9:16", "auto", "freestyle", 0.85))
    source = H.suggest(paths, 12, 4, "9:16")
    original = [Clip.model_validate(c) for c in source["clips"]]
    restyled = json.loads(server.auto_camera(original, "9:16", "freestyle", 0.85))
    assert edit["clips"] == restyled["clips"]
    assert sum(c.get("transition") == "roll" for c in edit["clips"]) == 1
    assert all(c.transition == "cut" for c in original)
    assert any("roll_at" in s for s in edit["selections"])
    sequence([Clip.model_validate(c) for c in edit["clips"]], "9:16")


def test_single_take_roll_has_no_gap_and_crosses_inverted_once(flights):
    clip = Clip(file="A.OSV", in_=1.25, out=8.25, dlogm_lut=False, keyframes=[{"yaw": -52}])
    edit = camera.plan([clip], "9:16", "freestyle", 0.9, True)
    assert clip.keyframes[0].yaw == -52
    a, b = [Clip.model_validate(c) for c in edit["clips"]]
    assert a.in_ == clip.in_ and a.out == b.in_ == 4.75 and b.out == clip.out
    assert a.dlogm_lut is b.dlogm_lut is False
    assert edit["moves"][0]["roll_at"] == 3.5
    (left, right), notes = sequence([a, b], "9:16")
    assert not notes
    last, first = left.keyframes[-1].view, right.keyframes[0].view
    assert abs(last.roll) == 180 and last.roll == -first.roll
    for field in ("yaw", "pitch", "fov", "distortion"):
        assert getattr(last, field) == pytest.approx(getattr(first, field))
    angles = [P.view_at(k, t).roll for k in (left.keyframes, right.keyframes) for t in np.linspace(0, 3.5, 81)]
    assert abs(np.unwrap(angles, period=360)[-1]) == pytest.approx(360)
    one = json.loads(server.suggest_edit(["A.OSV"], 6, 6, transition="auto", camera_style="freestyle"))
    assert len(one["clips"]) == len(one["selections"]) == 2
    assert one["selections"][1]["at"] == one["selections"][0]["roll_at"] == 3


@pytest.mark.parametrize("style,intensity,enabled", [("steady", 1, True), ("fpv", 1, True),
                                                   ("freestyle", 0.49, True), ("freestyle", 1, False)])
def test_no_surprise_roll(style, intensity, enabled, flights):
    clips = [Clip(file="A.OSV", in_=0, out=6), Clip(file="B.OSV", in_=3, out=9)]
    edit = camera.plan(clips, "16:9", style, intensity, enabled)
    assert all(c.get("transition", "cut") == "cut" for c in edit["clips"])


def test_auto_camera_keeps_tracking_and_existing_effects(flights):
    tracked = Clip(file="B.OSV", in_=0, out=4, follow={"sightings": [
        {"t": 1, "yaw": 2, "pitch": 0}, {"t": 3, "yaw": 20, "pitch": 2}]})
    clip = Clip(file="A.OSV", in_=2, out=6, transition="planet")
    edit = camera.plan([clip, tracked], "16:9", "freestyle", 1, True)
    assert Clip.model_validate(edit["clips"][1]) == tracked
    assert edit["clips"][0]["transition"] == "planet"
    assert not any("roll_at" in m for m in edit["moves"])
    with pytest.raises(ValueError):
        camera.plan([clip], "16:9", "fpv", float("nan"), True)


def test_usable_video_may_be_shorter_than_the_container(flights, monkeypatch):
    monkeypatch.setattr(media, "frame_grid", lambda file: (30, 90))
    result = H.suggest(["B.OSV"], target_seconds=7)
    assert result["duration"] == result["clips"][0]["out"] == 3
    monkeypatch.setattr(media, "frame_grid", lambda file: (30, 20))
    Path("B.OSV").write_bytes(b"short replacement")
    assert "one second" in H.suggest(["B.OSV"])["skipped"][0]["reason"]


def test_recut_reuses_analysis_until_the_source_or_proxy_changes(flights, monkeypatch):
    calls = []
    original = H.moments.find

    def counted(file, count):
        calls.append(file)
        return original(file, count)

    monkeypatch.setattr(H.moments, "find", counted)
    H.suggest(["A.OSV"])
    edit = H.suggest(["./A.OSV"], target_seconds=4, aspect="9:16")
    assert len(calls) == 1 and edit["duration"] == 4
    Path("A.LRF").touch()
    H.suggest(["A.OSV"])
    Path("A.LRF").write_bytes(b"replacement")
    H.suggest(["A.OSV"])
    Path("A.OSV").write_bytes(b"new OSV")
    H.suggest(["A.OSV"])
    assert len(calls) == 4


@pytest.mark.parametrize("args", [dict(files=[]), dict(files=["a"] * 33), dict(target_seconds=float("nan")),
                                 dict(shot_seconds=0), dict(shot_seconds=float("inf")), dict(aspect="16:0"),
                                 dict(aspect="0.5:1"), dict(transition="zoom")])
def test_bad_inputs_fail_before_probing(args, monkeypatch):
    monkeypatch.setattr(H, "_analyse", lambda *_: pytest.fail("should not read footage"))
    with pytest.raises(ValueError):
        H.suggest(**{"files": ["a"], **args})


def test_ranges_are_exact_disjoint_and_within_recordings():
    rng = Random(43)
    for _ in range(250):
        flights = []
        for i in range(rng.randint(1, 6)):
            ms = rng.randint(1000, 19000)
            events = [event("turn", 0, ms / 1000, rng.random())] if rng.random() < 0.7 else []
            flights.append(H.Flight(str(i), ms, events, []))
        target = rng.randint(1000, 90000)
        takes = H._select(flights, target, rng.randint(2000, 20000))
        assert sum(c.end - c.start for c in takes) == min(target, sum(f.duration for f in flights))
        assert all(0 <= c.start < c.end <= flights[c.source].duration for c in takes)
        assert all(a.source < b.source or (a.source == b.source and a.end <= b.start)
                   for a, b in zip(takes, takes[1:]))
