"""Reservoir Lab: one synthetic undersaturated oil reservoir, produced at a target rate, with decline curve
analysis and economics. Field units (STB, STB/d, psi, bbl, USD). Deterministic. All data is synthetic.

Reservoir (tank / material balance, one well):
  Above the bubble point  Np = N * ct * (pi - p)            (oil expansion and rock/water compressibility)
  Below the bubble point  Np = Np_b + N * c_sg * (pb - p)   (solution gas drive, one effective compressibility)
  Productivity            q_max = J * k(p) * (p - p_wf_min), with k(p) = 1 above pb and max(0.2, p/pb) below
  Policy                  hold the target rate while deliverable (plateau), then decline at p_wf_min
  Time                    monthly steps, 30.4375 days, 30 years; production stops at the economic limit
Bo is taken as 1 (N is stock-tank oil, ct is on that basis); no water, no gas handling, no interference.
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

MONTH_D = 30.4375
HORIZON = 360  # months (30 years)

FIELD = {"ooip": 50.0e6, "p_init": 4500.0, "p_bubble": 3000.0, "ct": 1.5e-5, "c_sg": 5.0e-5,
         "j": 1.2, "pwf_min": 500.0}

RATES = [500, 1000, 1500, 2000, 2500, 3000]          # the six scenarios
GRID = list(range(300, 3501, 100))                    # the NPV-versus-rate curve
DEFAULT = {"price": 70.0, "discount": 10.0, "opex_var": 12.0, "opex_fixed": 120.0, "rate": 2000}
LIMITS = {"price": (20.0, 200.0), "discount": (0.0, 30.0), "opex_var": (0.0, 60.0),
          "opex_fixed": (0.0, 500.0)}

ROYALTY = 0.20                  # royalty and production taxes, share of revenue
CAPEX_WELL = 25.0e6             # drill and complete, independent of rate
CAPEX_FAC_BASE = 10.0e6          # facility: fixed part
CAPEX_FAC_LIN = 8000.0          # USD per STB/d of capacity
CAPEX_FAC_QUAD = 2.0            # USD per (STB/d)^2, the larger the plant the dearer each barrel of capacity
DCA_HISTORY_MONTHS = 60         # "observed" months after the decline starts
NOISE = 0.04                    # lognormal noise on the observed rate


def capex(rate: float) -> float:
    return CAPEX_WELL + CAPEX_FAC_BASE + CAPEX_FAC_LIN * rate + CAPEX_FAC_QUAD * rate * rate


def pressure(np_stb: float) -> float:
    n, ct, csg = FIELD["ooip"], FIELD["ct"], FIELD["c_sg"]
    pi, pb = FIELD["p_init"], FIELD["p_bubble"]
    a = n * ct
    np_b = a * (pi - pb)
    if np_stb <= np_b:
        return pi - np_stb / a
    return max(pb - (np_stb - np_b) / (n * csg), 0.0)


def deliverability(p: float) -> float:
    pb = FIELD["p_bubble"]
    k = 1.0 if p >= pb else max(0.2, p / pb)
    return max(0.0, FIELD["j"] * k * (p - FIELD["pwf_min"]))


def econ_limit(econ: dict) -> float:
    """Rate (STB/d) below which a month's operating cash flow is negative."""
    margin = econ["price"] * (1 - ROYALTY) - econ["opex_var"]
    if margin <= 0:
        return math.inf
    return econ["opex_fixed"] * 1000.0 / (MONTH_D * margin)


def simulate(rate: float, q_lim: float) -> dict:
    """Monthly production at a target rate until the economic limit or the horizon."""
    q, p_arr, cum, plateau = [], [], [], []
    np_ = 0.0
    for _ in range(HORIZON):
        p = pressure(np_)
        qmax = deliverability(p)
        on_plateau = qmax >= rate
        rate_now = rate if on_plateau else qmax
        if rate_now < q_lim:
            break
        np_ += rate_now * MONTH_D
        q.append(rate_now)
        p_arr.append(p)
        cum.append(np_)
        plateau.append(on_plateau)
    q = np.array(q)
    n = len(q)
    # the plateau is the unbroken run from month 0
    run = 0
    for flag in plateau:
        if not flag:
            break
        run += 1
    return {"rate": float(rate), "q": q, "p": np.array(p_arr), "cum": np.array(cum), "months": n,
            "plateau_months": run, "eur": float(cum[-1]) if n else 0.0}


