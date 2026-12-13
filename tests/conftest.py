"""Shared fakes: a flight path and an attitude record, so that nothing needs real footage."""
import math

import numpy as np
import pytest


class FakeFlight:
    """Flight path in metres north, east, up, sampled at 10 Hz like telemetry.FlightPath."""

    def __init__(self, t: np.ndarray, pos: np.ndarray, compass: float | None = None):
        self.t, self.pos, self._compass = t, pos, compass

    def at(self, t) -> np.ndarray:
        t = np.atleast_1d(t)
        return np.column_stack([np.interp(t, self.t, self.pos[:, i]) for i in range(3)])

    def compass_offset(self):
        return self._compass


class FakeAttitude:
    def __init__(self, ref_heading: float = 0.0):
        self.ref_heading = ref_heading


def straight_pass(speed=10.0, miss=50.0, height=20.0, length=40.0) -> FakeFlight:
    """Fly north at `speed`, passing a subject at the origin `miss` metres to the west, halfway through."""
    t = np.arange(0, length + 1e-9, 0.1)
    north = (t - length / 2) * speed
    pos = np.column_stack([north, np.full_like(t, miss), np.full_like(t, height)])
    return FakeFlight(t, pos)


def dji_yaw(subject_ne, pos, ref=0.0, psi=0.0):
    """The yaw at which a subject shows up, the same convention as follow._bearing."""
    return ref + psi - np.degrees(np.arctan2(subject_ne[1] - pos[:, 1], subject_ne[0] - pos[:, 0]))


@pytest.fixture
def rng():
    return np.random.default_rng(7)


def wrap(a):
    return (np.asarray(a) + 180) % 360 - 180


def angle_between(y1, p1, y2, p2):
    a = np.radians([y1, p1]); b = np.radians([y2, p2])
    va = [math.cos(a[1]) * math.sin(a[0]), math.sin(a[1]), math.cos(a[1]) * math.cos(a[0])]
    vb = [math.cos(b[1]) * math.sin(b[0]), math.sin(b[1]), math.cos(b[1]) * math.cos(b[0])]
    return math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(va, vb))))))
