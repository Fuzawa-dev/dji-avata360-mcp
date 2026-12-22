"""The lens model, the calibration read from a recording and the timing of attitude samples, with made-up numbers."""
import struct

import cv2
import numpy as np
import pytest

from dji360 import projection as P, telemetry as T

K = (0.05, -0.01, 0.004, -0.001, 0.0001)
FRONT = np.eye(3)
BACK = np.diag([-1.0, -1.0, 1.0])  # turned half round about the down axis


def lens(mount=FRONT, k=K, p=(0.0, 0.0)):
    return P.Lens((1040.0, 1040.0), (1910.0, 1925.0), k, p, mount)


def directions(n=400, seed=1, spread=1.2):
    v = np.random.default_rng(seed).normal(size=(n, 3)) * [0.3, spread, spread] + [1, 0, 0]
    return v / np.linalg.norm(v, axis=1, keepdims=True)


# ---------------------------------------------------------------- lens

def test_four_terms_are_opencvs_fisheye():
    d = directions()
    d = d[d[:, 0] > 0.05]
    u, v = lens(k=(*K[:4], 0.0)).project(d)
    pts = d[:, [1, 2, 0]].reshape(-1, 1, 3)  # OpenCV: x right, y down, z along the axis
    cam = np.array([[1040.0, 0, 1910.0], [0, 1040.0, 1925.0], [0, 0, 1]])
    want, _ = cv2.fisheye.projectPoints(pts, np.zeros(3), np.zeros(3), cam, np.array(K[:4]))
    assert np.abs(np.column_stack([u, v]) - want[:, 0]).max() < 1e-6


def test_the_axis_lands_on_the_centre_and_the_fifth_term_counts_at_the_edge():
    axis, edge = np.array([[1.0, 0, 0]]), np.array([[0.0, 1.0, 0]])
    assert np.allclose(np.ravel(lens().project(axis)), (1910, 1925))
    th = np.pi / 2
    more = lens().project(edge)[0] - lens(k=(*K[:4], 0.0)).project(edge)[0]
    assert more[0] == pytest.approx(1040 * K[4] * th ** 11, rel=1e-6)


def world(d):
    """A smooth picture painted on the sky: a value for every direction."""
    return 0.5 + 0.2 * np.sin(3 * d[..., 0] + 1) * np.cos(2 * d[..., 1]) + 0.2 * np.sin(2.5 * d[..., 2])


def photograph(rig, size=480):
    """What the two lenses record, side by side: for each pixel, find the direction that lands there."""
    out = []
    for ln in (rig.front, rig.back):
        s = ln.size / size
        y, x = np.mgrid[0:size, 0:size]
        px, py = ((x + 0.5) * s - 0.5 - ln.c[0]) / ln.f[0], ((y + 0.5) * s - 0.5 - ln.c[1]) / ln.f[1]
        r = np.hypot(px, py)
        t = np.linspace(0, 1.8, 4000)
        th = np.interp(r, t * (1 + sum(k * t ** (2 * i + 2) for i, k in enumerate(ln.k))), t)
        q = np.where(r > 1e-9, np.sin(th) / np.maximum(r, 1e-9), 1.0)
        out.append(world(np.stack([np.cos(th), px * q, py * q], -1) @ ln.mount.T))
    return np.hstack(out).astype(np.float32)


def test_both_lenses_give_one_picture_without_a_seam():
    rig = P.Rig(lens(), lens(BACK))
    lon, lat = np.meshgrid(np.linspace(-np.pi, np.pi, 361), np.linspace(-1.5, 1.5, 181))
    body = np.stack([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)], -1)
    raw = photograph(rig)
    fx, fy, bx, by, w = P.lens_maps(body, raw.shape[1], raw.shape[0], rig)
    a, b = (cv2.remap(raw, x, y, cv2.INTER_LINEAR) for x, y in ((fx, fy), (bx, by)))
    assert np.abs(a * w + b * (1 - w) - world(body)).max() < 0.01
    seam = np.abs(body[..., 0]) < 0.05
    assert np.abs(a - b)[seam].max() < 0.01  # near the seam either lens alone shows the same


def test_rows_are_read_one_after_the_other():
    rig = P.Rig(lens(k=(0,) * 5), lens(BACK, k=(0,) * 5))
    v = np.linspace(-0.9, 0.9, 41)  # up and down along the front lens's middle column
    body = np.repeat(np.stack([np.cos(v), 0 * v, np.sin(v)], -1)[:, None], 41, axis=1)
    rate = np.array([0, 0, 2.0])  # turning right, radians a second
    still, turning = (P.lens_maps(body, 7680, 3840, rig, r)[0][:, 20] for r in (None, rate))
    shift = turning - still
    row = P.lens_maps(body, 7680, 3840, rig)[1][:, 20]
    late = (row / 3840 - 0.5) * P.READOUT
    away = np.cos(v) * v / np.sin(np.where(np.abs(v) < 1e-9, 1e-9, v))  # pixels per radian of sideways turn / f
    # a row read later has turned further right, so the same thing sits further left in it
    assert np.allclose(shift, -1040 * 2.0 * late * away, atol=0.6)


# ---------------------------------------------------------------- calibration in the file

def field(n, wt, payload):
    def varint(x):
        out = b""
        while True:
            out += bytes([x & 0x7F | (0x80 if x > 0x7F else 0)])
            x >>= 7
            if not x:
                return out
    return varint(n << 3 | wt) + (varint(payload) if wt == 0 else varint(len(payload)) + payload if wt == 2 else payload)