def cashflow(sim: dict, econ: dict) -> dict:
    """Monthly cash flow: month 0 is capex, months 1.. are production months."""
    n = sim["months"]
    vol = sim["q"] * MONTH_D
    revenue = vol * econ["price"]
    royalty = ROYALTY * revenue
    opex = vol * econ["opex_var"] + econ["opex_fixed"] * 1000.0
    net = revenue - royalty - opex
    cap = capex(sim["rate"])
    cf = np.concatenate([[-cap], net])
    months = np.arange(n + 1)
    r = econ["discount"] / 100.0
    df = (1.0 + r) ** (-months / 12.0)
    disc = cf * df
    cum = np.cumsum(cf)
    cum_disc = np.cumsum(disc)
    pay = np.nonzero(cum >= 0)[0]
    return {"cf": cf, "cum": cum, "cum_disc": cum_disc, "npv": float(cum_disc[-1]), "capex": cap,
            "payback_years": float(pay[0] / 12.0) if len(pay) else float("nan"),
            "irr_pct": irr_pct(cf), "revenue": float(revenue.sum()), "opex": float(opex.sum()),
            "royalty": float(royalty.sum())}


def irr_pct(cf: np.ndarray) -> float:
    """Annual effective IRR, by bisection on the monthly rate; NaN when the flows never turn positive."""
    if cf.sum() <= 0 or cf[0] >= 0:
        return float("nan")
    m = np.arange(len(cf))

    def f(rm: float) -> float:
        return float(np.sum(cf * (1.0 + rm) ** (-m)))

    lo, hi = 0.0, 1.0
    if f(hi) > 0:
        return float("nan")
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if f(mid) > 0:
            lo = mid
        else:
            hi = mid
    return 100.0 * ((1.0 + 0.5 * (lo + hi)) ** 12 - 1.0)


# ------------------------------------------------------------------------------------- scenario sets --
def econ_key(econ: dict) -> tuple:
    return (round(econ["price"], 4), round(econ["discount"], 4), round(econ["opex_var"], 4),
            round(econ["opex_fixed"], 4))


@lru_cache(maxsize=64)
def _run_cached(key: tuple, rate: int) -> tuple:
    econ = dict(zip(("price", "discount", "opex_var", "opex_fixed"), key))
    q_lim = econ_limit(econ)
    sim = simulate(rate, q_lim)
    return sim, cashflow(sim, econ)


def run(econ: dict, rate: int) -> tuple:
    return _run_cached(econ_key(econ), int(rate))


def summary(econ: dict, rate: int) -> dict:
    sim, cf = run(econ, rate)
    n = sim["months"]
    return {
        "rate": int(rate), "plateau_years": sim["plateau_months"] / 12.0,
        "eur_mmstb": sim["eur"] / 1e6, "rf_pct": 100.0 * sim["eur"] / FIELD["ooip"],
        "life_years": n / 12.0, "capex_musd": cf["capex"] / 1e6, "npv_musd": cf["npv"] / 1e6,
        "irr_pct": cf["irr_pct"], "payback_years": cf["payback_years"],
        "p_end": float(sim["p"][-1]) if n else FIELD["p_init"],
    }


def best_rate(econ: dict) -> dict:
    rows = [summary(econ, r) for r in GRID]
    return max(rows, key=lambda r: r["npv_musd"])


# ----------------------------------------------------------------------------------- decline analysis --
def arps(t, qi: float, di: float, b: float):
    """Arps rate, t in years, di nominal per year, b in [0, 1]."""
    t = np.asarray(t, dtype=float)
    if b < 1e-6:
        return qi * np.exp(-di * t)
    return qi / (1.0 + b * di * t) ** (1.0 / b)


