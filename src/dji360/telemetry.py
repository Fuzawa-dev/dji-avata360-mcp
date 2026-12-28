"""Per-frame attitude from the Avata 360's djmd ("CAM meta") protobuf stream.

Field paths were mapped by decoding the wire format without a schema:
  /2/5/{4,3}         front and back lens: focal length, centre, distortion, mounting angle (first packet only)
  /3/1/2             the camera's clock, microseconds
  /3/3/2/1/3/{1..4}  camera attitude quaternion samples (w, x, y, z), 4000 a second, ~67 per 60 fps frame
  /3/3/2/2/3/{1..4}  the same for the frame before, which a 30 fps proxy leaves out
  /3/4/14/4/{1..4}   aircraft attitude quaternion (w, x, y, z), one per frame
  /3/4/4/1/{2,3}     latitude, longitude (double), updated 10 times a second
  /3/4/5/1           height above takeoff, millimetres (float)
"""
from __future__ import annotations

import json
import math
import struct
import subprocess
from dataclasses import replace
from functools import lru_cache

import numpy as np

from . import media, projection as P


def _varint(b: bytes, i: int) -> tuple[int, int]:
    r = sh = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << sh
        sh += 7
        if c < 0x80:
            return r, i


def _fields(b: bytes):
    """Yield (field, wiretype, value) for one protobuf message; raises on malformed input."""
    i, n = 0, len(b)
    while i < n:
        key, i = _varint(b, i)
        f, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 1:
            v = b[i:i + 8]; i += 8
        elif wt == 5:
            v = b[i:i + 4]; i += 4
        elif wt == 2:
            ln, i = _varint(b, i)
            v = b[i:i + ln]; i += ln
        else:
            raise ValueError("bad wire type")
        if i > n:
            raise ValueError("truncated")
        yield f, wt, v


def _sub(b: bytes, *path: int) -> list[bytes]:
    cur = [b]
    for f in path:
        nxt = []
        for m in cur:
            nxt += [v for ff, wt, v in _fields(m) if ff == f and wt == 2]
        cur = nxt
    return cur


def _quat(msg: bytes) -> tuple[float, float, float, float] | None:
    if len(msg) == 20 and msg[0] == 0x0D and msg[5] == 0x15 and msg[10] == 0x1D and msg[15] == 0x25:
        return struct.unpack("<xfxfxfxf", msg)
    vals = {f: struct.unpack("<f", v)[0] for f, wt, v in _fields(msg) if wt == 5 and f in (1, 2, 3, 4)}
    if len(vals) == 4:
        return vals[1], vals[2], vals[3], vals[4]
    return None


def _packets(path: str, first: bool = False) -> tuple[list[float], list[bytes]]:
    """Times and contents of the metadata packets of a recording, or only the first one."""
    path = media.norm(path)
    r = media.run([media.FFPROBE, "-v", "error", "-select_streams", "d", "-show_entries",
                   "stream=index,codec_tag_string", "-of", "json", path], 60)
    streams = [s["index"] for s in json.loads(r.stdout).get("streams", []) if s.get("codec_tag_string") == "djmd"]
    if not streams:
        raise RuntimeError("no djmd metadata stream")
    idx = streams[0]
    r = media.run([media.FFPROBE, "-v", "error", "-select_streams", str(idx),
                   *(("-read_intervals", "%+#1") if first else ()), "-show_entries",
                   "packet=pts_time,size", "-of", "csv=p=0", path], 120)
    rows = [l.split(",")[:2] for l in r.stdout.splitlines() if l.strip()][:1 if first else None]
    times = [float(a) for a, _ in rows]
    sizes = [int(b) for _, b in rows]
    if r.returncode or not sizes:
        raise RuntimeError(f"cannot read metadata index of {path}: {r.stderr.strip()[:300]}")
    data = media.run([media.FFMPEG, "-v", "error", "-i", path, "-map", f"0:{idx}",
                      *(("-frames:d", "1") if first else ()), "-c", "copy", "-f", "data", "-"],
                     300, binary=True)
    raw = data.stdout
    if data.returncode or len(raw) != sum(sizes):
        raise RuntimeError(f"incomplete metadata in {path}: {data.stderr.decode('utf-8', 'replace')[-300:]}")
    out, o = [], 0
    for s in sizes:
        out.append(raw[o:o + s]); o += s
    return times, out


