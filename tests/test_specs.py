import pytest
from pydantic import ValidationError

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