def f32(n, x):
    return field(n, 5, struct.pack("<f", x))


def lens_message(q, yaw, f=1040.0):
    values = {1: f, 2: f, 3: 1910.0, 4: 1925.0, 5: K[0], 6: K[1], 7: K[2], 8: K[3], 10: 3840.0, 11: 3840.0, 12: yaw, 15: K[4]}
    return (b"".join(f32(n, x) for n, x in values.items()) + field(20, 2, struct.pack("<2f", 1e-4, -2e-4))
            + field(26, 2, b"".join(f32(i + 1, x) for i, x in enumerate(q))))


def packet(yaw_front=0.1, yaw_back=-179.9, f=1040.0, clock=1_000_000):
    lenses = field(4, 2, lens_message((1.0, 0, 0, 0), yaw_front, f)) + field(3, 2, lens_message((0.0, 0, 0, 1.0), yaw_back, f))
    return field(2, 2, field(5, 2, lenses)) + field(3, 2, field(1, 2, field(2, 0, clock)))


def test_calibration_is_read_from_the_first_packet():
    rig = T._rig(packet())
    assert rig.front.f == (1040, 1040) and rig.front.c == (1910, 1925) and rig.back.size == 3840
    assert np.allclose(rig.front.k, K) and np.allclose(rig.front.p, (1e-4, -2e-4))
    assert np.allclose(rig.front.mount, FRONT) and np.allclose(rig.back.mount, BACK, atol=1e-6)


def test_the_back_lens_follows_the_cameras_own_correction():
    turned = T._rig(packet(yaw_back=-179.6)).back.mount  # 0.3 degrees more than the factory's mounting
    axis = turned[:, 0]
    assert np.degrees(np.arctan2(axis[1], -axis[0])) == pytest.approx(0.3, abs=1e-3)
    assert np.allclose(turned @ turned.T, np.eye(3), atol=1e-9)
    assert np.allclose(T._rig(packet(yaw_back=-170.0)).back.mount, BACK, atol=1e-6)  # nonsense is left out


def test_no_or_strange_calibration_falls_back():
    assert T._rig(b"") is None
    assert T._rig(field(2, 2, b"")) is None
    assert T._rig(packet(f=200.0)) is None


def test_the_proxys_frames_are_timed_by_the_cameras_clock(monkeypatch):
    monkeypatch.setattr(T, "_packets", lambda path, first=False: ([0.0], [packet(clock=1_000_000)]))
    assert T._proxy_lag(packet(clock=1_016_683), "x.OSV") == pytest.approx(0.016683)
    assert T._proxy_lag(packet(clock=1_000_000), "x.OSV") == 0
    assert T._proxy_lag(packet(clock=9_000_000), "x.OSV") == 0  # not the same recording


def test_turning_rate_and_attitude_at_the_middle_row():
    a = T.Attitude.__new__(T.Attitude)
    a._tq = np.arange(0, 1, 0.005)
    half = 0.5 * 1.5 * a._tq  # 1.5 radians a second about the down axis
    a._q = np.column_stack([np.cos(half), 0 * half, 0 * half, np.sin(half)])
    assert np.allclose(a.body_rate(0.4), [0, 0, 1.5], atol=1e-3)
    m = a.cam_matrix(0.4)
    assert np.arctan2(m[1, 0], m[0, 0]) == pytest.approx(1.5 * (0.4 + P.MID_FRAME), abs=1e-4)


# ---------------------------------------------------------------- position

def test_a_jump_in_the_position_is_bridged():
    t = np.arange(0, 20, 0.1)
    xy = np.column_stack([8 * t, 2 * np.sin(t / 3)])
    jumped = xy + np.where(t[:, None] >= 7.95, [40.0, -15.0], 0)
    out, when = T.bridge_jumps(t, jumped)
    assert np.abs(out - xy).max() < 0.2 and when == [8.0]
    same, none = T.bridge_jumps(t, xy)
    assert np.allclose(same, xy) and none == []


def test_a_missing_fix_is_not_a_jump():
    t = np.delete(np.arange(0, 20, 0.1), [60, 61])
    xy = np.column_stack([15 * t, 0 * t])  # 4.5 m between the fixes around the gap
    assert T.bridge_jumps(t, xy)[1] == []


@pytest.mark.parametrize("view", [P.View(30, -20, 10, 40, 0), P.View(90, -50, 0, 90, 0.6), P.View(0, -90, 0, 135, 1), None])
def test_maps_filled_in_from_a_grid_match_the_exact_ones(monkeypatch, view):
    rig, rate = P.Rig(lens(), lens(BACK)), np.array([0.3, -0.5, 1.5])
    R = T.quat_to_mat((0.9, 0.1, -0.2, 0.3))

    def maps():
        if view is None:
            return P.world_equirect_maps(R, 20, 640, 1920, 960, rig, rate)
        return P.view_lens_maps(view, R, 20, 480, 270, 1920, 960, rig, rate)

    quick = maps()
    monkeypatch.setattr(P, "CELL", 0)
    fx, fy, bx, by, w = maps()
    for i, x, y, used in ((0, fx, fy, w > 0.01), (2, bx, by, w < 0.99)):
        off = np.hypot(quick[i] - x, quick[i + 1] - y)
        assert off[used].max(initial=0) < 0.25  # pixels of a 960 px lens picture, a twentieth of a degree
    assert np.abs(quick[4] - w).max() < 0.05
