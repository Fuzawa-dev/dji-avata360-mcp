"""A shaped barrel roll should cross DJI's ±180° boundary without changing speed or heading."""
from types import SimpleNamespace

import numpy as np
import pytest

from dji360 import camera, media, projection as P, shots
from dji360.curves import MotionCurve
from dji360.specs import Clip, sequence


DEFAULT = MotionCurve()
EARLY = MotionCurve(x1=0, x2=0, y1=1, y2=1)
LATE = MotionCurve(x1=1, x2=1, y1=0, y2=0)


def path(length, *, yaw=0., rate=0., pitch=-15., bank=0., fov=72., dist=.6):
    return [P.Keyframe(t, P.View(yaw + rate * t, pitch, bank, fov, dist), P.LINEAR) for t in (0., length)]


@pytest.mark.parametrize("curve", [DEFAULT, EARLY, LATE])
@pytest.mark.parametrize("sign", [1, -1])
def test_roll_speed_matches_at_the_cut_despite_opposing_banks(curve, sign):
    length, d = 3.10543, 1.137
    a = path(length, rate=9 * sign, bank=-25 * sign)
    b = path(4., rate=7 * sign, bank=13 * sign)
    # Changing the automated shot's tilt inside the transition must not introduce a backspin.
    a[-1].view.roll = 22 * sign
    b[0].view.roll = -20 * sign
    left, right = shots.join(a, length, b, 4., "roll", d, curve=curve)
    assert left[-1].t == length and right[0].t == 0.
    assert left[-1].view.roll == 180 * sign and right[0].view.roll == -180 * sign
    angles = [P.view_at(left, t).roll for t in np.linspace(length - d, length, 121)]
    angles.extend(P.view_at(right, t).roll for t in np.linspace(0, d, 121)[1:])
    speed = np.diff(np.unwrap(angles, period=360)) * sign * 120 / d
    assert speed.min() >= 0 and speed.max() < 345 / d
    assert speed[119] == pytest.approx(speed[120], rel=.0001)
    assert max(speed[0], speed[-1]) < 10 / d
    assert speed[20] < speed[60] < speed[119] and speed[120] > speed[180] > speed[220]


def test_curve_controls_timing_even_for_vertical_handles():
    keys = path(3.)
    values = []
    for curve in (EARLY, DEFAULT, LATE):
        left, _ = shots.join(keys, 3., keys, 3., "roll", 1., curve=curve)
        values.append(P.view_at(left, 2.5).roll)
    assert values[0] > values[1] > values[2]
    assert values[0] - values[2] > 15


def test_portrait_automatic_split_keeps_a_single_continuous_take(monkeypatch):
    monkeypatch.setattr(media, "require_osv", lambda _: SimpleNamespace(duration=100))
    clip = Clip(file="test.OSV", in_=37.25, out=44.25, smooth=True,
                keyframes=[{"t": t, "yaw": t * 6, "pitch": -15, "fov": 79} for t in (0., 3.5, 7.)])
    edit = camera.plan([clip], "9:16", "freestyle", .8, True, curve=DEFAULT,
                       selections=[{"type": "turn", "peak": 41.25, "strength": .8}], match_peaks=True)
    cuts = [Clip.model_validate(c) for c in edit["clips"]]
    assert len(cuts) == 2 and cuts[0].out == cuts[1].in_ == 41.25
    assert cuts[0].motion_curve == DEFAULT and cuts[0].has_auto_roll
    (left, right), notes = sequence(cuts, "9:16")
    assert not notes
    end, start = left.keyframes[-1].view, right.keyframes[0].view
    assert abs(end.roll) == 180 and end.roll == -start.roll
    for field in ("yaw", "pitch", "fov", "distortion"):
        assert getattr(end, field) == pytest.approx(getattr(start, field))
    angles = [P.view_at(s.keyframes, t).roll for s in (left, right) for t in np.linspace(0, s.clip.length, 121)]
    assert abs(np.unwrap(angles, period=360)[-1] - angles[0]) == pytest.approx(360)