def _numbers(msg: bytes) -> dict[int, float]:
    return {f: struct.unpack("<f", v)[0] for f, wt, v in _fields(msg) if wt == 5}


def _settled(front: np.ndarray, back: np.ndarray, yaw_front: float, yaw_back: float) -> np.ndarray:
    """The back lens's mounting with the camera's own small correction for this recording.

    The mounting quaternions are the factory's and never change. Next to them are angles which the camera updates:
    how far the back lens is turned against the front one. The difference between the two is the correction."""
    turn = lambda m: (m[1, 0] - m[0, 1]) / 2  # small turn about the body's down axis
    factory = turn(front) - turn(back @ np.diag([-1.0, -1.0, 1.0]))
    now = math.radians((yaw_back - yaw_front) % 360 - 180)
    d = now - factory
    if abs(d) > math.radians(2):  # not the angles we take them for
        return back
    return np.array([[math.cos(d), math.sin(d), 0], [-math.sin(d), math.cos(d), 0], [0, 0, 1]]) @ back


def _rig(packet: bytes) -> P.Rig | None:
    """Both lenses' calibration from the first packet of a recording; None if it is not there."""
    lenses, yaws = [], []
    try:
        for tag in (4, 3):  # front, back
            m = _sub(packet, 2, 5, tag)[0]
            n, p, q = _numbers(m), _sub(m, 20), _quat(_sub(m, 26)[0])
            lens = P.Lens(f=(n[1], n[2]), c=(n[3], n[4]), k=(n[5], n[6], n[7], n[8], n[15]),
                          p=struct.unpack("<2f", p[0]) if p and len(p[0]) == 8 else (0.0, 0.0),
                          mount=quat_to_mat(q), size=n[10])
            if not (0.2 < lens.f[0] / lens.size < 0.4 and abs(lens.c[0] / lens.size - 0.5) < 0.05):
                return None
            lenses.append(lens)
            yaws.append(n[12])
        front, back = lenses
        return P.Rig(front, replace(back, mount=_settled(front.mount, back.mount, *yaws)))
    except (ValueError, IndexError, KeyError, TypeError, ZeroDivisionError, struct.error):
        return None


def _clock(packet: bytes) -> int | None:
    """The camera's own clock, microseconds."""
    try:
        return next((v for m in _sub(packet, 3, 1) for f, wt, v in _fields(m) if f == 2 and wt == 0), None)
    except (ValueError, IndexError):
        return None


def _proxy_lag(packet: bytes, original: str) -> float:
    """Seconds by which the picture in a proxy frame is later in the original than the frame's own time says.

    A 30 fps proxy of a 60 fps recording holds every second frame, the even ones or the odd ones."""
    try:
        a, b = _clock(packet), _clock(_packets(original, first=True)[1][0])
    except (RuntimeError, IndexError):
        return 0.0
    lag = (a - b) / 1e6 if a is not None and b is not None else 0.0
    return lag if 0 <= lag < 0.1 else 0.0


SAMPLE_STEP = 22  # of the 4000 attitude samples a second, one in 22 is kept


def attitude_series(path: str) -> dict:
    """Attitude and position over one recording, with times in the original's timeline.

    Each packet holds the camera attitude samples of its frame's interval, first to last without a gap; a proxy's
    packet has those of the skipped frame before it as well.
    """
    src = media.sidecar(path, ".LRF") if path.lower().endswith(".osv") else None
    if src:
        try:
            series = _read_series(path, src)
            if len(series["cam"]):
                return series
        except (RuntimeError, ValueError, IndexError, OSError, struct.error, subprocess.SubprocessError):
            # A playable proxy can be missing the DJI data stream. The original
            # has its own time base and must be read without proxy lag.
            pass
    return _read_series(path, None)


