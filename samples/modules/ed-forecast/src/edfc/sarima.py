# Copied unchanged from samples/modules/cost-forecast/src/costfc/sarima.py (stratabi-dev commit bcb3593).
# Sample modules are self-contained, so each carries its own copy; keep the two in step by hand.
"""Seasonal ARIMA in numpy: exact maximum likelihood, order selection by AICc, forecasts with prediction
intervals and a holdout backtest. Generic: any regular series in (monthly by default), forecast out. It
knows nothing about costs, so another module can copy this one file (numpy and the standard library only).

The model, on y (or log y):

    phi(B) Phi(B^s) (1 - B)^d (1 - B^s)^D y_t = mu + theta(B) Theta(B^s) e_t,   e_t ~ N(0, sigma2)

B is the backshift operator and s the season length (12 for monthly data). mu is a mean when d + D = 0
and a drift (a steady trend) when d + D = 1; with more differencing it is left out.

How it is fitted, in four steps you can read below:
  1. difference y into w (d ordinary and D seasonal differences);
  2. multiply the AR and MA polynomials out to one ARMA model for w, and compute its autocovariances
     exactly (Brockwell and Davis, eq. 3.3.8 and 3.3.9);
  3. the exact Gaussian log-likelihood of w comes from the Cholesky factor of the Toeplitz covariance
     matrix; sigma2 and mu are concentrated out, so the optimiser only sees the ARMA coefficients,
     mapped onto the stationary and invertible region (Jones 1980), and a Nelder-Mead search finds them;
  4. forecasts are the exact conditional mean and covariance of future w given the past (the same
     Toeplitz matrix, one block larger), integrated back to y. Intervals come from that covariance.

statsmodels' SARIMAX(simple_differencing=True) maximises the same likelihood; tests/test_math.py checks
the parameters, the log-likelihood and the forecasts against it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache
from statistics import NormalDist

import numpy as np

ORDERS = [(0, 1, 1), (1, 1, 0), (1, 1, 1), (2, 1, 1), (0, 1, 2)]   # the fixed orders a caller may pick


# ------------------------------------------------------------------------------------ polynomials --
def _poly_mul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.convolve(a, b)


def _seasonal(coef: np.ndarray, s: int) -> np.ndarray:
    """[1, c1, c2] at lags s, 2s: the polynomial 1 + c1 B^s + c2 B^2s as a coefficient array."""
    out = np.zeros(len(coef) * s + 1)
    out[0] = 1.0
    out[s::s] = coef
    return out


def _difference_poly(d: int, D: int, s: int) -> np.ndarray:
    poly = np.array([1.0])
    for _ in range(d):
        poly = _poly_mul(poly, np.array([1.0, -1.0]))
    for _ in range(D):
        poly = _poly_mul(poly, _seasonal(np.array([-1.0]), s))
    return poly


def difference(y: np.ndarray, d: int, D: int, s: int) -> np.ndarray:
    """w_t = (1 - B)^d (1 - B^s)^D y_t, dropping the first d + D*s values."""
    w = np.asarray(y, dtype=float)
    for _ in range(d):
        w = w[1:] - w[:-1]
    for _ in range(D):
        w = w[s:] - w[:-s]
    return w


def constrain_stationary(x: np.ndarray) -> np.ndarray:
    """Map unconstrained reals to the coefficients of a stationary AR polynomial 1 - sum(phi_i B^i):
    partial autocorrelations r = x / sqrt(1 + x^2) in (-1, 1), then the Durbin-Levinson recursion
    (Jones 1980; the same map statsmodels uses)."""
    n = len(x)
    if n == 0:
        return np.zeros(0)
    r = x / np.sqrt(1.0 + x * x)
    y = np.zeros((n, n))
    for k in range(n):
        for i in range(k):
            y[k, i] = y[k - 1, i] + r[k] * y[k - 1, k - i - 1]
        y[k, k] = r[k]
    return -y[n - 1, :]


def unconstrain_stationary(phi: np.ndarray) -> np.ndarray:
    """Inverse of constrain_stationary (for starting values)."""
    n = len(phi)
    if n == 0:
        return np.zeros(0)
    y = np.zeros((n, n))
    y[n - 1, :] = -np.asarray(phi, dtype=float)
    for k in range(n - 1, 0, -1):
        for i in range(k):
            y[k - 1, i] = (y[k, i] - y[k, k] * y[k, k - i - 1]) / (1 - y[k, k] ** 2)
    r = np.clip(y.diagonal(), -0.999999, 0.999999)
    return r / np.sqrt(1.0 - r * r)


# --------------------------------------------------------------------------- ARMA autocovariance --
def arma_acovf(ar: np.ndarray, ma: np.ndarray, nobs: int) -> np.ndarray:
    """Autocovariances gamma(0..nobs-1) of an ARMA process with unit innovation variance.

    ar = [1, -phi_1, ..., -phi_p] and ma = [1, theta_1, ..., theta_q] are lag polynomials. The first
    m = max(p, q) + 1 values solve the linear system sum_i ar_i gamma(k - i) = sum_{j>=k} ma_j psi_{j-k}
    (k = 0..m-1, with gamma(-l) = gamma(l)); the rest follow gamma(k) = sum_i phi_i gamma(k - i)."""
    p, q = len(ar) - 1, len(ma) - 1
    m = max(p, q) + 1
    psi = np.zeros(m)                         # MA(infinity) weights, as many as the system needs
    psi[0] = 1.0
    for j in range(1, m):
        psi[j] = (ma[j] if j <= q else 0.0) - np.dot(ar[1:min(j, p) + 1], psi[j - 1::-1][:min(j, p)])
    arp = np.zeros(m)
    arp[:p + 1] = ar
    A = np.zeros((m, m))
    b = np.zeros(m)
    for k in range(m):
        A[k, :k + 1] = arp[:k + 1][::-1]
        A[k, 1:m - k] += arp[k + 1:m]
        b[k] = np.dot(ma[k:q + 1], psi[:max(q + 1 - k, 0)])
    g = np.linalg.solve(A, b).tolist()
    phi = [(-c, i) for i, c in enumerate(ar[1:].tolist(), start=1) if c != 0.0]   # the nonzero AR lags
    for k in range(m, nobs):                  # plain floats: faster than numpy for these short sums
        g.append(sum(c * g[k - i] for c, i in phi))
    return np.array(g[:nobs])


@lru_cache(maxsize=16)
def _toeplitz_index(n: int) -> np.ndarray:
    i = np.arange(n)
    return np.abs(i[:, None] - i[None, :])


# --------------------------------------------------------------------------------------- the model --
@dataclass
class Spec:
    order: tuple            # (p, d, q)
    seasonal: tuple         # (P, D, Q, s); (0, 0, 0, s) for none

    @property
    def k_arma(self) -> int:
        p, _, q = self.order
        P, _, Q, _ = self.seasonal
        return p + q + P + Q

    @property
    def drift(self) -> bool:
        """Whether mu is estimated: a mean (d + D = 0) or a drift (d + D = 1)."""
        return self.order[1] + self.seasonal[1] <= 1

    def label(self) -> str:
        p, d, q = self.order
        P, D, Q, s = self.seasonal
        text = f"SARIMA({p},{d},{q})" + (f"({P},{D},{Q}){s}" if (P, D, Q) != (0, 0, 0) else "")
        if not self.drift:
            return text
        return text + (" with drift" if self.order[1] + self.seasonal[1] == 1 else " with mean")


def _split(spec: Spec, x: np.ndarray):
    """Unconstrained vector -> (phi, theta, Phi, Theta), stationary and invertible."""
    p, _, q = spec.order
    P, _, Q, _ = spec.seasonal
    i = 0
    phi = constrain_stationary(x[i:i + p]); i += p
    theta = -constrain_stationary(-x[i:i + q]); i += q
    Phi = constrain_stationary(x[i:i + P]); i += P
    Theta = -constrain_stationary(-x[i:i + Q])
    return phi, theta, Phi, Theta


def lag_polynomials(spec: Spec, phi, theta, Phi, Theta):
    """The ARMA model of w, multiplied out: ar = phi(B) Phi(B^s), ma = theta(B) Theta(B^s)."""
    s = spec.seasonal[3]
    ar = _poly_mul(np.r_[1.0, -np.asarray(phi)], _seasonal(-np.asarray(Phi), s))
    ma = _poly_mul(np.r_[1.0, np.asarray(theta)], _seasonal(np.asarray(Theta), s))
    return ar, ma


def _profile(w: np.ndarray, ar: np.ndarray, ma: np.ndarray, drift: bool):
    """Exact log-likelihood of w with sigma2 (and mu) concentrated out. Returns (loglik, sigma2, mu, L)."""
    n = len(w)
    gamma = arma_acovf(ar, ma, n)
    L = np.linalg.cholesky(gamma[_toeplitz_index(n)])
    zw = np.linalg.solve(L, w)
    mu = 0.0
    if drift:
        z1 = np.linalg.solve(L, np.ones(n))
        mu = float(z1 @ zw / (z1 @ z1))
        zw = zw - mu * z1
    sigma2 = float(zw @ zw / n)
    loglik = -0.5 * n * (math.log(2 * math.pi) + math.log(sigma2) + 1.0) - float(np.sum(np.log(np.diag(L))))
    return loglik, sigma2, mu, L


def loglike(w: np.ndarray, spec: Spec, phi, theta, Phi, Theta, sigma2: float, mu: float = 0.0) -> float:
    """Exact Gaussian log-likelihood of the differenced series at given parameters (for the cross-check)."""
    ar, ma = lag_polynomials(spec, phi, theta, Phi, Theta)
    n = len(w)
    gamma = sigma2 * arma_acovf(ar, ma, n)
    L = np.linalg.cholesky(gamma[_toeplitz_index(n)])
    z = np.linalg.solve(L, np.asarray(w) - mu)
    return float(-0.5 * n * math.log(2 * math.pi) - np.sum(np.log(np.diag(L))) - 0.5 * z @ z)


# ------------------------------------------------------------------------------------- optimiser --
def nelder_mead(f, x0: np.ndarray, step: float = 0.5, xatol: float = 1e-4, fatol: float = 1e-7,
                max_evals: int = 3000) -> tuple[np.ndarray, float]:
    """Minimise f from x0 with the Nelder-Mead simplex (standard coefficients 1, 2, 0.5, 0.5)."""
    n = len(x0)
    simplex = [np.asarray(x0, dtype=float)]
    for i in range(n):
        x = simplex[0].copy()
        x[i] += step
        simplex.append(x)
    values = [f(x) for x in simplex]
    evals = n + 1
    while evals < max_evals:
        order = np.argsort(values)
        simplex = [simplex[i] for i in order]
        values = [values[i] for i in order]
        if (max(np.max(np.abs(x - simplex[0])) for x in simplex[1:]) <= xatol
                and max(abs(v - values[0]) for v in values[1:]) <= fatol):
            break
        centroid = np.mean(simplex[:-1], axis=0)
        xr = centroid + (centroid - simplex[-1]); fr = f(xr); evals += 1
        if fr < values[0]:
            xe = centroid + 2.0 * (centroid - simplex[-1]); fe = f(xe); evals += 1
            simplex[-1], values[-1] = (xe, fe) if fe < fr else (xr, fr)
        elif fr < values[-2]:
            simplex[-1], values[-1] = xr, fr
        else:
            if fr < values[-1]:
                xc = centroid + 0.5 * (xr - centroid)          # outside contraction
            else:
                xc = centroid + 0.5 * (simplex[-1] - centroid)  # inside contraction
            fc = f(xc); evals += 1
            if fc < min(fr, values[-1]):
                simplex[-1], values[-1] = xc, fc
            else:                                              # shrink towards the best point
                simplex = [simplex[0]] + [simplex[0] + 0.5 * (x - simplex[0]) for x in simplex[1:]]
                values = [values[0]] + [f(x) for x in simplex[1:]]
                evals += n
    best = int(np.argmin(values))
    return simplex[best], values[best]


# ------------------------------------------------------------------------------------------ fitting --
@dataclass
class Fit:
    spec: Spec
    phi: np.ndarray
    theta: np.ndarray
    Phi: np.ndarray
    Theta: np.ndarray
    sigma2: float
    mu: float
    loglik: float
    n_used: int
    y: np.ndarray = field(repr=False)          # the (transformed) series the model was fitted on
    x: np.ndarray = field(repr=False, default=None)   # the optimiser's (unconstrained) coefficients

    @property
    def k(self) -> int:                         # estimated parameters, sigma2 and drift included
        return self.spec.k_arma + 1 + (1 if self.spec.drift else 0)

    @property
    def aic(self) -> float:
        return -2 * self.loglik + 2 * self.k

    @property
    def aicc(self) -> float:
        k, n = self.k, self.n_used
        return self.aic + (2 * k * (k + 1) / (n - k - 1) if n - k - 1 > 0 else math.inf)

    def params(self) -> dict:
        return {"ar": self.phi.tolist(), "ma": self.theta.tolist(), "seasonal_ar": self.Phi.tolist(),
                "seasonal_ma": self.Theta.tolist(), "sigma2": self.sigma2, "drift": self.mu}


def fit(y: np.ndarray, order=(0, 1, 1), seasonal=(0, 1, 1, 12), x0=None) -> Fit:
    """Maximum likelihood fit of one SARIMA order to y. x0: optional starting point (unconstrained)."""
    spec = Spec(tuple(order), tuple(seasonal))
    y = np.asarray(y, dtype=float)
    w = difference(y, spec.order[1], spec.seasonal[1], spec.seasonal[3])
    if len(w) < spec.k_arma + 8:
        raise ValueError(f"{len(y)} values are too few for {spec.label()}")

    def objective(x):
        try:
            return -_profile(w, *lag_polynomials(spec, *_split(spec, x)), spec.drift)[0]
        except (np.linalg.LinAlgError, ValueError, FloatingPointError):
            return 1e12

    x = np.zeros(spec.k_arma) if x0 is None else np.asarray(x0, dtype=float)
    if spec.k_arma:
        x, _ = nelder_mead(objective, x)
    parts = _split(spec, x)
    ll, sigma2, mu, _ = _profile(w, *lag_polynomials(spec, *parts), spec.drift)
    return Fit(spec, *parts, sigma2=sigma2, mu=mu, loglik=ll, n_used=len(w), y=y, x=x)


def _start(prev: Fit | None, pqPQ: tuple) -> np.ndarray | None:
    """Warm start for (p, q, P, Q) from a fitted neighbour: keep its coefficients, pad new lags with 0.
    In the partial-autocorrelation parameters a 0 added at the end leaves the polynomial unchanged."""
    if prev is None:
        return None
    p0, q0 = prev.spec.order[0], prev.spec.order[2]
    P0, Q0 = prev.spec.seasonal[0], prev.spec.seasonal[2]
    blocks, i = [], 0
    for size in (p0, q0, P0, Q0):
        blocks.append(prev.x[i:i + size])
        i += size
    return np.concatenate([np.r_[b[:n], np.zeros(max(0, n - len(b)))] for b, n in zip(blocks, pqPQ)])


def select(y: np.ndarray, seasonal: bool = True, s: int = 12, order=None,
           max_pq: int = 2, max_PQ: int = 1) -> tuple[Fit, list[dict]]:
    """Choose the SARIMA order by AICc with the stepwise search of Hyndman and Khandakar (2008), with d = 1
    and, with seasonality, D = 1: fit four starting models, then keep moving to the best neighbour
    (p, q, P or Q one up or down, or p and q together) while AICc improves. With `order` given, fit
    that order (with a seasonal MA(1) when seasonal). Returns the best fit and the table of tries."""
    D = 1 if seasonal else 0
    d = order[1] if order is not None else 1
    tried: dict = {}
    fits: dict = {}

    def attempt(key, prev=None):
        if key in tried:
            return fits.get(key)
        p, q, P, Q = key
        try:
            f = fit(y, (p, d, q), (P, D, Q, s), x0=_start(prev, key))
        except (ValueError, np.linalg.LinAlgError):
            tried[key] = None
            return None
        tried[key] = {"model": f.spec.label(), "aicc": f.aicc, "loglik": f.loglik, "k": f.k}
        fits[key] = f
        return f

    if order is not None:
        best = attempt((order[0], order[2], 0, 1 if seasonal else 0))
    else:
        starts = [(2, 2, 1, 1), (0, 0, 0, 0), (1, 0, 1, 0), (0, 1, 0, 1)] if seasonal else \
                 [(2, 2, 0, 0), (0, 0, 0, 0), (1, 0, 0, 0), (0, 1, 0, 0)]
        for key in starts:
            attempt(key)
        best = min(fits.values(), key=lambda f: f.aicc, default=None)
        moved = best is not None
        while moved:
            moved = False
            p, q = best.spec.order[0], best.spec.order[2]
            P, Q = best.spec.seasonal[0], best.spec.seasonal[2]
            steps = [(1, 0, 0, 0), (-1, 0, 0, 0), (0, 1, 0, 0), (0, -1, 0, 0), (1, 1, 0, 0), (-1, -1, 0, 0)]
            if seasonal:
                steps += [(0, 0, 1, 0), (0, 0, -1, 0), (0, 0, 0, 1), (0, 0, 0, -1)]
            for dp, dq, dP, dQ in steps:
                key = (p + dp, q + dq, P + dP, Q + dQ)
                if not (0 <= key[0] <= max_pq and 0 <= key[1] <= max_pq and 0 <= key[2] <= max_PQ
                        and 0 <= key[3] <= max_PQ):
                    continue
                f = attempt(key, prev=best)
                if f is not None and f.aicc < best.aicc - 1e-9:
                    best, moved = f, True
                    break
    if best is None:
        raise ValueError("no SARIMA candidate could be fitted")
    table = sorted((r for r in tried.values() if r), key=lambda r: r["aicc"])
    return best, table


# ---------------------------------------------------------------------------------------- forecasts --
def forecast_moments(f: Fit, horizon: int) -> tuple[np.ndarray, np.ndarray]:
    """Mean and covariance of y_{n+1..n+h} (on the fitted scale) given everything observed.

    For w (differenced) this is the exact Gaussian conditional distribution:
        mean = mu + G_fp G_pp^-1 (w - mu),   cov = sigma2 (G_ff - G_fp G_pp^-1 G_pf)
    with G the Toeplitz autocovariance matrix of past and future w. Undoing the differences is linear,
    y_future = M w_future + b, so mean_y = M mean_w + b and cov_y = M cov_w M'."""
    spec, y = f.spec, f.y
    d, D, s = spec.order[1], spec.seasonal[1], spec.seasonal[3]
    w = difference(y, d, D, s)
    n, h = len(w), int(horizon)
    ar, ma = lag_polynomials(spec, f.phi, f.theta, f.Phi, f.Theta)
    gamma = arma_acovf(ar, ma, n + h)
    G = gamma[_toeplitz_index(n + h)]
    L = np.linalg.cholesky(G[:n, :n])
    A = np.linalg.solve(L, G[:n, n:])                 # L^-1 G_pf
    z = np.linalg.solve(L, w - f.mu)
    mean_w = f.mu + A.T @ z
    cov_w = f.sigma2 * (G[n:, n:] - A.T @ A)

    # integrate: y_t = w_t - sum_{k>=1} c_k y_{t-k}, with c the differencing polynomial
    c = _difference_poly(d, D, s)
    K = len(c) - 1
    M = np.zeros((h, h))
    b = np.zeros(h)
    hist = list(y[-K:]) if K else []
    for i in range(h):
        M[i, i] = 1.0
        for k in range(1, K + 1):
            j = i - k
            if j >= 0:
                M[i] -= c[k] * M[j]
                b[i] -= c[k] * b[j]
            else:
                b[i] -= c[k] * hist[K + j]
    return M @ mean_w + b, M @ cov_w @ M.T


