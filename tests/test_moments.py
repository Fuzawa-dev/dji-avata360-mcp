import math

import numpy as np
import pytest

from conftest import FakeAttitude, FakeFlight
from dji360 import media, moments, telemetry


def flight_with(segments):
    """Build a 10 Hz flight from (seconds, speed m/s, turn deg/s, climb m/s) pieces."""
    t, pos, heading = [0.0], [np.zeros(3)], 0.0
    for secs, v, turn, climb in segments:
        for _ in range(int(round(secs * 10))):
            heading += math.radians(turn) * 0.1
            step = np.array([math.cos(heading) * v, math.sin(heading) * v, climb]) * 0.1
            pos.append(pos[-1] + step)
            t.append(t[-1] + 0.1)
    return FakeFlight(np.array(t), np.array(pos))


@pytest.fixture
def fake_file(monkeypatch):
    def use(flight):
        monkeypatch.setattr(media, "probe", lambda path: None)
        monkeypatch.setattr(telemetry.FlightPath, "of", classmethod(lambda cls, path: flight))
        monkeypatch.setattr(telemetry.Attitude, "of", classmethod(lambda cls, path: FakeAttitude()))
    return use


def test_finds_a_turn_and_a_dive(fake_file):
    flight = flight_with([(10, 8, 0, 0), (8, 8, 25, 0), (10, 8, 0, 0), (4, 6, 0, -5), (10, 6, 0, 0)])
    fake_file(flight)
    found = moments.find("x.OSV")["moments"]
    kinds = {m["type"] for m in found}
    assert "turn" in kinds and "dive" in kinds
    turn = next(m for m in found if m["type"] == "turn")
    assert 9 <= turn["in"] <= 12 and turn["turning"] == "right" and turn["swing_deg"] > 120  # heading grows: clockwise
    dive = next(m for m in found if m["type"] == "dive")
    assert 26 <= dive["in"] <= 29 and dive["drop_m"] > 15  # starts a second before the drop


def test_a_left_turn_is_called_left(fake_file):
    fake_file(flight_with([(10, 8, 0, 0), (8, 8, -25, 0), (10, 8, 0, 0)]))
    turn = next(m for m in moments.find("x.OSV")["moments"] if m["type"] == "turn")
    assert turn["turning"] == "left"


def test_a_straight_level_flight_has_no_turns(fake_file):
    fake_file(flight_with([(30, 8, 0, 0)]))
    assert not [m for m in moments.find("x.OSV")["moments"] if m["type"] in ("turn", "orbit", "dive")]


def test_moments_do_not_overlap_much(fake_file):
    fake_file(flight_with([(5, 8, 0, 0), (20, 8, 30, 0), (5, 8, 0, 0)]))
    found = moments.find("x.OSV")["moments"]
    for a, b in zip(found, found[1:]):
        overlap = min(a["out"], b["out"]) - max(a["in"], b["in"])
        assert overlap < 0.3 * min(a["out"] - a["in"], b["out"] - b["in"]) + 1e-9


def test_a_long_steady_run_is_a_cruise(fake_file):
    fake_file(flight_with([(70, 9, 0, 0), (8, 8, 25, 0), (4, 1, 0, 0)]))
    out = moments.find("x.OSV")
    runs = [m for m in out["moments"] if m["type"] == "cruise"]
    assert runs and all(8 <= m["out"] - m["in"] <= 34 for m in runs)
    assert len(runs) <= max(2, 8 // 3) and any(m["type"] == "turn" for m in out["moments"])
