"""Multivariate log-log regression of cost on its drivers, numpy only, and scenarios through it.

    log cost_t = a + sum_k b_k log driver_k,t + month-of-year effects + u_t

In a log-log model each b_k is an elasticity: a 1% change in driver k moves cost by about b_k %.
Month-of-year dummies take the seasonality the drivers do not explain (a July maintenance shutdown,
a year-end), so it is not credited to a driver that happens to be seasonal too.

Monthly residuals are autocorrelated, so the ordinary OLS standard errors would be too small. The
covariance is Newey-West (HAC, Bartlett weights) with the usual small-sample correction n / (n - k):
the same as statsmodels' OLS(...).fit(cov_type="HAC", cov_kwds={"maxlags": L, "use_correction": True}).

A scenario moves driver k by a fraction d_k(t) against its base path. Through the elasticities the cost
moves by the factor exp(sum_k b_k log(1 + d_k(t))); its uncertainty comes from the coefficients'
covariance.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np


def newey_west_lags(n: int) -> int:
    """The usual rule of thumb, floor(4 (n / 100)^(2/9))."""
    return int(math.floor(4 * (n / 100.0) ** (2.0 / 9.0)))


@dataclass
class Regression:
    names: list            # driver names, in column order after the intercept
    coef: np.ndarray       # intercept, drivers, then the 11 month effects
    cov: np.ndarray        # HAC covariance of coef
    resid: np.ndarray
    fitted: np.ndarray     # log scale
    r2: float
    n: int
    k: int
    maxlags: int
    smear: float           # Duan's smearing factor: mean(exp(resid)), for levels from log predictions

    def elasticities(self, level: float = 0.95) -> list[dict]:
        z = NormalDist().inv_cdf(0.5 + level / 2)
        out = []
        for i, name in enumerate(self.names, start=1):
            b, se = float(self.coef[i]), float(math.sqrt(self.cov[i, i]))
            out.append({"driver": name, "elasticity": b, "se": se, "lo": b - z * se, "hi": b + z * se,
                        "z": b / se if se > 0 else math.nan})
        return out

    def scenario_factor(self, change: dict, level: float = 0.95) -> dict:
        """Cost factor for fractional driver changes {driver: d} (0.05 = +5%), with an interval from the
        elasticities' covariance, and each driver's own contribution."""
        x = np.zeros(len(self.coef))
        contrib = {}
        for i, name in enumerate(self.names, start=1):
            d = float(change.get(name, 0.0))
            x[i] = math.log1p(max(d, -0.95))
            contrib[name] = math.expm1(self.coef[i] * x[i])
        eta = float(x @ self.coef)
        sd = float(math.sqrt(max(x @ self.cov @ x, 0.0)))
        z = NormalDist().inv_cdf(0.5 + level / 2)
        return {"factor": math.exp(eta), "lo": math.exp(eta - z * sd), "hi": math.exp(eta + z * sd),
                "contrib": contrib}


def design(drivers: dict, names: list, month_of_year: np.ndarray) -> np.ndarray:
    """Columns: 1, log of each driver, and dummies for months 2..12 (January is the base)."""
    n = len(month_of_year)
    cols = [np.ones(n)] + [np.log(np.asarray(drivers[k], dtype=float)) for k in names]
    cols += [(month_of_year == m).astype(float) for m in range(2, 13)]
    return np.column_stack(cols)


def hac_covariance(X: np.ndarray, resid: np.ndarray, maxlags: int, correction: bool = True) -> np.ndarray:
    """(X'X)^-1 S (X'X)^-1 with S = sum over lags l <= L of w_l (G_l + G_l'), w_l = 1 - l / (L + 1),
    G_l = sum_t u_t x_t (u_{t-l} x_{t-l})'."""
    n, k = X.shape
    xu = X * resid[:, None]
    S = xu.T @ xu
    for lag in range(1, maxlags + 1):
        G = xu[lag:].T @ xu[:-lag]
        S += (1 - lag / (maxlags + 1)) * (G + G.T)
    if correction:
        S *= n / (n - k)
    bread = np.linalg.inv(X.T @ X)
    return bread @ S @ bread


def fit(cost: np.ndarray, drivers: dict, names: list, month_of_year: np.ndarray,
        maxlags: int | None = None) -> Regression:
    y = np.log(np.asarray(cost, dtype=float))
    X = design(drivers, names, month_of_year)
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    fitted = X @ coef
    resid = y - fitted
    n, k = X.shape
    L = newey_west_lags(n) if maxlags is None else int(maxlags)
    cov = hac_covariance(X, resid, L)
    r2 = 1 - float(resid @ resid) / float(((y - y.mean()) ** 2).sum())
    return Regression(list(names), coef, cov, resid, fitted, r2, n, k, L, float(np.mean(np.exp(resid))))


def ramp(knots: list, horizon: int) -> np.ndarray:
    """A driver path over 1..horizon months: linear from 0 at month 0 through the knots, which sit at
    1/4, 1/2, 3/4 and all of the horizon. Knots are fractions (0.05 = +5% against the base path)."""
    k = np.asarray(knots, dtype=float)
    at = np.linspace(0, horizon, len(k) + 1)
    return np.interp(np.arange(1, horizon + 1), at, np.r_[0.0, k])