def _best_on_grid(t, q, bs, ds):
    best = None
    for b in bs:
        if b < 1e-6:
            f = np.exp(-np.outer(ds, t))
        else:
            f = (1.0 + b * np.outer(ds, t)) ** (-1.0 / b)
        qi = (f * q).sum(1) / (f * f).sum(1)
        sse = ((qi[:, None] * f - q) ** 2).sum(1)
        i = int(np.argmin(sse))
        if best is None or sse[i] < best[0]:
            best = (float(sse[i]), float(qi[i]), float(ds[i]), float(b))
    return best


def fit_arps(t, q, kind: str) -> dict:
    """Least-squares Arps fit (rate space). kind: exponential (b=0), harmonic (b=1), hyperbolic (b in [0,1])."""
    t = np.asarray(t, dtype=float)
    q = np.asarray(q, dtype=float)
    bs = {"exponential": [0.0], "harmonic": [1.0], "hyperbolic": list(np.linspace(0.0, 1.0, 41))}[kind]
    best = _best_on_grid(t, q, bs, np.logspace(-3, 1.3, 260))
    for _ in range(2):  # refine around the best
        sse, qi, di, b = best
        bs2 = bs if len(bs) == 1 else [x for x in np.linspace(max(0.0, b - 0.05), min(1.0, b + 0.05), 21)]
        best = _best_on_grid(t, q, bs2, np.linspace(di * 0.8, di * 1.25, 160))
    sse, qi, di, b = best
    sst = float(((q - q.mean()) ** 2).sum())
    return {"kind": kind, "qi": qi, "di": di, "b": b, "sse": sse, "r2": 1.0 - sse / sst if sst > 0 else float("nan")}


def eff_decline_pct(di: float, b: float) -> float:
    """Effective annual decline at t = 0."""
    if b < 1e-6:
        return 100.0 * (1.0 - math.exp(-di))
    return 100.0 * (1.0 - (1.0 + b * di) ** (-1.0 / b))


def dca(econ: dict, rate: int) -> dict:
    """An 'observed' history from the model, noise added, Arps fits to its decline segment and forecasts."""
    sim, _ = run(econ, rate)
    q_lim = econ_limit(econ)
    n = sim["months"]
    q = sim["q"]
    start = None
    for i in range(n):
        if q[i] < 0.995 * rate:
            start = i
            break
    note = ""
    if start is None:
        note = "no decline within the horizon: the last 5 years are fitted"
        start = max(0, n - DCA_HISTORY_MONTHS)
    elif start + 12 > n:
        start = max(0, n - 12)
    end = min(n, start + DCA_HISTORY_MONTHS)
    rng = np.random.default_rng(20261203)
    noise = np.exp(rng.normal(0.0, NOISE, size=n) - 0.5 * NOISE ** 2)
    obs = q * noise
    t_seg = (np.arange(start, end) - start) / 12.0
    q_seg = obs[start:end]
    fits = {k: fit_arps(t_seg, q_seg, k) for k in ("exponential", "hyperbolic", "harmonic")}
    cum_before = float(np.sum(obs[:start]) * MONTH_D)
    cum_seg = float(np.sum(q_seg) * MONTH_D)
    out = {"sim": sim, "start": start, "end": end, "obs": obs, "fits": fits, "note": note, "q_lim": q_lim}
    # forecasts to the economic limit, capped at the model horizon
    horizon_m = HORIZON - start
    tt = np.arange(0, horizon_m) / 12.0
    fc = {}
    for k, f in fits.items():
        qf = arps(tt, f["qi"], f["di"], f["b"])
        stop = np.nonzero(qf < q_lim)[0]
        m = int(stop[0]) if len(stop) else len(qf)
        qf = qf[:m]
        f["eur_mmstb"] = (cum_before + float(qf.sum()) * MONTH_D) / 1e6
        f["eff_decline_pct"] = eff_decline_pct(f["di"], f["b"])
        f["limit_years"] = (start + m) / 12.0
        fc[k] = qf
    out["forecast"] = fc
    out["t_fc"] = tt
    out["cum_before_decline"] = cum_before
    out["cum_in_window"] = cum_seg
    return out
