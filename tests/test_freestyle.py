"""Exercise the same nose framing and smoothed path used by an editable highlight."""
import copy

import numpy as np
import pytest

from dji360 import flightview, freestyle, projection as P, shots
from dji360.specs import Clip


@pytest.fixture
def nose(monkeypatch):
    def make(kind="turn", aspect="9:16", duration=4, rate=12):
        monkeypatch.setattr(flightview, "_headings", lambda file, t, notes: 170 + rate * t)
        return flightview.keyframes("x.OSV", 0, duration, kind, aspect)[0]
    return make


def test_zero_is_a_copy_and_the_source_can_be_reused(nose):
    keys = nose()
    original = copy.deepcopy(keys)
    off = freestyle.shape(keys, "turn", "freestyle", 0, "9:16")
    assert off == original and off[0] is not keys[0]
    fpv = freestyle.shape(keys, "turn", "fpv", 1, "9:16")
    full = freestyle.shape(keys, "turn", "freestyle", 1, "9:16")
    half = freestyle.shape(keys, "turn", "freestyle", 0.5, "9:16")
    assert keys == original
    assert 0 < fpv[2]["roll"] < full[2]["roll"]
    assert half[2]["roll"] == pytest.approx(full[2]["roll"] / 2, abs=0.001)
    assert keys[2]["fov"] < fpv[2]["fov"] < full[2]["fov"]


def test_lean_follows_each_turn_through_the_seam(nose):
    keys = nose()
    for key, heading in zip(keys, [170, -179, -168, -179, 170]):
        key["yaw"] = heading
    new = freestyle.shape(keys, "turn", "freestyle", 1, "9/16")
    assert new[0]["roll"] == new[2]["roll"] == new[-1]["roll"] == 0
    assert new[1]["roll"] > 0 > new[3]["roll"]
    path, _ = Clip(file="x.OSV", in_=0, out=4, keyframes=new, smooth=True).path()
    assert min(k.view.yaw for k in path) == 170 and max(k.view.yaw for k in path) == 192


def test_portrait_banks_less_and_frames_wider(nose):
    def apex(aspect):
        return freestyle.shape(nose(aspect=aspect), "turn", "freestyle", 1, aspect)[2]
    portrait, landscape = apex("9:16"), apex("16:9")
    assert 0 < portrait["roll"] < landscape["roll"]
    assert portrait["fov"] > landscape["fov"]


def test_straight_flight_uses_the_event_without_inventing_turns(nose):
    def move(kind):
        keys = freestyle.shape(nose(kind, duration=6, rate=0), kind, "freestyle", 1, "9:16")
        assert all(k["roll"] == 0 for k in keys)
        return keys
    dive, climb, push = move("dive"), move("climb"), move("cruise")
    assert dive[2]["pitch"] < dive[0]["pitch"] < dive[-1]["pitch"]
    assert dive[2]["fov"] > max(dive[0]["fov"], dive[-1]["fov"])
    assert np.all(np.diff([k["pitch"] for k in climb]) > 0)
    assert np.all(np.diff([k["fov"] for k in push]) < 0)
    fpv = freestyle.shape(nose("climb"), "climb", "fpv", 1, "9:16")
    assert np.all(np.diff([k["pitch"] for k in fpv]) < 0)
    assert move("unknown") == move("generic")


@pytest.mark.parametrize("aspect", ["9:16", "16:9"])
@pytest.mark.parametrize("style", ["fpv", "freestyle"])
def test_smoothed_moves_keep_the_nose_visible_and_limit_speed(nose, aspect, style):
    frame = shots.Frame.of(aspect)
    for duration in (1, 2.3, 4, 12):
        for kind in ("turn", "dive", "climb", "low_fast", "cruise", "hover", "generic"):
            keys = nose(kind, aspect, duration, rate=-70)
            new = freestyle.shape(keys, kind, style, 1, aspect)
            assert len(keys) == len(new)
            for old, k in zip(keys, new):
                assert all(old[f] == k[f] for f in ("t", "yaw", "distortion"))
            assert new[0]["roll"] == new[-1]["roll"] == 0
            path, _ = Clip(file="x.OSV", in_=0, out=duration, keyframes=new, smooth=True).path(aspect)
            dt = np.diff([k.t for k in path])
            for field, limit in zip(("yaw", "pitch", "roll", "fov"), (*frame.limits, 24)):
                rate = np.diff([getattr(k.view, field) for k in path]) / dt
                assert np.abs(rate).max() < limit + 0.1
            for k in path:
                assert P.locate(k.view, k.view.yaw, 0, round(720 * frame.ratio), 720) is not None


@pytest.mark.parametrize("strength", [-0.1, 1.01, float("nan"), float("inf")])
def test_rejects_bad_strength(nose, strength):
    with pytest.raises(ValueError, match="intensity"):
        freestyle.shape(nose(), "turn", "fpv", strength, "9:16")


def test_rejects_bad_arguments(nose):
    keys = nose()
    with pytest.raises(ValueError, match="style"):
        freestyle.shape(keys, "turn", "spin", 1, "9:16")
    with pytest.raises(ValueError, match="aspect"):
        freestyle.shape(keys, "turn", "fpv", 1, "9:0")
    for bad in ([], keys[:2], keys[::-1], [keys[0]] + keys, [{}] * 3,
                [dict(keys[0], yaw=float("nan"))] + keys[1:]):
        with pytest.raises(ValueError):
            freestyle.shape(bad, "turn", "fpv", 1, "9:16")
