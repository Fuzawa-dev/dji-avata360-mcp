"""Nose-led rough-cut framing with synthetic aircraft attitudes."""
from types import SimpleNamespace

import numpy as np
import pytest

from dji360 import flightview, telemetry
from dji360.specs import Clip


def aircraft(monkeypatch, heading, ref=0):
    t = np.linspace(0, 40, 1201)
    a = np.radians(heading(t)) / 2
    q = np.column_stack([np.cos(a), t * 0, t * 0, np.sin(a)])
    q[::2] *= -1  # both signs encode the same orientation
    att = SimpleNamespace(t=t, aircraft=q, ref_heading=ref)
    monkeypatch.setattr(telemetry.Attitude, "of", lambda file: att)
    return att


def test_clockwise_nose_turn_crosses_the_seam_without_a_spin(monkeypatch):
    aircraft(monkeypatch, lambda t: 145 + 5 * t, ref=10)
    keys, notes = flightview.keyframes("x.OSV", 5, 11, "turn")
    assert not notes
    assert keys[0]["t"] == 0 and keys[-1]["t"] == 6
    for k in keys:
        assert k["yaw"] == pytest.approx(-160 - 5 * k["t"], abs=0.02)
    path, _ = Clip(file="x.OSV", in_=5, out=11, keyframes=keys, smooth=True).path()
    assert np.all(np.diff([k.view.yaw for k in path]) <= 0)


def test_fast_spin_respects_the_smoothed_camera_speed_in_both_aspects(monkeypatch):
    aircraft(monkeypatch, lambda t: -80 * t)
    for aspect, limit in (("16:9", 35), ("9/16", 24)):
        keys, notes = flightview.keyframes("x.OSV", 1, 7, "turn", aspect)
        assert any("turn" in note for note in notes)
        assert np.all(np.diff([k["yaw"] for k in keys]) > 0)
        path, _ = Clip(file="x.OSV", in_=1, out=7, keyframes=keys, smooth=True).path(aspect)
        speed = np.diff([k.view.yaw for k in path]) / np.diff([k.t for k in path])
        assert limit - 1 < max(speed) < limit + 0.1


def test_framing_is_compact_and_varies_with_the_flight(monkeypatch):
    aircraft(monkeypatch, lambda t: t * 0 + 17, ref=20)
    frames = {}
    for kind in ("turn", "dive", "climb", "low_fast", "cruise", "hover", "generic"):
        keys, notes = flightview.keyframes("x.OSV", 1, 33, kind)
        assert 3 <= len(keys) <= 9 and not notes
        assert all(k["yaw"] == 3 for k in keys)
        Clip(file="x.OSV", in_=1, out=33, keyframes=keys, smooth=True)
        frames[kind] = keys
    assert len({tuple((k["pitch"], k["fov"]) for k in keys) for keys in frames.values()}) == len(frames)
    assert frames["dive"][4]["pitch"] < frames["turn"][4]["pitch"]
    assert frames["climb"][-1]["pitch"] < frames["climb"][0]["pitch"]
    assert frames["low_fast"][4]["fov"] > frames["cruise"][4]["fov"]
    vertical, _ = flightview.keyframes("x.OSV", 1, 33, "cruise", "9:16")
    assert vertical[0]["fov"] > frames["cruise"][0]["fov"]


def test_banked_aircraft_uses_the_same_heading_as_telemetry(monkeypatch):
    att = aircraft(monkeypatch, lambda t: t, ref=17)
    att.aircraft[:] = [0.85, 0.12, 0.17, 0.35]
    keys, notes = flightview.keyframes("x.OSV", 5, 9, "dive")
    assert not notes
    assert keys[len(keys) // 2]["t"] == 2
    assert keys[0]["yaw"] == pytest.approx(17 - telemetry.heading_deg(att.aircraft[0]), abs=0.01)


def test_invalid_quaternions_do_not_produce_arbitrary_angles(monkeypatch):
    att = aircraft(monkeypatch, lambda t: t * 0 + 30)
    att.aircraft[100:200] = np.nan
    keys, notes = flightview.keyframes("x.OSV", 1, 9, "generic")
    assert notes and all(k["yaw"] == -30 for k in keys)
    att.aircraft[:] = 0
    keys, notes = flightview.keyframes("x.OSV", 1, 9, "generic")
    assert notes and all(k["yaw"] == 0 for k in keys)


def test_unreadable_attitude_produces_a_usable_fallback(monkeypatch):
    def missing(file):
        raise RuntimeError("no djmd metadata stream")

    monkeypatch.setattr(telemetry.Attitude, "of", missing)
    keys, notes = flightview.keyframes("x.OSV", 0.1, 2.6, "other")
    assert "no djmd" in notes[0] and all(k["yaw"] == 0 for k in keys)
    Clip(file="x.OSV", in_=0.1, out=2.6, keyframes=keys, smooth=True)
    with pytest.raises(ValueError):
        flightview.keyframes("x.OSV", 2, 2, "turn")
