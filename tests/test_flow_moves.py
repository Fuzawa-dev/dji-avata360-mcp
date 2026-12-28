"""Curved freestyle moves are editable camera samples, independent of playback time."""
from copy import deepcopy

import numpy as np
import pytest

from dji360 import flightview, freestyle, projection as P, shots
from dji360.curves import MotionCurve
from dji360.specs import Clip, Keyframe


@pytest.fixture
def nose(monkeypatch):
    def make(length=4, rate=10, aspect="9:16", kind="turn"):
        monkeypatch.setattr(flightview, "_headings", lambda file, t, notes: 170 + rate * t)
        return flightview.keyframes("x.OSV", 0, length, kind, aspect)[0]
    return make


def flow(keys, preset="carve", peak=None, curve=MotionCurve(), aspect="9:16", intensity=0.85):
    return freestyle.shape(keys, "turn", "freestyle", intensity, aspect, preset=preset, peak=peak, curve=curve)


@pytest.mark.parametrize("style,intensity", [("fpv", 0.85), ("freestyle", 0.0)])
def test_curves_only_change_active_freestyle(nose, style, intensity):
    keys = nose()
    args = (keys, "turn", style, intensity, "9:16")
    assert freestyle.shape(*args, peak=1.8, curve=MotionCurve()) == freestyle.shape(*args, peak=1.8)
    assert flow(keys, preset="auto", curve=None) == freestyle.shape(keys, "turn", "freestyle", 0.85, "9:16")


def test_the_bank_leads_pitch_and_the_lens_follows(nose):
    keys = nose()
    original = deepcopy(keys)
    # The same turn crosses the ±180 seam in wrapped Studio readouts.
    for k in keys:
        k["yaw"] = (k["yaw"] + 180) % 360 - 180
    copy = deepcopy(keys)
    move = flow(keys, peak=2)
    assert keys == copy and move == flow(original, peak=2)
    assert 9 <= len(move) <= 15 and all(Keyframe.model_validate(k) for k in move)
    assert move[0]["t"] == 0 and move[-1]["t"] == 4
    assert move[0]["roll"] == move[-1]["roll"] == 0
    assert min(k["roll"] for k in move) == 0 and max(k["roll"] for k in move) > 8
    assert all(k["distortion"] == 0.6 and not k.get("locked") for k in move)
    bank = max(move, key=lambda k: k["roll"])
    pitch = min(move, key=lambda k: k["pitch"])
    lens = max(move, key=lambda k: k["fov"])
    assert bank["t"] < pitch["t"] == 2 < lens["t"]
    # The nose is 180 degrees at 1 s and 200 degrees at 3 s. Look into
    # the corner on entry, trail it on exit, recover by the final cut.
    assert np.all(np.diff([k["yaw"] for k in move]) > 0)
    assert move[3]["yaw"] > 181 and move[9]["yaw"] < 199.5
    assert move[0]["yaw"] == 170 and move[-1]["yaw"] == 210
    assert move[-2]["roll"] > 0


def test_controls_change_timing_with_and_without_a_measured_apex(nose):
    keys = nose(8)
    early = MotionCurve(x1=0.05, y1=0.6, x2=0.4, y2=0.95)
    late = MotionCurve(x1=0.6, y1=0.05, x2=0.95, y2=0.4)
    first, last = [flow(keys, curve=c) for c in (early, late)]
    assert min(first, key=lambda k: k["pitch"])["t"] < 4 < min(last, key=lambda k: k["pitch"])["t"]
    peak = 3.2173
    first, last = [flow(keys, curve=c, peak=peak) for c in (early, late)]
    assert [k["t"] for k in first] == [k["t"] for k in last]
    assert min(first, key=lambda k: k["pitch"])["t"] == min(last, key=lambda k: k["pitch"])["t"] == peak
    assert abs(first[2]["pitch"] - last[2]["pitch"]) > 3
    assert abs(first[-3]["fov"] - last[-3]["fov"]) > 2


def test_distinct_presets_keep_the_turn_direction_and_straight_flight_stays_level(nose):
    keys = nose(8, rate=-11)
    auto, carve, dive, reveal, rush = [flow(keys, preset=p, intensity=1) for p in freestyle.PRESETS]
    assert min(k["roll"] for k in carve) < min(k["roll"] for k in auto) < 0
    assert min(k["pitch"] for k in dive) < -48 and dive[-1]["pitch"] > dive[0]["pitch"]
    assert all(a["pitch"] < b["pitch"] for a, b in zip(reveal, reveal[1:]))
    assert max(k["fov"] for k in rush) > max(k["fov"] for k in carve) + 8
    for preset in freestyle.PRESETS:
        straight = flow(nose(rate=0), preset=preset)
        assert all(k["yaw"] == 170 and k["roll"] == 0 for k in straight)


def test_curved_move_reverses_bank_with_the_recorded_turn(nose):
    keys = nose(8)
    for k, yaw in zip(keys, [165, 175, -172, -163, -172, 175, 165], strict=True):
        k["yaw"] = yaw
    move = flow(keys)
    assert max(k["roll"] for k in move[:6]) > 4
    assert min(k["roll"] for k in move[7:]) < -3
    assert max(abs(b["yaw"] - a["yaw"]) for a, b in zip(move, move[1:])) < 20


@pytest.mark.parametrize("aspect", ["16:9", "9:16"])
@pytest.mark.parametrize("curve", [
    MotionCurve(), MotionCurve(x1=0, y1=0, x2=1, y2=1),
    MotionCurve(x1=0, y1=1, x2=0, y2=1), MotionCurve(x1=1, y1=0, x2=1, y2=0),
])
def test_curved_paths_obey_rendered_rate_limits_on_short_and_off_centre_shots(nose, aspect, curve):
    frame = shots.Frame.of(aspect)
    for length, peak in [(0.1, 0.0001), (1.2, 1.199), (4.0, 1.3), (7.6, 5.9), (12, 6)]:
        keys = nose(length, rate=70, aspect=aspect)
        for preset in freestyle.PRESETS:
            move = flow(keys, peak=peak, preset=preset, aspect=aspect, curve=curve, intensity=1)
            t = np.array([k["t"] for k in move])
            assert t[0] == 0 and t[-1] == length and np.min(np.diff(t)) >= 0.015
            if 0.75 <= peak <= length - 0.75:
                assert peak in t
            assert len(move) <= 15 and move[0]["roll"] == move[-1]["roll"] == 0
            clip = Clip(file="x.OSV", in_=0, out=length, keyframes=move, smooth=True)
            path, _ = clip.path(aspect)
            dt = np.diff([k.t for k in path])
            for field, limit in zip(("yaw", "pitch", "roll", "fov"), (*frame.limits, 24)):
                rate = np.diff([getattr(k.view, field) for k in path]) / dt
                assert np.abs(rate).max() < limit + 0.1, (length, peak, preset, field)
            for k in move:
                assert P.view_at(path, k["t"]).roll == k["roll"]


def test_banking_and_tilt_remain_adjustable_after_serialization(nose):
    move = flow(nose(6), peak=2.567891)
    clip = Clip(file="x.OSV", in_=1, out=7, keyframes=move, smooth=True)
    saved = Clip.model_validate_json(clip.model_dump_json(by_alias=True))
    apex = next(k for k in saved.keyframes if k.t == 2.567891)
    apex.pitch, apex.roll, apex.locked = -31.5, -4.0, True
    path, _ = saved.path()
    rendered = P.view_at(path, apex.t)
    assert rendered.pitch == -31.5 and rendered.roll == -4.0
