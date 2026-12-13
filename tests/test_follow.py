import numpy as np
import pytest

from conftest import dji_yaw, straight_pass, wrap
from dji360 import follow


def sightings(flight, subject, times, psi=0.0, noise=0.0, rng=None):
    pos = flight.at(np.array(times))
    yaw = dji_yaw(subject, pos, psi=psi)
    if noise:
        yaw = yaw + rng.normal(0, noise, len(yaw))
    pitch = np.degrees(np.arctan2(0 - pos[:, 2], np.hypot(subject[0] - pos[:, 0], subject[1] - pos[:, 1])))
    return [follow.Sighting(float(t), float(y), float(p)) for t, y, p in zip(times, yaw, pitch)]


@pytest.mark.parametrize("psi", [0.0, 37.0, -120.0])
def test_locate_finds_the_subject_and_the_compass_offset(psi):
    flight = straight_pass()
    s = sightings(flight, (0.0, 0.0), [5, 20, 35], psi=psi)
    north, east, up, got_psi, rms = follow._locate(flight, 0.0, s)
    assert abs(north) < 1 and abs(east) < 1
    assert abs(wrap(got_psi - psi)) < 0.5
    assert rms < 0.1
    assert up == pytest.approx(0, abs=1)


def test_locate_copes_with_noisy_sightings(rng):
    flight = straight_pass()
    s = sightings(flight, (0.0, 0.0), list(np.linspace(2, 38, 12)), psi=10, noise=1.5, rng=rng)
    north, east, _, psi, rms = follow._locate(flight, 0.0, s)
    assert np.hypot(north, east) < 6
    assert abs(wrap(psi - 10)) < 3


def test_locate_needs_movement_and_three_sightings():
    flight = straight_pass()
    assert follow._locate(flight, 0.0, sightings(flight, (0.0, 0.0), [5, 35])) is None
    still = straight_pass(speed=0.0)
    assert follow._locate(still, 0.0, sightings(still, (0.0, 0.0), [5, 20, 35])) is None


def test_smooth_keeps_a_constant():
    x = np.full(50, 3.0)
    assert np.allclose(follow._smooth(x, 0.5, 0.1), 3.0)