@dataclass
class Forecast:
    fit: Fit
    mean: np.ndarray          # on the original scale (the median when log=True)
    lo: np.ndarray
    hi: np.ndarray
    level: float
    log: bool
    mean_t: np.ndarray = field(repr=False)   # on the fitted scale
    cov_t: np.ndarray = field(repr=False)

    def total_interval(self, level: float | None = None, draws: int = 4000, seed: int = 7) -> tuple:
        """Median and interval of the SUM over the horizon: a sum of correlated forecasts has no closed
        form on the log scale, so it is simulated from the joint forecast distribution (seeded)."""
        level = self.level if level is None else level
        rng = np.random.default_rng(seed)
        sims = rng.multivariate_normal(self.mean_t, self.cov_t, size=draws, method="cholesky")
        totals = np.exp(sims).sum(axis=1) if self.log else sims.sum(axis=1)
        a = (1 - level) / 2
        return float(np.median(totals)), float(np.quantile(totals, a)), float(np.quantile(totals, 1 - a))


def z_value(level: float) -> float:
    return NormalDist().inv_cdf(0.5 + level / 2)


def forecast(y: np.ndarray, horizon: int = 12, level: float = 0.95, seasonal: bool = True, s: int = 12,
             order=None, log: bool = True) -> Forecast:
    """Fit (selecting the order unless one is given) and forecast `horizon` steps with a `level` interval.
    With log=True the model is fitted to log y: the forecast is the median and the interval is
    asymmetric, which suits costs (positive, with variation that grows with the level)."""
    y = np.asarray(y, dtype=float)
    if log and np.any(y <= 0):
        raise ValueError("log=True needs a positive series")
    yt = np.log(y) if log else y
    f, _ = select(yt, seasonal=seasonal, s=s, order=order)
    mean_t, cov_t = forecast_moments(f, horizon)
    sd = np.sqrt(np.maximum(np.diag(cov_t), 0))
    z = z_value(level)
    lo_t, hi_t = mean_t - z * sd, mean_t + z * sd
    back = np.exp if log else (lambda v: v)
    return Forecast(f, back(mean_t), back(lo_t), back(hi_t), level, log, mean_t, cov_t)


