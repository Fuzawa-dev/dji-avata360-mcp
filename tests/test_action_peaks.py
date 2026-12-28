"""Motion measured from synthetic flight paths, through to editable camera keys."""
from types import SimpleNamespace

import numpy as np
import pytest

from dji360 import camera, flightview, freestyle, media, peaks, shots, telemetry
from dji360.specs import Clip, Keyframe


@pytest.fixture
def recording(monkeypatch):
    t = np.arange(0, 12.01, 0.1)
    flight = SimpleNamespace(t=t, jumps=[], pos=np.column_stack((10 * t, 0 * t, 0 * t)))
    calls, stamp = [], [1, 1]

    def read(path):
        calls.append(path)
        return flight

    peaks._signals.cache_clear()
    monkeypatch.setattr(telemetry, "source_stamps", lambda path: ((path, stamp[0]), ("proxy", stamp[1])))
    monkeypatch.setattr(telemetry.FlightPath, "of", read)
    yield flight, calls, stamp
    peaks._signals.cache_clear()


@pytest.mark.parametrize("kind", ["dive", "climb", "turn", "low_fast"])
def test_peak_is_observed_in_source_time_and_cached(recording, kind):
    flight, calls, stamp = recording
    t = flight.t
    pulse = np.exp(-0.5 * ((t - 8.2) / 0.65)**2)
    if kind in ("dive", "climb"):
        flight.pos[:, 2] = np.cumsum(pulse) * (0.55 if kind == "climb" else -0.55)
    elif kind == "turn":
        heading = np.pi - 0.5 + np.cumsum(pulse) * 0.06  # crosses the ±180° seam
        flight.pos[:, :2] = np.cumsum(np.column_stack((np.cos(heading), np.sin(heading))), axis=0)
    else:
        flight.pos[:, 0] += np.cumsum(0.65 * pulse)
    hit = peaks.detect("x.OSV", 4, 11, kind)
    assert hit["time"] == pytest.approx(8.2, abs=0.15) and 0.4 < hit["strength"] <= 1
    assert peaks.detect("x.OSV", 5, 10, kind) == hit
    assert peaks.detect("x.OSV", 0, 3, kind) is None
    assert calls == ["x.OSV"]
    for field in (0, 1):
        stamp[field] += 1
        assert peaks.detect("x.OSV", 5, 10, kind) == hit
    assert len(calls) == 3


def test_ignores_declared_and_undeclared_position_discontinuities(recording):
    flight, _, stamp = recording
    flight.pos[:, 2] = -np.cumsum(np.exp(-0.5 * ((flight.t - 6.5) / 0.5)**2)) * 0.5
    flight.jumps = [6.5]
    assert peaks.detect("x.OSV", 4, 9, "dive") is None
    flight.jumps = []
    flight.pos[80:, 1] = 100
    stamp[0] += 1
    assert peaks.detect("x.OSV", 4, 10, "turn") is None
    assert peaks.detect("x.OSV", 4, 10, "low_fast") is None


def test_flat_missing_and_invalid_data_do_not_invent_peaks(recording, monkeypatch):
    flight, _, stamp = recording
    assert peaks.detect("x.OSV", 1, 11, "generic") is None
    assert peaks.detect("x.OSV", 1, 11, "hover") is None
    flight.pos[20, 2] = np.nan
    stamp[0] += 1
    assert peaks.detect("x.OSV", 1, 11, "turn") is None
    monkeypatch.setattr(telemetry.FlightPath, "of", lambda _: None)
    assert peaks.detect("nogps.OSV", 0, 5, "dive") is None

    def missing(_):
        raise FileNotFoundError

    monkeypatch.setattr(telemetry, "source_stamps", missing)
    assert peaks.detect("absent.OSV", 0, 5, "dive") is None


@pytest.fixture
def motion(monkeypatch):
    monkeypatch.setattr(media, "require_osv", lambda file: SimpleNamespace(duration=100))
    monkeypatch.setattr(flightview, "_headings", lambda file, t, notes: 170 + 15 * t)
    monkeypatch.setattr(camera, "_action", lambda clip: "turn")
    monkeypatch.setattr(peaks, "detect", lambda file, a, b, kind: {"time": a + 3.1, "strength": 0.8})
    return Clip(file="x.OSV", in_=20, out=28)


