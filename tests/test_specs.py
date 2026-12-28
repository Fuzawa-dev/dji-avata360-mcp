import pytest
from pydantic import ValidationError

from dji360 import projection as P
from dji360.specs import Clip, Follow, Keyframe


def clip(**kw):
    return Clip.model_validate({"file": "x.OSV", "in": 10, "out": 20, **kw})


def test_out_must_follow_in():
    with pytest.raises(ValidationError, match="later"):
        clip(out=5)


def test_keyframes_or_follow_not_both():
    with pytest.raises(ValidationError, match="either"):
        clip(keyframes=[{"t": 0}], follow={"sightings": [{"t": 1, "yaw": 0, "pitch": 0}] * 2})


def test_keyframe_times_are_checked():
    with pytest.raises(ValidationError, match="same t"):
        clip(keyframes=[{"t": 1}, {"t": 1}])
    with pytest.raises(ValidationError, match="after the end"):
        clip(keyframes=[{"t": 30}])


def test_limits():
    with pytest.raises(ValidationError):
        Keyframe(t=0, fov=175)
    Keyframe(t=0, fov=170)
    with pytest.raises(ValidationError):
        Follow.model_validate({"sightings": [{"t": 1, "yaw": 0, "pitch": 0}] * 2, "style": "spiral"})
    with pytest.raises(ValidationError):
        clip(transition="dissolve")
    with pytest.raises(ValidationError):
        Keyframe(t=0, extra=1)  # unknown fields are refused


def test_defaults_keep_old_requests_working():
    f = Follow.model_validate({"sightings": [{"t": 1, "yaw": 0, "pitch": 0}] * 2})
    assert f.style == "center" and f.bank == 0 and f.look_back
    assert clip().transition == "cut"
    assert clip().length == 10


def test_smooth_path_passes_through_an_off_grid_locked_turn():
    take = clip(out=11, smooth=True, keyframes=[
        {"t": 0}, {"t": 0.45, "yaw": 95, "locked": True}, {"t": 0.5}, {"t": 1},
    ])
    path, _ = take.path()
    assert P.view_at(path, 0.45).yaw == 95
    assert P.view_at(path, 0.5).yaw == 0
    take.keyframes[1].locked = False
    assert take.path()[0] == path  # Toggling protection alone keeps existing previews valid.


def test_smooth_path_preserves_close_locked_samples_and_full_precision():
    a = Keyframe(t=0.499998, yaw=11.123456, pitch=-5.765432, roll=8.123456,
                 fov=72.654321, distortion=0.333333, locked=True)
    b = Keyframe(t=0.500001, yaw=23.123456, locked=True)
    c = Keyframe(t=0.500002, yaw=23.123456, locked=True)
    take = clip(out=11, smooth=True, keyframes=[{"t": 1}, b, {"t": 0}, c, a])
    path, _ = take.path()
    times = [k.t for k in path]
    assert times == sorted(set(times))
    assert 0.5 not in times  # No redundant rounded grid point between the originals.
    for key in (a, b, c):
        assert key.t in times
        assert P.view_at(path, key.t) == key.view()


def test_smooth_path_simplifies_flat_runs_between_authored_keys():
    keys = [Keyframe(t=t, yaw=27, locked=True) for t in (0, 2.450001, 2.450002, 10)]
    path, _ = clip(smooth=True, keyframes=keys).path()
    assert [k.t for k in path] == [k.t for k in keys]
