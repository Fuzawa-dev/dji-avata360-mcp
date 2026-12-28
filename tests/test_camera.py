"""Camera edits are reversible using only the returned clips, including after JSON round trips."""
import json
from types import SimpleNamespace

import pytest

from dji360 import camera, media, server
from dji360.curves import MotionCurve
from dji360.specs import Clip, Keyframe
from dji360.workbench_engine import Engine


@pytest.fixture(autouse=True)
def synthetic_flight(monkeypatch):
    monkeypatch.setattr(media, "require_osv", lambda file: SimpleNamespace(duration=30, path=media.norm(file)))
    monkeypatch.setattr(camera, "_action", lambda _: "generic")

    def keys(file, start, end, kind, aspect):
        return [dict(t=t, yaw=t, pitch=-12, fov=60) for t in (0, (end - start) / 2, end - start)], []

    monkeypatch.setattr(camera.flightview, "keyframes", keys)


def reframe(clips, style="freestyle", intensity=0.85, enabled=True, *, curve=MotionCurve()):
    result = json.loads(server.auto_camera(clips, "9:16", style, intensity, enabled, curve=curve))
    return [Clip.model_validate(c) for c in result["clips"]]


@pytest.mark.parametrize("style", ["steady", "fpv", "freestyle"])
def test_locked_keys_win_over_new_keys_without_changing_the_input(style):
    first = Keyframe(t=0.005, yaw=77, locked=True)
    apex = Keyframe(t=3, yaw=-75, pitch=20, roll=23, fov=87.25, distortion=0.34, ease=0, locked=True)
    near = Keyframe(t=3.002, yaw=-75, locked=True)
    clip = Clip(file="A.OSV", in_=1, out=7, keyframes=[apex, first, near, {"t": 5, "yaw": 37}])
    original = clip.model_copy(deep=True)
    edited, = reframe([clip], style)
    assert clip == original
    locked = [k for k in edited.keyframes if k.locked]
    assert locked == [first, apex, near]
    assert all(abs(k.t - other.t) >= .01 for k in edited.keyframes if not k.locked for other in locked)
    if style != "freestyle":
        assert len(edited.keyframes) == 4
    assert edited.keyframes[-1].t == 6 and not edited.keyframes[-1].locked
    assert edited.transition == "cut"  # the locked midpoint is in the automatic roll's path
    assert reframe([edited], style) == [edited]


@pytest.mark.parametrize("curve,side,fast", [(None, .867, .8), (MotionCurve(), 1.053, 1.)])
@pytest.mark.parametrize("style,intensity,enabled", [
    ("steady", 1, True), ("fpv", 1, True), ("freestyle", 0.49, True), ("freestyle", 1, False),
])
def test_replanning_removes_only_automatic_rolls(style, intensity, enabled, curve, side, fast):
    clips = [Clip(file="A.OSV", in_=0, out=6, transition_seconds=0.42),
             Clip(file="B.OSV", in_=2, out=8)]
    rolled = reframe(clips, curve=curve)
    assert rolled[0].has_auto_roll and rolled[0].transition_seconds == side
    assert all(clip.motion_curve == curve for clip in rolled)
    assert reframe(rolled, curve=curve) == rolled
    assert reframe(rolled, intensity=1, curve=curve)[0].transition_seconds == fast
    restored = reframe(rolled, style, intensity, enabled)
    assert restored == reframe(clips, style, intensity, enabled)
    assert not restored[0].auto_roll and restored[0].transition_seconds == 0.42
    assert rolled[0].has_auto_roll
    # A hand-authored roll with the exact same timings has no provenance.
    manual = [rolled[0].model_copy(update={"auto_roll": None}), rolled[1]]
    assert reframe(manual, style, intensity, enabled)[0].transition == "roll"


def test_replanning_uses_another_cut_when_a_roll_would_cover_a_lock():
    a = Clip(file="A.OSV", in_=0, out=6, keyframes=[{"t": 5.9, "locked": True}])
    b = Clip(file="B.OSV", in_=0, out=6)
    c = Clip(file="C.OSV", in_=0, out=6)
    edit = reframe([a, b, c])
    assert [clip.has_auto_roll for clip in edit] == [False, True, False]


def test_single_take_round_trip_keeps_timing_and_locked_keys_in_both_halves():
    first = Keyframe(t=1.1234567, yaw=53, pitch=3, ease=4, locked=True)
    last = Keyframe(t=5.25, fov=127, roll=-14, distortion=0.2, ease=2, locked=True)
    clip = Clip(file="A.OSV", in_=0.7, out=6.8, dlogm_lut=False, stabilize=False, horizon_correct=False,
                keyframes=[first, last])
    rolled = reframe([clip])
    left, right = rolled
    assert left.auto_split and left.auto_split == right.auto_split
    assert left.out == right.in_
    assert [k for k in left.keyframes if k.locked] == [first]
    assert [k for k in right.keyframes if k.locked] == [last.model_copy(update={"t": 2.2})]
    assert reframe(rolled) == rolled
    # Workbench JSON includes all defaults. A newly locked key on the second half must come along.
    saved = [Clip.model_validate_json(c.model_dump_json(by_alias=True)) for c in rolled]
    saved[1].keyframes[0].locked = True
    restored, = reframe(saved, enabled=False)
    mid = saved[1].keyframes[0].model_copy(update={"t": 3.05})
    assert [k for k in restored.keyframes if k.locked] == [first, mid, last]
    assert (restored.file, restored.in_, restored.out) == (clip.file, clip.in_, clip.out)
    assert not (restored.stabilize or restored.horizon_correct or restored.dlogm_lut)
    assert restored.transition == "cut" and not (restored.auto_roll or restored.auto_split)
    assert reframe([restored], enabled=False) == [restored]