def test_forced_styles_change_images_but_keep_the_detected_action(motion):
    def shape(preset, style="freestyle"):
        edit = camera.plan([motion], "16:9", style, 1, False, preset=preset, match_peaks=True)
        assert edit["moves"] == [dict(type="turn", clip=1, at=0, peak=23.1, peak_at=3.1, strength=0.8)]
        return Clip.model_validate(edit["clips"][0]).keyframes

    auto, carve, dive, reveal, rush = [shape(preset) for preset in freestyle.PRESETS]
    assert all(keys[len(keys) // 2].t == 3.1 for keys in (auto, carve, dive, reveal, rush))
    assert carve[3].roll > auto[3].roll > 0
    assert dive[3].pitch == min(k.pitch for k in dive) < -45 and dive[-1].pitch > dive[0].pitch
    assert all(a.pitch < b.pitch for a, b in zip(reveal, reveal[1:]))
    assert rush[3].fov > max(k.fov for k in auto) and rush[3].pitch > dive[3].pitch
    for style in ("fpv", "steady"):
        assert shape("rush", style) == shape("auto", style)
    with pytest.raises(ValueError, match="preset"):
        shape("invalid")


@pytest.mark.parametrize("aspect", ["16:9", "9:16"])
def test_shifted_eased_movement_stays_within_speed_limits(motion, aspect):
    for length, peak in [(1.5, 0.24), (4, 3.35), (8, 3.1), (12, 8.4)]:
        keys, _ = flightview.keyframes("x.OSV", 0, length, "turn", aspect)
        for preset in freestyle.PRESETS:
            shaped = freestyle.shape(keys, "turn", "freestyle", 1, aspect, preset=preset, peak=peak)
            assert shaped[0]["roll"] == shaped[-1]["roll"] == 0
            path, _ = Clip(file="x.OSV", in_=0, out=length, keyframes=shaped, smooth=True).path(aspect)
            dt = np.diff([k.t for k in path])
            for field, limit in zip(("yaw", "pitch", "roll", "fov"), (*shots.Frame.of(aspect).limits, 24)):
                speeds = np.abs(np.diff([getattr(k.view, field) for k in path]) / dt)
                assert speeds.max() < limit + 0.1, (length, peak, preset, field, speeds.max())


def test_uses_preselected_peak_and_reports_source_and_timeline_times(motion, monkeypatch):
    monkeypatch.setattr(peaks, "detect", lambda *_: pytest.fail("unexpected detection"))
    clips = [Clip(file="x.OSV", in_=a, out=a + 8, keyframes=flightview.keyframes("x.OSV", a, a + 8, "turn")[0])
             for a in (20, 40)]
    picks = [dict(type="turn", peak=23.4, strength=0.8), dict(type="turn", peak=45.7, strength=0.7)]
    edit = camera.plan(clips, "9:16", "freestyle", 1, False, selections=picks, preset="dive", match_peaks=True)
    assert [(m["peak"], m["peak_at"]) for m in edit["moves"]] == [(23.4, 3.4), (45.7, 13.7)]
    assert min(edit["clips"][1]["keyframes"], key=lambda k: k["pitch"])["t"] == 5.7
    classic = camera.plan([motion], "16:9", "freestyle", 1, False)
    assert classic["moves"] == [dict(type="turn", clip=1, at=0)]


def test_off_centre_roll_is_reversible_without_dropping_locks(motion):
    motion.keyframes = [Keyframe(t=1, yaw=78, locked=True), Keyframe(t=6.253, yaw=102, locked=True)]
    rolled = camera.plan([motion], "9:16", "freestyle", 0.8, True, match_peaks=True)
    a, b = [Clip.model_validate(c) for c in rolled["clips"]]
    assert a.out == b.in_ == 23.1
    assert rolled["moves"][0]["roll_at"] == rolled["moves"][0]["peak_at"] == 3.1
    assert "peak" not in rolled["moves"][1]
    restored = camera.plan([a, b], "9:16", "freestyle", 0.8, False, match_peaks=True)
    take, = [Clip.model_validate(c) for c in restored["clips"]]
    assert (take.in_, take.out) == (20, 28) and take.transition == "cut"
    assert [k for k in take.keyframes if k.locked] == motion.keyframes


def test_respects_tracking_and_a_protected_apex(motion, monkeypatch):
    motion.keyframes = [Keyframe(t=3.2, locked=True, fov=55)]
    edit = camera.plan([motion], "16:9", "freestyle", 0.8, True, match_peaks=True)
    assert len(edit["clips"]) == 1 and edit["clips"][0].get("transition", "cut") == "cut"
    monkeypatch.setattr(peaks, "detect", lambda *_: pytest.fail("should not reframe a tracked shot"))
    tracked = Clip(file="x.OSV", in_=20, out=28, follow=dict(
        sightings=[dict(t=21, yaw=1, pitch=0), dict(t=26, yaw=4, pitch=-1)]))
    edit = camera.plan([tracked], "16:9", "freestyle", 1, True, preset="dive", match_peaks=True)
    assert Clip.model_validate(edit["clips"][0]) == tracked
    assert edit["moves"] == [dict(clip=1, at=0, type="follow")]
