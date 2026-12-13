import numpy as np
import pytest

from dji360 import projection as P, shots


@pytest.mark.parametrize("fov,dist,ratio", [(60, 1.0, 16 / 9), (60, 0.0, 9 / 16), (90, 0.5, 16 / 9), (40, 1.0, 1.0)])
@pytest.mark.parametrize("frac", [0.1, 0.3, 0.6])
def test_off_centre_lands_where_it_says(fov, dist, ratio, frac):
    h = 400
    w = int(round(h * ratio))
    angle = float(shots.off_centre(frac, fov, w / h, dist))
    at = P.locate(P.View(0, 0, 0, fov, dist), -angle, 0, w, h)  # negative yaw = to the right
    assert at is not None
    assert (at[0] - w / 2) / (w / 2) == pytest.approx(frac, abs=0.01)


def test_frame_limits_are_stricter_for_portrait():
    land, port = shots.Frame.of("16:9"), shots.Frame.of("9:16")
    assert port.portrait and not land.portrait
    assert port.limits[0] < land.limits[0] and port.lead() < land.lead()


def test_within_stays_inside_the_band_and_smooths():
    t = np.linspace(0, 10, 101)
    target = np.where(t < 5, 0.0, 20.0)  # a jump
    out = shots._within(target, np.full_like(t, 4.0), 0.1)
    assert np.all(np.abs(out - target) <= 4.0 + 1e-9)
    assert np.abs(np.diff(out)).max() < 20


def path(yaw_rate=10.0, length=4.0, roll=0.0):
    t = np.linspace(0, length, 41)
    return P.linear_keyframes(t, yaw_rate * t, np.zeros_like(t), np.full_like(t, roll), np.full_like(t, 60),
                              np.ones_like(t))


def speed(ks, at, dt=1 / 60, field="yaw"):
    a, b = P.view_at(ks, at - dt / 2), P.view_at(ks, at + dt / 2)
    return (getattr(b, field) - getattr(a, field)) / dt


def test_whip_carries_the_same_speed_across_the_cut():
    a, b = shots.join(path(10), 4.0, path(0), 4.0, "whip")
    out_speed = speed(a, 4.0 - 1 / 60)
    in_speed = speed(b, 1 / 60)
    assert out_speed > 150 and in_speed > 150  # same direction as the turn before the cut
    assert out_speed == pytest.approx(in_speed, rel=0.15)
    # well before the cut nothing changes
    assert P.view_at(a, 2.0).yaw == pytest.approx(20, abs=0.1)
    assert P.view_at(b, 2.0).yaw == pytest.approx(0, abs=0.1)


def test_whip_follows_a_turn_to_the_right():
    a, b = shots.join(path(-10), 4.0, path(0), 4.0, "whip")
    assert speed(a, 4.0 - 1 / 60) < -150 and speed(b, 1 / 60) < -150


def test_planet_meets_at_the_tiny_planet_pose():
    a, b = shots.join(path(10), 4.0, path(0), 4.0, "planet")
    end, start = P.view_at(a, 4.0), P.view_at(b, 0.0)
    for v in (end, start):
        assert v.pitch == pytest.approx(-90, abs=0.5) and v.fov == pytest.approx(130, abs=0.5)
        assert v.distortion == pytest.approx(1)


def test_roll_is_upside_down_on_both_sides_and_keeps_turning():
    a, b = shots.join(path(10, roll=5), 4.0, path(0), 4.0, "roll")
    assert abs(P.view_at(a, 4.0).roll) == pytest.approx(180, abs=0.5)
    assert abs(P.view_at(b, 0.0).roll) == pytest.approx(180, abs=0.5)
    assert np.sign(speed(a, 4.0 - 1 / 60, field="roll")) == np.sign(speed(b, 1 / 60, field="roll"))
    assert P.view_at(b, 4.0).roll == pytest.approx(0, abs=0.1)


def test_transition_needs_room():
    with pytest.raises(ValueError, match="needs clips"):
        shots.join(path(), 1.0, path(), 4.0, "planet")
    with pytest.raises(ValueError):
        shots.join(path(), 4.0, path(), 4.0, "spin")


def test_comfort_warns_only_above_the_limit():
    t = np.linspace(0, 4, 41)
    warnings = []
    calm = shots.comfort(t, 10 * t, 0 * t, 0 * t, shots.Frame.of("16:9"), warnings)
    assert calm["max_yaw_deg_per_s"] == pytest.approx(10, abs=0.1) and not warnings
    shots.comfort(t, 30 * t, 0 * t, 0 * t, shots.Frame.of("9:16"), warnings)
    assert len(warnings) == 1 and "vertical" in warnings[0]