@pytest.mark.parametrize("change", [
    {"file": "B.OSV"}, {"out": 8}, {"stabilize": False}, {"horizon_correct": False},
    {"dlogm_lut": True}, {"smooth": True}, {"auto_split": None}, {"transition": "whip"},
])
def test_edited_or_unpaired_takes_are_never_merged(change):
    a, b = reframe([Clip(file="A.OSV", in_=0, out=6)])
    b = b.model_copy(update=change)
    left, right = reframe([a, b], "steady")
    assert left.transition == "cut" and not (left.auto_roll or left.auto_split or right.auto_split)
    assert (right.file, right.in_, right.out, right.transition) == (b.file, b.in_, b.out, b.transition)
    assert (right.stabilize, right.horizon_correct, right.dlogm_lut) == (b.stabilize, b.horizon_correct, b.dlogm_lut)


@pytest.mark.parametrize("change", [{"transition": "whip"}, {"transition_seconds": 1.1}, {"auto_roll": None}])
def test_edited_transition_survives_even_with_stale_metadata(change):
    a, b = reframe([Clip(file="A.OSV", in_=0, out=6)])
    a = a.model_copy(update=change)
    left, right = reframe([a, b], "steady")
    assert (left.transition, left.transition_seconds) == (a.transition, a.transition_seconds)
    assert not (left.auto_roll or left.auto_split or right.auto_split)


def test_conflicting_seam_locks_are_not_dropped():
    a, b = reframe([Clip(file="A.OSV", in_=0, out=6)])
    a.keyframes[-1].locked = b.keyframes[0].locked = True
    b.keyframes[0].yaw = 42
    left, right = reframe([a, b], "steady")
    assert left.keyframes[-1] == a.keyframes[-1]
    assert right.keyframes[0] == b.keyframes[0]


@pytest.mark.parametrize("log", ["moves", "selections"])
def test_legacy_auto_roll_requires_consistent_evidence(log):
    a = Clip(file="A.OSV", in_=0, out=4, transition="roll", transition_seconds=0.867)
    b = Clip(file="B.OSV", in_=1, out=5)
    moves = [{"clip": 1, "at": 0, "roll_at": 4}, {"clip": 2, "at": 4}]
    data = {"style": "freestyle", "intensity": 0.85, log: moves}
    for change in ({log: None}, {log: [{"clip": 1, "at": 0}, moves[1]]}, {log: [None, moves[1]]},
                   {log: [dict(moves[0], roll_at=5), moves[1]]}, {"style": "steady"}, {"intensity": 1}):
        camera.mark_legacy_roll([a, b], {**data, **change})
        assert not a.has_auto_roll
    camera.mark_legacy_roll([a, b], data)
    assert a.has_auto_roll
    assert reframe([a, b], enabled=False)[0].transition == "cut"


def test_tracking_backup_is_validated_and_inactive_during_follow():
    saved = Keyframe(t=1, yaw=23, locked=True)
    tracked = Clip(file="A.OSV", in_=0, out=6, tracking_backup=[saved], follow={"sightings": [
        {"t": 1, "yaw": 10, "pitch": 0}, {"t": 5, "yaw": 0, "pitch": 10}]})
    assert reframe([tracked]) == [tracked]
    with pytest.raises(ValueError, match="same t"):
        Clip(file="A.OSV", in_=0, out=6, tracking_backup=[saved, saved])
    with pytest.raises(ValueError, match="after the end"):
        Clip(file="A.OSV", in_=0, out=0.5, tracking_backup=[saved])
    clip = Clip(file="A.OSV", in_=0, out=6, keyframes=[saved])
    path, _ = clip.path()
    assert vars(path[0]).keys() == {"t", "view", "ease"}
    assert path[0].view.as_dict().keys() == {"yaw", "pitch", "roll", "fov", "distortion"}


def test_workbench_save_reload_and_undo_with_private_source_ids(tmp_path):
    engine = Engine(tmp_path)
    engine.footage.mkdir()
    source = engine.footage / "test.OSV"
    source.touch()
    key, = engine._scan()
    clip = {"file": key, "in": 0.5, "out": 6.5, "keyframes": [{"t": 5.1, "yaw": 52, "locked": True}]}
    edit = engine.run("camera", {"clips": [clip], "camera_style": "freestyle"}, print)
    assert len(edit["clips"]) == 2 and edit["clips"][0]["auto_roll"]
    assert all(c["file"] == key and c["auto_split"] for c in edit["clips"])
    assert source.name not in json.dumps(edit["clips"])
    saved = engine.run("save", {"name": "roll", "clips": edit["clips"]}, print)
    reopened = Engine(tmp_path).load(saved["id"])
    assert reopened["clips"] == edit["clips"]
    again = engine.run("camera", {"clips": reopened["clips"], "camera_style": "freestyle"}, print)
    assert again["clips"] == edit["clips"]
    restored = engine.run("camera", {"clips": again["clips"], "auto_roll": False}, print)
    take, = restored["clips"]
    assert (take["file"], take["in"], take["out"], take["transition"]) == (key, 0.5, 6.5, "cut")
    assert [(k["t"], k["yaw"]) for k in take["keyframes"] if k["locked"]] == [(5.1, 52)]
