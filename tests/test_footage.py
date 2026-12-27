"""Checks against a real recording. Skipped unless DJI360_TEST_OSV names an Avata 360 .OSV file."""
import json
import os

import numpy as np
import pytest

from dji360 import media, previews, server, telemetry
from dji360.specs import Clip

OSV = os.environ.get("DJI360_TEST_OSV")
pytestmark = pytest.mark.skipif(not OSV or not os.path.isfile(OSV), reason="set DJI360_TEST_OSV to an .OSV file")


def test_probe_and_flight_data():
    info = media.probe(OSV)
    assert info.duration > 1
    flight = telemetry.FlightPath.of(OSV)
    if flight is not None:
        assert np.all(np.diff(flight.t) > 0)


def test_frames_come_with_their_own_times():
    a = min(5.0, media.probe(OSV).duration / 3)
    got = list(media.dual_fisheye_frames(OSV, a, a + 2, 0.25))
    times = [t for t, _ in got]
    assert len(got) >= 7 and all(a - 0.05 <= t <= a + 2.05 for t in times) and np.all(np.diff(times) > 0.2)
    back = [t for t, _ in media.dual_fisheye_frames(OSV, a, a + 2, 0.25, backward=True)]
    assert back == sorted(back, reverse=True)


def test_level_panorama():
    eq = previews.world_equirect(OSV, 1.0, 1024)
    assert eq.shape == (512, 1024, 3) and eq.std() > 5


def test_suggested_edit_reaches_a_verified_movie(tmp_path):
    plan = json.loads(server.suggest_edit([OSV], target_seconds=1, aspect="9:16"))
    clips = [Clip.model_validate(c) for c in plan["clips"]]
    assert len(clips) == 1 and not plan["skipped"]
    movie = json.loads(server.render_draft(clips, str(tmp_path / "check.mp4"), plan["aspect"],
                                           long_side=320, use_proxy=True))
    report = json.loads(server.verify_export(movie["output"], movie["duration"], "180x320", 29.97,
                                             full_decode=True))
    assert report["ok"] and report["decoded_frames"] == movie["frames"] == 30
