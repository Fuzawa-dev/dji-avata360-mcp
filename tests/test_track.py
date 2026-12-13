"""The tracker on a made-up scene: a patterned target moving over a soft background."""
import cv2
import numpy as np
import pytest

from conftest import angle_between
from dji360 import projection as P, track

W, H = 1440, 720


def scene(path_of, seed=3):
    rng = np.random.default_rng(seed)
    noise = cv2.resize(rng.uniform(90, 160, (36, 72)).astype(np.float32), (W, H), interpolation=cv2.INTER_CUBIC)
    background = np.dstack([noise] * 3).astype(np.uint8)
    cells = rng.integers(0, 2, (6, 6)) * 200 + 30
    target = cv2.resize(cells.astype(np.uint8), (28, 28), interpolation=cv2.INTER_NEAREST)  # about 7 degrees

    def equirect(t):
        yaw, pitch = path_of(t)
        eq = background.copy()
        x = int(round((-yaw / 360 + 0.5) * W)) % W
        y = int(round((0.5 - pitch / 180) * H))
        cols = (np.arange(x - 14, x + 14)) % W
        eq[y - 14:y + 14][:, cols] = target[:, :, None]
        return eq

    def render(raw, t, yaw, pitch):
        img = P.render_view(equirect(t), P.View(yaw, pitch, 0, track.FOV, 0), track.SIZE, track.SIZE)
        return cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)

    def frames(a, b, backward):
        ts = np.arange(a, b + 1e-9, track.STEP)
        for t in (ts[::-1] if backward else ts):
            yield float(t), None

    return render, frames


@pytest.mark.parametrize("path_of", [
    lambda t: (-40 + 6 * t, 5 + 0.5 * t),         # steady pan
    lambda t: (170 + 4 * t, -10 + 0.3 * t),        # through the yaw +-180 seam
    lambda t: (20 * np.sin(t / 2), 8 * np.cos(t / 3)),  # back and forth
])
def test_follows_the_target_both_ways(path_of):
    render, frames = scene(path_of)
    t0 = 5.0
    r = track.track("", t0, *path_of(t0), 0.0, 10.0, render=render, frames=frames)
    assert r.fit is None and r.warnings  # no flight path to check against
    assert not r.lost(0.0, 10.0)
    errors = [angle_between(*r.seen[t][:2], *path_of(t)) for t in r.seen]
    assert max(errors) < 1.0
    s = r.sightings(5)
    assert len(s) == 5 and s[0].t == pytest.approx(0, abs=0.3) and s[-1].t == pytest.approx(10, abs=0.3)


def test_pixel_direction_inverts_locate():
    for yaw, pitch in ((0, 0), (100, -30), (-170, 45)):
        v = P.View(yaw, pitch, 0, track.FOV, 0)
        for dy, dp in ((3, 2), (-8, 5), (12, -9)):
            at = P.locate(v, yaw + dy, pitch + dp, track.SIZE, track.SIZE)
            got = track.pixel_direction(yaw, pitch, at[0] - 0.5, at[1] - 0.5)
            assert angle_between(*got, yaw + dy, pitch + dp) < 0.05


def test_a_mark_outside_the_stretch_is_refused():
    with pytest.raises(ValueError, match="outside"):
        track.track("", 20, 0, 0, 0, 10, render=lambda *a: None, frames=lambda *a: iter(()))
