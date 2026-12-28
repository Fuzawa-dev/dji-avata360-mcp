"""Time on the graph is X(t), independent of recording time and frame rate."""
import numpy as np
import pytest
from pydantic import ValidationError

from dji360.curves import MotionCurve, progress


@pytest.mark.parametrize("handles", [
    {}, {"x1": 0, "x2": 0, "y1": 1, "y2": 1}, {"x1": 1, "x2": 1, "y1": 0, "y2": 0},
    {"x1": .54, "y1": .02, "x2": .88, "y2": .42}, {"x1": .12, "y1": .58, "x2": .46, "y2": .98},
])
def test_progress_inverts_time_even_with_vertical_handles(handles):
    c = MotionCurve(**handles)
    u = np.linspace(0, 1, 201)
    basis = np.stack((3 * (1 - u) ** 2 * u, 3 * (1 - u) * u ** 2, u ** 3), axis=1)
    x, y = (basis @ [c.x1, c.x2, 1], basis @ [c.y1, c.y2, 1])
    actual = progress(x, c)
    np.testing.assert_allclose(actual, y, atol=1e-8)
    assert np.all(np.diff(actual) >= 0)
    np.testing.assert_array_equal(progress([-1, 0, 1, 2], c), [0, 0, 1, 1])


def test_timing_identity_and_symmetric_default():
    t = np.linspace(0, 1, 41)
    np.testing.assert_array_equal(progress(t, MotionCurve(x1=0, y1=0, x2=.23, y2=.23)), t)
    p = progress(t, MotionCurve())
    np.testing.assert_allclose(p, 1 - p[::-1], atol=1e-8)
    assert p[10] < .25 and p[30] > .75


@pytest.mark.parametrize("invalid", [
    {"x1": -.01}, {"y2": 1.1}, {"y1": True}, {"x2": "0.8"}, {"x1": float("nan")},
    {"y1": .98}, {"x1": .7, "x2": .6}, {"bad": 0},
])
def test_handle_constraints(invalid):
    with pytest.raises(ValidationError):
        MotionCurve(**invalid)
