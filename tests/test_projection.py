import math

import numpy as np
import pytest

from dji360 import projection as P


@pytest.mark.parametrize("view", [P.View(0, 0, 0, 60, 1), P.View(35, -20, 10, 90, 0.5), P.View(-150, 60, -30, 40, 0),
                                  P.View(120, -90, 0, 130, 1)])
def test_locate_is_the_inverse_of_the_render_maps(view):
    w, h = 320, 180
    mx, my = P.view_maps(view, w, h, 3600, 1800)
    for u, v in ((40, 30), (160, 90), (300, 170)):
        lon = (mx[v, u] + 0.5) / 3600 * 360 - 180  # degrees, + = right
        lat = 90 - (my[v, u] + 0.5) / 1800 * 180
        at = P.locate(view, -lon, lat, w, h)
        assert at is not None
        assert abs(at[0] - (u + 0.5)) < 0.6 and abs(at[1] - (v + 0.5)) < 0.6


def test_locate_outside_the_frame_is_none():
    assert P.locate(P.View(0, 0, 0, 60, 0), 180, 0, 320, 180) is None


def test_theta_solves_the_projection():
    for d in (0.0, 0.5, 1.0):
        t = np.radians(np.linspace(0, 80, 9))
        r = np.sin(t) / (np.cos(t) + d)
        assert np.allclose(P._theta(r, d), t, atol=1e-9)


def test_horizontal_angle_of_a_rectilinear_view():
    # distortion 0: plain tangent geometry
    want = 2 * math.degrees(math.atan(math.tan(math.radians(30)) * 16 / 9))
    assert P.horizontal_angle(60, 0, 16 / 9) == pytest.approx(want)


def test_view_at_holds_and_interpolates():
    ks = [P.Keyframe(0, P.View(0, 0, 0, 60, 1), P.LINEAR), P.Keyframe(2, P.View(40, 10, 0, 80, 1), 0)]
    mid = P.view_at(ks, 1)
    assert mid.yaw == pytest.approx(20) and mid.pitch == pytest.approx(5) and mid.fov == pytest.approx(70)
    assert P.view_at(ks, 5).yaw == pytest.approx(40)  # after the last keyframe
    assert P.view_at(ks, -1).yaw == pytest.approx(0)


def test_linear_keyframes_reproduce_the_path():
    t = np.linspace(0, 10, 101)
    yaw = 30 * np.sin(t / 3)
    ks = P.linear_keyframes(t, yaw, np.zeros_like(t), np.zeros_like(t), np.full_like(t, 60), np.ones_like(t))
    assert len(ks) < len(t)
    back = np.array([P.view_at(ks, x).yaw for x in t])
    assert np.abs(back - yaw).max() < 0.06


def test_anchor_replaces_a_sample_that_rounds_to_the_same_time():
    # Python's timestamp rounding and NumPy's nearest-even rounding disagree at 0.10005.
    anchor = P.Keyframe(0.1001, P.View(yaw=-30))
    path = P.linear_keyframes([0, 0.10005, 1], [0, 90, 0], [0] * 3, [0] * 3, [60] * 3, [1] * 3,
                              anchors=[anchor])
    assert [k.t for k in path] == [0, anchor.t, 1]
    assert P.view_at(path, anchor.t) == anchor.view


def test_glide_does_not_overshoot():
    x = np.array([0.0, 1, 2, 3])
    y = np.array([0.0, 10, 10, 30])
    out = P.glide(x, y, np.linspace(0, 3, 301))
    assert out.min() >= -1e-9 and out.max() <= 30 + 1e-9
    assert np.all(np.diff(out) >= -1e-9)  # monotone data stays monotone