@pytest.mark.parametrize("width,height", [(1080, 1920), (1920, 1080)])
def test_single_take_follows_a_small_loop_without_losing_the_centre(width, height):
    keys = path(3., pitch=-15., fov=76.)
    left, right = shots.join(keys, 3., keys, 3., "roll", 1., curve=DEFAULT)
    entry = [P.view_at(left, t) for t in np.linspace(2, 3, 61)]
    exit_ = [P.view_at(right, t) for t in np.linspace(0, 1, 61)]
    assert min(v.yaw for v in entry) < -3 and max(v.yaw for v in exit_) > 3
    assert min(v.pitch for v in entry) < -15.5 and entry[-1].pitch == pytest.approx(-10.)
    assert entry[-1].yaw == exit_[0].yaw == 0.
    assert entry[-1].pitch == pytest.approx(exit_[0].pitch)
    assert entry[-1].fov == exit_[0].fov == 79.
    for view in entry + exit_:
        assert 75.2 < view.fov <= 79.
        x, y = P.locate(view, 0, -15, width, height)
        assert abs(x / width - .5) < .1 and abs(y / height - .5) < .1


def test_different_lenses_match_the_horizon_without_swapping_heading_or_zoom():
    a = path(3., yaw=-172, pitch=-8, fov=64, dist=.6)
    b = path(3., yaw=157, pitch=-37, fov=91, dist=.2)
    left, right = shots.join(a, 3., b, 3., "roll", 1., curve=DEFAULT)
    l, r = left[-1].view, right[0].view
    assert (l.yaw, r.yaw) == (-172., 157.)
    assert (l.fov, r.fov) == (67., 94.)
    assert (l.distortion, r.distortion) == (.6, .2)
    assert P.locate(l, l.yaw, 0, 1080, 1920)[1] == pytest.approx(P.locate(r, r.yaw, 0, 1080, 1920)[1])


def test_untouched_linear_paths_include_exact_transition_edges_and_nearby_keys():
    length, d = 4.576587, 1.153421
    a, b = path(length, rate=12), path(length, rate=-10)
    a[1:1] = [P.Keyframe(t, P.View(yaw), P.LINEAR) for t, yaw in [(1.450001, 24.234567), (1.450002, 12.4)]]
    b[1:1] = [P.Keyframe(t, P.View(yaw), P.LINEAR) for t, yaw in [(d, 14.5), (d + .000001, 14.2)]]
    left, right = shots.join(a, length, b, length, "roll", d, curve=DEFAULT)
    for keys, joined, lo, hi in [(a, left, 0., length - d), (b, right, d, length)]:
        assert [k.t for k in joined] == sorted({k.t for k in joined})
        for k in keys:
            if lo <= k.t <= hi:
                assert P.view_at(joined, k.t) == k.view
        for t in np.linspace(lo, hi, 101):
            assert P.view_at(joined, t).as_dict() == P.view_at(keys, t).as_dict()
        assert P.view_at(joined, lo) == P.view_at(keys, lo)
        assert P.view_at(joined, hi) == P.view_at(keys, hi)


def test_manual_holds_and_easing_stay_intact_outside_the_roll():
    keys = [P.Keyframe(0, P.View(7), 0), P.Keyframe(.745, P.View(81), 3),
            P.Keyframe(2.86, P.View(26), 0), P.Keyframe(4., P.View(-20))]
    left, right = shots.join(keys, 4., keys, 4., "roll", 1., curve=DEFAULT)
    assert P.view_at(left, .744999).yaw == 7
    assert P.view_at(right, 3.999999).yaw == 26
    for t in np.linspace(0, 4, 121):
        if t <= 3:
            assert P.view_at(left, t) == P.view_at(keys, t)
        if t >= 1:
            assert P.view_at(right, t).yaw == pytest.approx(P.view_at(keys, t).yaw, abs=.025)


@pytest.mark.parametrize("kind", ["whip", "planet", "roll"])
def test_curves_are_opt_in_and_specific_to_roll(kind):
    keys = path(4.)
    classic = shots.join(keys, 4., keys, 4., kind)
    assert classic == shots.join(keys, 4., keys, 4., kind, curve=None)
    if kind == "roll":
        assert classic[0][-1].view.pitch == -15 and classic[0][-1].view.fov == 72
        assert classic != shots.join(keys, 4., keys, 4., kind, curve=DEFAULT)
        with pytest.raises(ValueError, match="needs clips"):
            shots.join(keys, 1., keys, 1., kind, curve=DEFAULT)
    else:
        assert classic == shots.join(keys, 4., keys, 4., kind, curve=DEFAULT)
