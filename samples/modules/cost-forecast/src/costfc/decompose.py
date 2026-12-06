"""Classical seasonal decomposition, numpy only: y = trend x seasonal x residual (multiplicative).

  trend     a centred moving average over one season (2 x 12 for monthly data), with the half season
            lost at each end extrapolated by a straight line fitted to the season next to it
  seasonal  the average detrended value for each position in the season, scaled to average 1
  residual  what is left: y / (trend x seasonal)

The same procedure as statsmodels' seasonal_decompose(model="multiplicative", extrapolate_trend="freq");
tests/test_math.py checks it value for value.
"""
from __future__ import annotations

import numpy as np


def _centred_ma(y: np.ndarray, s: int) -> np.ndarray:
    if s % 2 == 0:
        w = np.r_[0.5, np.ones(s - 1), 0.5] / s
    else:
        w = np.ones(s) / s
    half = len(w) // 2
    out = np.full(len(y), np.nan)
    out[half:len(y) - half] = np.convolve(y, w, mode="valid")
    return out


def _extend(trend: np.ndarray, npoints: int) -> np.ndarray:
    """Fill the NaN ends with a least-squares line through the npoints values next to each end."""
    ok = np.flatnonzero(~np.isnan(trend))
    front, back = ok[0], ok[-1]
    out = trend.copy()
    stop = min(front + npoints, back)
    k, c = np.polyfit(np.arange(front, stop), trend[front:stop], 1)
    out[:front] = k * np.arange(front) + c
    start = max(front, back - npoints)
    k, c = np.polyfit(np.arange(start, back), trend[start:back], 1)
    out[back + 1:] = k * np.arange(back + 1, len(trend)) + c
    return out


def decompose(y: np.ndarray, s: int = 12) -> dict:
    """{"trend", "seasonal", "residual"} arrays the length of y, multiplicative."""
    y = np.asarray(y, dtype=float)
    if len(y) < 2 * s:
        raise ValueError(f"a decomposition needs two full seasons ({2 * s} values)")
    trend = _extend(_centred_ma(y, s), s)
    detrended = y / trend
    means = np.array([np.nanmean(detrended[i::s]) for i in range(s)])
    means /= means.mean()
    seasonal = np.tile(means, len(y) // s + 1)[:len(y)]
    return {"trend": trend, "seasonal": seasonal, "residual": y / (trend * seasonal)}
