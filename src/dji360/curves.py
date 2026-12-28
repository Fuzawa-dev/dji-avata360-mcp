"""Time remapping for a virtual camera. This never retimes source video."""
from __future__ import annotations

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator


class MotionCurve(BaseModel):
    """Bezier timing handles between (0, 0) and (1, 1). X is time, Y is progress."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True, frozen=True)
    x1: float = Field(.38, ge=0, le=1)
    y1: float = Field(.06, ge=0, le=1)
    x2: float = Field(.62, ge=0, le=1)
    y2: float = Field(.94, ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self):
        if self.x1 > self.x2 or self.y1 > self.y2:
            raise ValueError("curve handles must satisfy x1 <= x2 and y1 <= y2")
        return self


def _bezier(t: np.ndarray, a: float, b: float) -> np.ndarray:
    return t * (3 * (1 - t) * ((1 - t) * a + t * b) + t * t)


def progress(u: np.ndarray, curve: MotionCurve) -> np.ndarray:
    """Evaluate Y(X⁻¹(u)), including vertical handles and repeated endpoints."""
    x = np.clip(np.asarray(u, dtype=float), 0, 1)
    if curve.x1 == curve.y1 and curve.x2 == curve.y2:
        return x
    # Invert the monotone time axis. Bisection stays stable even when dX/dt is zero.
    lo, hi = np.zeros_like(x), np.ones_like(x)
    for _ in range(32):
        t = (lo + hi) / 2
        left = _bezier(t, curve.x1, curve.x2) < x
        lo, hi = np.where(left, t, lo), np.where(left, hi, t)
    y = _bezier((lo + hi) / 2, curve.y1, curve.y2)
    return np.where((x == 0) | (x == 1), x, y)