def _read_series(path: str, src: str | None) -> dict:
    times, pkts = _packets(src or path)
    lag = _proxy_lag(pkts[0], path) if src and pkts else 0.0
    frame = float(np.median(np.diff(times[:200]))) if len(times) > 1 else 1 / 30
    blocks, ac, t_ac, gps = [], [], [], []
    for t, p in zip(times, pkts):
        try:
            own, skipped = _sub(p, 3, 3, 2, 1, 3), _sub(p, 3, 3, 2, 2, 3)
            both = len(skipped) > 0.8 * len(own) and len(times) > 1 and len(own) * 1.5 * 0.00025 < frame
            span = frame / 2 if both else frame
            for start, samples in ((t + lag - span, skipped if both else []), (t + lag, own)):
                blocks += [(start + span * j / len(samples), samples[j]) for j in range(0, len(samples), SAMPLE_STEP)]
            qa = _sub(p, 3, 4, 14, 4)
            q_a = _quat(qa[0]) if qa else None
        except (ValueError, IndexError):
            continue
        if q_a:
            ac.append(q_a); t_ac.append(t + lag)
        fix = _position(p)
        if fix:
            gps.append((t + lag, *fix))
    cam = [(t, *q) for t, q in ((t, _quat(m)) for t, m in blocks) if q]
    return {"cam": np.array(cam).reshape(-1, 5), "t": np.array(t_ac), "aircraft": np.array(ac), "gps": np.array(gps),
            "lag": lag, "rig": _rig(pkts[0]) if pkts else None}


def _position(p: bytes) -> tuple[float, float, float] | None:
    """(latitude, longitude, height in metres)"""
    try:
        here = _sub(p, 3, 4)
        place = {f: struct.unpack("<d", v)[0] for m in here for c in _sub(m, 4, 1) for f, wt, v in _fields(c) if wt == 1}
        height = [struct.unpack("<f", v)[0] for m in here for c in _sub(m, 5) for f, wt, v in _fields(c) if wt == 5 and f == 1]
    except (ValueError, IndexError, struct.error):
        return None
    if not place.get(2) or not place.get(3):
        return None
    return place[2], place[3], (height[0] if height else 0.0) / 1000


def quat_to_mat(q) -> np.ndarray:
    w, x, y, z = q
    n = (w * w + x * x + y * y + z * z) ** 0.5
    w, x, y, z = w / n, x / n, y / n, z / n
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ])


def heading_deg(q) -> float:
    """Aircraft heading (ZYX yaw, NED, degrees clockwise from north)."""
    R = quat_to_mat(q)
    return float(np.degrees(np.arctan2(R[1, 0], R[0, 0])))


def source_stamps(path: str) -> tuple[tuple, tuple | None]:
    """Telemetry may come from the OSV, its proxy, or both."""
    lrf = media.sidecar(path, ".LRF") if path.lower().endswith(".osv") else None
    return media.file_stamp(path), media.file_stamp(lrf) if lrf else None


class Attitude:
    """Camera attitude lookup for one clip, cached per file. Times are frame times in the original (.OSV)."""

    def __init__(self, path: str):
        s = attitude_series(path)
        self.t, self.aircraft, self.gps = s["t"], s["aircraft"], s["gps"]
        self.lag: float = s["lag"]  # see _proxy_lag
        self.rig: P.Rig | None = s["rig"]
        if not len(s["cam"]):
            raise RuntimeError("no camera attitude in this file")
        cam = s["cam"][np.argsort(s["cam"][:, 0], kind="stable")]
        self._tq, q = cam[:, 0], cam[:, 1:]
        flip = np.cumprod(np.where(np.sum(q[1:] * q[:-1], axis=1) < 0, -1.0, 1.0))  # q and -q are the same attitude
        self._q = q * np.r_[1.0, flip][:, None]
        # DJI Studio's yaw 0: where the camera (its "down" axis, level in flight) pointed at the very start
        R = quat_to_mat(self._quat_at(0.0))
        self.ref_heading = float(np.degrees(np.arctan2(R[1, 2], R[0, 2])))

    @classmethod
    def of(cls, path: str) -> "Attitude":
        return cls._cached(*source_stamps(path))

    @classmethod
    @lru_cache(maxsize=16)
    def _cached(cls, source: tuple, proxy: tuple | None) -> "Attitude":
        return cls(source[0])

    def _quat_at(self, t: float) -> np.ndarray:
        return np.array([np.interp(t, self._tq, self._q[:, i]) for i in range(4)])

    def cam_matrix(self, t: float) -> np.ndarray:
        """Camera body (x along the front lens, y right, z down) to north-east-down, for the frame at time t, at the
        moment its middle row was read."""
        return quat_to_mat(self._quat_at(t + P.MID_FRAME))

    def body_rate(self, t: float) -> np.ndarray:
        """How fast the camera turned while the frame at time t was read, radians a second about its own axes."""
        half = P.READOUT / 2
        a, b = self._quat_at(t + P.MID_FRAME - half), self._quat_at(t + P.MID_FRAME + half)
        w = a[0] * b[1:] - b[0] * a[1:] - np.cross(a[1:], b[1:])  # vector part of conj(a) * b
        return 2 * w / (np.linalg.norm(a) * np.linalg.norm(b)) / P.READOUT

    def heading(self, t: float) -> float:
        i = int(np.clip(np.searchsorted(self.t, t), 0, len(self.t) - 1))
        return heading_deg(self.aircraft[i])


