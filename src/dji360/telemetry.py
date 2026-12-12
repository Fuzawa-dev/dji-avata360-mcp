"""Per-frame attitude from the Avata 360's djmd ("CAM meta") protobuf stream.

Field paths were mapped by decoding the wire format without a schema:
  /3/3/2/1/3/{1..4}  camera attitude quaternion samples (w, x, y, z), ~66 per frame
  /3/4/14/4/{1..4}   aircraft attitude quaternion (w, x, y, z), one per frame
  /3/4/4/1/{2,3}     latitude, longitude (double), updated 10 times a second
  /3/4/5/1           height above takeoff, millimetres (float)
"""
from __future__ import annotations

import json
import math
import struct

import numpy as np

from . import media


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
    vals = {f: struct.unpack("<f", v)[0] for f, wt, v in _fields(msg) if wt == 5 and f in (1, 2, 3, 4)}
    if len(vals) == 4:
        return vals[1], vals[2], vals[3], vals[4]
    return None


def _packets(path: str) -> tuple[list[float], list[bytes]]:
    path = media.norm(path)
    r = media.run([media.FFPROBE, "-v", "error", "-select_streams", "d", "-show_entries",
                   "stream=index,codec_tag_string", "-of", "json", path], 60)
    streams = [s["index"] for s in json.loads(r.stdout).get("streams", []) if s.get("codec_tag_string") == "djmd"]
    if not streams:
        raise RuntimeError("no djmd metadata stream")
    idx = streams[0]
    r = media.run([media.FFPROBE, "-v", "error", "-select_streams", str(idx), "-show_entries",
                   "packet=pts_time,size", "-of", "csv=p=0", path], 120)
    rows = [l.split(",") for l in r.stdout.splitlines() if l.strip()]
    times = [float(a) for a, _ in rows]
    sizes = [int(b) for _, b in rows]
    raw = media.run([media.FFMPEG, "-v", "error", "-i", path, "-map", f"0:{idx}", "-c", "copy", "-f", "data", "-"],
                    300, binary=True).stdout
    out, o = [], 0
    for s in sizes:
        out.append(raw[o:o + s]); o += s
    return times, out


def attitude_series(path: str) -> dict:
    """Per-frame camera and aircraft quaternions (w,x,y,z) for an OSV or LRF."""
    src = media.sidecar(path, ".LRF") if path.lower().endswith(".osv") else None
    times, pkts = _packets(src or path)
    cam, ac, t_ok, gps = [], [], [], []
    for t, p in zip(times, pkts):
        try:
            cs = _sub(p, 3, 3, 2, 1, 3)
            q_c = _quat(cs[len(cs) // 2]) if cs else None
            qa = _sub(p, 3, 4, 14, 4)
            q_a = _quat(qa[0]) if qa else None
        except (ValueError, IndexError):
            continue
        if q_c and q_a:
            cam.append(q_c); ac.append(q_a); t_ok.append(t)
        fix = _position(p)
        if fix:
            gps.append((t, *fix))
    return {"t": np.array(t_ok), "cam": np.array(cam), "aircraft": np.array(ac), "gps": np.array(gps)}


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


class Attitude:
    """Camera attitude lookup for one clip, cached per file."""

    _cache: dict[str, "Attitude"] = {}

    def __init__(self, path: str):
        s = attitude_series(path)
        self.t = s["t"]
        self.cam = s["cam"]
        self.ref_heading = heading_deg(s["aircraft"][0]) if len(s["aircraft"]) else 0.0
        self.aircraft = s["aircraft"]
        self.gps = s["gps"]

    @classmethod
    def of(cls, path: str) -> "Attitude":
        key = media.norm(path).lower()
        if key not in cls._cache:
            cls._cache[key] = cls(path)
        return cls._cache[key]

    def cam_matrix(self, t: float) -> np.ndarray:
        i = int(np.clip(np.searchsorted(self.t, t), 0, len(self.t) - 1))
        return quat_to_mat(self.cam[i])

    def heading(self, t: float) -> float:
        i = int(np.clip(np.searchsorted(self.t, t), 0, len(self.t) - 1))
        return heading_deg(self.aircraft[i])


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

        self.pos = np.column_stack([smooth(t[new], north[new]), smooth(t[new], east[new]), smooth(t, gps[:, 3])])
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