def backtest(y: np.ndarray, holdout: int = 12, level: float = 0.95, seasonal: bool = True, s: int = 12,
             order=None, log: bool = True) -> dict:
    """Hold out the last `holdout` values, fit on the rest with the same procedure (order selection
    included), forecast the holdout and score it. Seasonal naive (the value a season earlier) is the
    benchmark a model has to beat."""
    y = np.asarray(y, dtype=float)
    train, test = y[:-holdout], y[-holdout:]
    fc = forecast(train, holdout, level, seasonal, s, order, log)
    naive = y[-holdout - s:-s] if len(y) >= holdout + s else np.full(holdout, train[-1])
    ape = np.abs(fc.mean - test) / np.abs(test)
    return {"forecast": fc, "actual": test, "naive": naive,
            "mape": float(100 * np.mean(ape)),
            "mape_naive": float(100 * np.mean(np.abs(naive - test) / np.abs(test))),
            "coverage": float(np.mean((test >= fc.lo) & (test <= fc.hi))),
            "model": fc.fit.spec.label()}


def parse_order(value) -> tuple | None:
    """'auto' -> None; '1,1,1', '(1,1,1)' or [1, 1, 1] -> (1, 1, 1), only from ORDERS."""
    if value is None or (isinstance(value, str) and value.strip().lower() in ("", "auto")):
        return None
    if isinstance(value, str):
        parts = [p for p in value.replace("(", "").replace(")", "").split(",") if p.strip()]
    else:
        parts = list(value)
    try:
        order = tuple(int(p) for p in parts)
    except (TypeError, ValueError):
        return None
    return order if order in ORDERS else None