def bridge_jumps(t: np.ndarray, xy: np.ndarray, limit: float = 1.5) -> tuple[np.ndarray, list[float]]:
    """Take sudden shifts out of a series of position fixes; returns the new positions and when the shifts were.

    Now and then the aircraft corrects its idea of where it is: the position moves by up to tens of metres between
    two fixes and stays there, while the speed before and after is the same. Such a step is replaced by the usual
    step at that point of the flight. `limit` is in metres; at top speed the aircraft covers 1.8 m between fixes."""
    if len(t) < 5:
        return xy, []
    step = np.diff(xy, axis=0)
    around = np.pad(step, ((5, 5), (0, 0)), mode="edge")
    usual = np.median(np.lib.stride_tricks.sliding_window_view(around, 11, axis=0), axis=-1)
    usual = usual * np.maximum(1, np.round(np.diff(t) / 0.1))[:, None]  # a fix may be missing
    bad = np.hypot(*(step - usual).T) > limit
    step = np.where(bad[:, None], usual, step)
    return np.vstack([xy[:1], xy[0] + np.cumsum(step, axis=0)]), [round(float(x), 1) for x in t[1:][bad]]


class FlightPath:
    """Where the aircraft was: metres north, east and up from the first fix."""

    def __init__(self, gps: np.ndarray, att: Attitude):
        new = np.r_[True, np.any(np.diff(gps[:, 1:3], axis=0) != 0, axis=1)]  # each fix repeats for a few frames
        new[-1] = True
        t = gps[:, 0]
        north = (gps[:, 1] - gps[0, 1]) * 111320.0
        east = (gps[:, 2] - gps[0, 2]) * 111320.0 * math.cos(math.radians(gps[0, 1]))
        self.t = np.arange(t[0], t[-1] + 0.05, 0.1)
        k = np.exp(-0.5 * (np.arange(-9, 10) / 3.0) ** 2)  # 0.3 s
        k /= k.sum()

        def smooth(ft, v):
            return np.convolve(np.pad(np.interp(self.t, ft, v), 9, mode="edge"), k, "valid")

        xy, self.jumps = bridge_jumps(t[new], np.column_stack([north[new], east[new]]))
        self.pos = np.column_stack([smooth(t[new], xy[:, 0]), smooth(t[new], xy[:, 1]), smooth(t, gps[:, 3])])
        self._att = att

    @classmethod
    def of(cls, path: str) -> "FlightPath | None":
        att = Attitude.of(path)
        if not hasattr(att, "flight"):
            att.flight = cls(att.gps, att) if len(att.gps) > 20 else None
        return att.flight

    def at(self, t) -> np.ndarray:
        return np.column_stack([np.interp(t, self.t, self.pos[:, i]) for i in range(3)])

    def compass_offset(self) -> float | None:
        """Rough angle between the attitude data's north and true north: an FPV aircraft mostly flies nose first."""
        v = np.gradient(self.pos[:, :2], 0.1, axis=0)
        speed = np.hypot(v[:, 0], v[:, 1])
        fast = speed > 3
        if fast.sum() < 30:
            return None
        nose = np.radians([self._att.heading(t) for t in self.t[fast]])
        z = np.average(np.exp(1j * (np.arctan2(v[fast, 1], v[fast, 0]) - nose)), weights=speed[fast])
        return float(np.degrees(np.angle(z))) % 360 if abs(z) > 0.7 else None
