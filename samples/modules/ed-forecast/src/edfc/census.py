"""From arrivals to beds: forecast ED arrivals with SARIMA, turn them into admissions and the midnight bed
census through the length-of-stay distribution, and count the days over a threshold. numpy only.

  1. Arrivals. Daily arrivals are divided by an annual index (the flu season: the average ratio of each
     day of the year to a 365-day moving average, smoothed) and a holiday factor, and the last 182 days
     of that adjusted series get a SARIMA with a weekly season (sarima.py, s = 7, order by AICc). The
     forecast and its joint covariance are put back on the calendar: times the annual index, the
     holiday factor and the surge scenario.
  2. Admissions. Each simulated day of arrivals is thinned by the admission rate of the last 56 days. That
     rate is itself uncertain: each path draws it with the spread by which such a rate has missed the
     following fortnight over the past year. Elective admissions follow their weekday pattern of the last
     8 weeks, with Poisson spread.
  3. Census. A patient admitted on day j is still in a bed at midnight of day j + m with probability
     K[m], from a lognormal length of stay fitted to the last year's completed stays (by kind) and the
     hour of day patients are admitted. Patients already in beds stay with the conditional probability
     S(e + t) / S(e), e being the time they have already spent. The census is the sum, with binomial
     spread around it.
  4. Threshold. Over many simulated paths (seeded), the share above threshold x beds is the probability
     that a day is over; their sum is the expected number of days over.

What a run of this model does not know: who will arrive (only how many), a change in the admission rate
during a flu wave beyond the last four weeks, or beds closed for staffing. Those are what the scenario
controls are for.
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

import hospital
import sarima

FIT_DAYS = 182            # SARIMA window
ADMIT_DAYS = 56           # admission rate window
ELECTIVE_WEEKS = 8
LOS_WINDOW = (425, 60)    # fit length of stay on stays admitted between 425 and 60 days before the origin
DRAWS = 1000


# ------------------------------------------------------------------------------- calendar effects --
def _dates(first_index: int, n: int) -> list:
    return [hospital.START + dt.timedelta(days=int(first_index + i)) for i in range(n)]


def _doy(d: dt.date) -> int:
    """Day of year, 1..365, with 29 February folded into 28 February."""
    if d.month == 2 and d.day == 29:
        d = d.replace(day=28)
    return dt.date(2023, d.month, d.day).timetuple().tm_yday


@lru_cache(maxsize=8)
def annual_index(upto: int) -> np.ndarray:
    """Index by day of year (365 values, mean 1) from the arrivals before day `upto`: each day against a
    centred 365-day moving average, averaged over the years, smoothed over 21 days."""
    y = hospital.daily()["arrivals"][:upto].astype(float)
    hol = hospital.holidays(hospital.START, hospital.END)
    dates = _dates(0, len(y))
    trend = np.full(len(y), np.nan)
    trend[182:len(y) - 182] = np.convolve(y, np.ones(365) / 365, mode="valid")
    ratio = y / trend
    sums, counts = np.zeros(365), np.zeros(365)
    for d, r in zip(dates, ratio):
        if np.isfinite(r) and d not in hol and d - dt.timedelta(days=1) not in hol:
            sums[_doy(d) - 1] += r
            counts[_doy(d) - 1] += 1
    idx = np.where(counts > 0, sums / np.maximum(counts, 1), np.nan)
    ok = np.flatnonzero(np.isfinite(idx))
    idx = np.interp(np.arange(365), ok, idx[ok], period=365)
    k = np.ones(21) / 21
    idx = np.convolve(np.r_[idx[-10:], idx, idx[:10]], k, mode="valid")
    return idx / idx.mean()


@lru_cache(maxsize=8)
def holiday_effect(upto: int) -> tuple:
    """(holiday, day after) factors: arrivals against the same weekday a week either side."""
    y = hospital.daily()["arrivals"][:upto].astype(float)
    hol = hospital.holidays(hospital.START, hospital.END)
    on, after = [], []
    for i, d in enumerate(_dates(0, len(y))):
        if 7 <= i < len(y) - 7:
            ref = (y[i - 7] + y[i + 7]) / 2
            if d in hol:
                on.append(y[i] / ref)
            elif d - dt.timedelta(days=1) in hol:
                after.append(y[i] / ref)
    return (float(np.mean(on)) if on else 1.0, float(np.mean(after)) if after else 1.0)


def calendar_factor(first_index: int, n: int, upto: int) -> np.ndarray:
    idx = annual_index(upto)
    on, after = holiday_effect(upto)
    dates = _dates(first_index, n)
    hol = hospital.holidays(dates[0] - dt.timedelta(days=1), dates[-1])
    f = np.array([idx[_doy(d) - 1] for d in dates])
    f *= np.array([on if d in hol else after if d - dt.timedelta(days=1) in hol else 1.0 for d in dates])
    return f


# ---------------------------------------------------------------------------------- arrivals model --
@lru_cache(maxsize=16)
def arrivals_model(origin: int, horizon: int, level: float, spec: tuple | None = None) -> dict:
    """SARIMA on the calendar-adjusted log arrivals of the FIT_DAYS days up to the origin (exclusive): the
    order chosen by AICc, or refitted at a given spec ((p, d, q), (P, D, Q, s))."""
    y = hospital.daily()["arrivals"][:origin].astype(float)
    cal = calendar_factor(origin - FIT_DAYS, FIT_DAYS, origin)
    adj = y[-FIT_DAYS:] / cal
    if spec is None:
        fc = sarima.forecast(adj, horizon, level, seasonal=True, s=7, log=True)
    else:
        f = sarima.fit(np.log(adj), *spec)
        mean_t, cov_t = sarima.forecast_moments(f, horizon)
        sd = np.sqrt(np.maximum(np.diag(cov_t), 0))
        z = sarima.z_value(level)
        fc = sarima.Forecast(f, np.exp(mean_t), np.exp(mean_t - z * sd), np.exp(mean_t + z * sd), level, True,
                             mean_t, cov_t)
    fut = calendar_factor(origin, horizon, origin)
    return {"fc": fc, "calendar": fut}


@lru_cache(maxsize=8)
def rate_spread(origin: int, horizon: int = 14, year: int = 365) -> float:
    """How far the trailing ADMIT_DAYS admission rate has missed the next `horizon` days' rate, over the
    past year (standard deviation of the log ratio, origins a week apart)."""
    d = hospital.daily()
    A, E = d["arrivals"].astype(float), d["ed_admissions"].astype(float)
    errs = [math.log((E[o:o + horizon].sum() / A[o:o + horizon].sum()) / (E[o - ADMIT_DAYS:o].sum() / A[o - ADMIT_DAYS:o].sum()))
            for o in range(max(ADMIT_DAYS, origin - year), origin - horizon + 1, 7)]
    return float(np.std(errs)) if len(errs) >= 8 else 0.04


# -------------------------------------------------------------------------------- length of stay --
def _survival(t_hours, mu: float, sigma: float) -> np.ndarray:
    t = np.maximum(np.asarray(t_hours, dtype=float), 1e-9)
    return 0.5 * np.vectorize(math.erfc, otypes=[float])((np.log(t) - mu) / (sigma * math.sqrt(2)))


@lru_cache(maxsize=8)
def los_fit(origin: int) -> dict:
    """Lognormal (mu, sigma of log hours) by kind, from stays admitted 425 to 60 days before the origin."""
    s = hospital.stays()
    lo, hi = 24 * (origin - LOS_WINDOW[0]), 24 * (origin - LOS_WINDOW[1])
    out = {}
    for kind in (0, 1):
        m = (s["kind"] == kind) & (s["admit_h"] >= lo) & (s["admit_h"] < hi)
        logs = np.log(s["los_h"][m])
        out[kind] = (float(logs.mean()), float(logs.std(ddof=1)), int(m.sum()))
    return out


@lru_cache(maxsize=8)
def admit_hours(origin: int) -> np.ndarray:
    """Share of ED admissions by hour of day over the last 90 days."""
    h = hospital.hours()["admitted"][24 * (origin - 90):24 * origin].reshape(90, 24).sum(axis=0)
    return h / h.sum()


def kernel(mu: float, sigma: float, hour_weights: np.ndarray, horizon: int) -> np.ndarray:
    """K[m]: probability that a patient admitted on day j is in a bed at midnight ending day j + m."""
    hours = np.arange(24) + 0.5
    m = np.arange(horizon)[:, None]
    return (_survival(24 * (m + 1) - hours[None, :], mu, sigma) * hour_weights[None, :]).sum(axis=1)


# ----------------------------------------------------------------------------------------- census --
@dataclass(frozen=True)
class Plan:
    horizon: int = 14
    level: float = 0.90
    surge_pct: float = 0.0
    beds: int = hospital.BEDS
    threshold_pct: float = 95.0
    los_pct: float = 0.0


def project(plan: Plan, origin: int | None = None, draws: int = DRAWS, seed: int = 11, spec: tuple | None = None) -> dict:
    """Simulate arrivals, admissions and the census for `plan.horizon` days after day `origin` (exclusive;
    default: all data). Returns medians, intervals, probabilities over threshold and the history."""
    d = hospital.daily()
    origin = len(d["arrivals"]) if origin is None else int(origin)
    H = plan.horizon
    rng = np.random.default_rng(seed)
    model = arrivals_model(origin, H, plan.level, spec)
    fc, cal = model["fc"], model["calendar"]
    surge = 1 + plan.surge_pct / 100

    # 1. arrivals paths from the joint forecast distribution (log scale), back on the calendar
    logs = rng.multivariate_normal(fc.mean_t, fc.cov_t, size=draws, method="cholesky")
    arrivals = np.exp(logs) * cal[None, :] * surge

    # 2. admissions: the last 56 days' rate, uncertain by as much as that rate has missed before
    adm_rate = d["ed_admissions"][origin - ADMIT_DAYS:origin].sum() / d["arrivals"][origin - ADMIT_DAYS:origin].sum()
    rate = np.clip(adm_rate * np.exp(rate_spread(origin) * rng.standard_normal((draws, 1))), 0, 1)
    ed_adm = rng.binomial(np.round(arrivals).astype(np.int64), rate)
    el_hist = d["elective_admissions"][origin - 7 * ELECTIVE_WEEKS:origin]
    wd_hist = np.array([dd.weekday() for dd in _dates(origin - 7 * ELECTIVE_WEEKS, 7 * ELECTIVE_WEEKS)])
    el_by_wd = np.array([el_hist[wd_hist == w].mean() for w in range(7)])
    fut_dates = _dates(origin, H)
    hol = hospital.holidays(fut_dates[0], fut_dates[-1])
    el = np.array([0.0 if dd in hol else el_by_wd[dd.weekday()] for dd in fut_dates])
    el_paths = rng.poisson(el[None, :], size=(draws, H)).astype(float)

    # 3. census: new admissions through the kernel, current patients through conditional survival
    los = los_fit(origin)
    shift = math.log1p(plan.los_pct / 100)
    (mu_ed, sd_ed, _), (mu_el, sd_el, _) = (los[0][0] + shift, los[0][1], 0), (los[1][0] + shift, los[1][1], 0)
    K_ed = kernel(mu_ed, sd_ed, admit_hours(origin), H)
    K_el = kernel(mu_el, sd_el, np.eye(24)[9], H)
    def conv(a, K):                       # a[path, j] admitted on day j -> in beds at midnight of day k
        lag = np.arange(H)[:, None] - np.arange(H)[None, :]
        return a @ np.where(lag >= 0, K[np.clip(lag, 0, H - 1)], 0.0).T
    mean_new = conv(ed_adm.astype(float), K_ed)
    var_new = conv(ed_adm.astype(float), K_ed * (1 - K_ed))
    el_new = conv(el_paths, K_el)
    el_var = conv(el_paths, K_el * (1 - K_el))

    s = hospital.stays()
    T = 24.0 * origin
    inbed = (s["admit_h"] <= T) & (s["admit_h"] + s["los_h"] > T)
    elapsed = T - s["admit_h"][inbed]
    kinds = s["kind"][inbed]
    cur_mean, cur_var = np.zeros(H), np.zeros(H)
    for kind, (mu, sd) in ((0, (mu_ed, sd_ed)), (1, (mu_el, sd_el))):
        e = elapsed[kinds == kind]
        base = _survival(e, mu, sd)
        for k in range(H):
            p = _survival(e + 24 * (k + 1), mu, sd) / np.maximum(base, 1e-12)
            cur_mean[k] += p.sum()
            cur_var[k] += (p * (1 - p)).sum()
    mean = mean_new + el_new + cur_mean[None, :]
    sd = np.sqrt(var_new + el_var + cur_var[None, :])
    census = mean + sd * rng.standard_normal(mean.shape)

    # 4. threshold
    a = (1 - plan.level) / 2
    q = lambda x: (np.median(x, axis=0), np.quantile(x, a, axis=0), np.quantile(x, 1 - a, axis=0))  # noqa: E731
    thr = plan.threshold_pct / 100 * plan.beds
    p_over = (census > thr).mean(axis=0)
    p_full = (census > plan.beds).mean(axis=0)
    return {
        "origin": origin, "dates": fut_dates, "plan": plan, "adm_rate": float(adm_rate),
        "arrivals": q(arrivals), "arrivals_base": np.median(arrivals / surge, axis=0),
        "ed_admissions": np.median(ed_adm, axis=0), "electives": el,
        "census": q(census), "p_over": p_over, "p_full": p_full, "threshold_beds": thr,
        "expected_days_over": float(p_over.sum()), "likely_days_over": int((p_over >= 0.5).sum()),
        "expected_days_full": float(p_full.sum()), "model": fc.fit.spec.label(), "inpatients_now": int(inbed.sum()),
        "spec": (fc.fit.spec.order, fc.fit.spec.seasonal),
        "los_median_days": (math.exp(mu_ed) / 24, math.exp(mu_el) / 24),
    }


def backtest(runs: int = 6, step: int = 28, horizon: int = 14, level: float = 0.90) -> dict:
    """Blind runs of the whole projection: from `runs` origins `step` days apart, ending `horizon` days before
    the end of the data, each forecasting the next `horizon` days from the data before it. The arrivals model
    keeps the order chosen on all the data and is refitted at each origin. Scored against what a planner
    would do without a model: arrivals as on the same weekday a week earlier, the census kept where it is."""
    d = hospital.daily()
    n = len(d["arrivals"])
    spec = project(Plan(horizon=horizon, level=level))["spec"]
    rows, ape = [], {"arrivals": [], "arrivals_naive": [], "census": [], "census_naive": []}
    inside = total = 0
    for r in range(runs):
        origin = n - horizon - r * step
        out = project(Plan(horizon=horizon, level=level), origin, spec=spec)
        act_a = d["arrivals"][origin:origin + horizon].astype(float)
        act_c = d["census"][origin:origin + horizon].astype(float)
        naive_a = np.tile(d["arrivals"][origin - 7:origin], horizon // 7 + 1)[:horizon].astype(float)
        keep_c = np.full(horizon, float(d["census"][origin - 1]))
        for key, f, y in (("arrivals", out["arrivals"][0], act_a), ("arrivals_naive", naive_a, act_a),
                          ("census", out["census"][0], act_c), ("census_naive", keep_c, act_c)):
            ape[key].append(np.abs(f - y) / y)
        lo, hi = out["census"][1], out["census"][2]
        hit = int(((act_c >= lo) & (act_c <= hi)).sum())
        inside, total = inside + hit, total + horizon
        rows.append({"origin": out["dates"][0], "mape_census": float(100 * np.mean(ape["census"][-1])),
                     "mape_census_naive": float(100 * np.mean(ape["census_naive"][-1])), "inside": hit})
    mape = {k: float(100 * np.mean(np.concatenate(v))) for k, v in ape.items()}
    return {"runs": rows, "horizon": horizon, "days": total, "inside": inside, "level": level,
            "model": sarima.Spec(*spec).label(), **{f"mape_{k}": v for k, v in mape.items()}}
