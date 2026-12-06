"""A synthetic emergency department and its inpatient beds: hourly arrivals, admissions and the midnight bed
census. Deterministic (seeded), numpy only. All data is synthetic: a fictional regional hospital, no real
patients, rates or dates of any real outbreak.

  Hours        2024-01-01 00:00 to 2026-11-30 23:00 (1,065 days)
  Arrivals     about 260 a day, growing 2.5% a year; a weekly pattern (Mondays busiest), a time-of-day
               pattern (late-morning peak, small hours quiet, weekends later), a flu-season bump each winter
               (peak and size differ by season), a small summer bump, and dips on public holidays with a
               rebound the day after. Overdispersed: a day-level gamma factor on Poisson hours.
  Admissions   each arrival is admitted with a probability that rises in flu season and at night; elective
               admissions come on weekday mornings
  Stay         length of stay is lognormal (ED admissions median 3.1 days, electives 4.0 days)
  Census       patients in a bed at midnight, the number a bed manager plans against
  Beds         330 staffed beds

To forecast your own hospital, replace `hours()` and `stays()` with reads of your own data (an S3 Parquet
object, an Athena query over the ADT feed); the handler only needs the same columns.
"""
from __future__ import annotations

import datetime as dt
from functools import lru_cache

import numpy as np

SEED = 7
START = dt.date(2024, 1, 1)
END = dt.date(2026, 11, 30)                    # the last full day of data
N_DAYS = (END - START).days + 1
BEDS = 330

BASE_PER_DAY = 260.0
GROWTH = 0.025                                 # a year
WEEKDAY = np.array([1.07, 1.03, 1.00, 0.99, 0.98, 0.96, 0.97])    # Monday .. Sunday
HOUR = np.array([0.55, 0.46, 0.40, 0.36, 0.35, 0.38, 0.52, 0.78, 1.05, 1.30, 1.45, 1.50,
                 1.46, 1.40, 1.35, 1.30, 1.28, 1.30, 1.32, 1.25, 1.10, 0.95, 0.80, 0.66])
WEEKEND_HOUR_SHIFT = 1                         # weekend mornings start an hour later
FLU_SEASONS = [  # (peak date, extra arrivals at the peak, width in days)
    (dt.date(2023, 12, 28), 0.11, 22.0),
    (dt.date(2025, 1, 20), 0.15, 20.0),
    (dt.date(2026, 1, 8), 0.12, 24.0),
    (dt.date(2027, 1, 2), 0.13, 22.0),          # beyond the data: the season a forecast runs into
]
SUMMER = (dt.date(2000, 7, 15), 0.04, 18.0)    # heat and trauma, every year
HOLIDAY_DIP, REBOUND = 0.86, 1.06
DAY_NOISE = 0.025                              # day-level gamma factor, coefficient of variation

ADMIT_BASE = 0.225
ADMIT_FLU = 0.025                              # extra admission probability at the biggest flu peak
ADMIT_NIGHT = 0.03                             # 22:00 - 06:00 arrivals are sicker
ED_LOS = (3.1, 0.65)                           # lognormal: median days, sigma of log
ELECTIVE_PER_WEEKDAY = 8
ELECTIVE_LOS = (4.0, 0.45)


def days() -> np.ndarray:
    return np.datetime64(START.isoformat(), "D") + np.arange(N_DAYS)


def holidays(first: dt.date, last: dt.date) -> set:
    """New Year's Day, Independence Day, Thanksgiving (fourth Thursday of November), Christmas Day."""
    out = set()
    for y in range(first.year, last.year + 1):
        nov1 = dt.date(y, 11, 1)
        thanksgiving = nov1 + dt.timedelta(days=(3 - nov1.weekday()) % 7 + 21)
        out |= {dt.date(y, 1, 1), dt.date(y, 7, 4), thanksgiving, dt.date(y, 12, 25)}
    return {d for d in out if first <= d <= last}


def _bump(day: dt.date, peak: dt.date, amp: float, width: float) -> float:
    return amp * float(np.exp(-0.5 * ((day - peak).days / width) ** 2))


def flu_level(day: dt.date) -> float:
    """Extra arrivals from flu on a day, as a fraction (0.24 = 24% more)."""
    return sum(_bump(day, p, a, w) for p, a, w in FLU_SEASONS)


def day_multiplier(day: dt.date, hol: set) -> float:
    m = 1.0 + flu_level(day)
    for shift in (-1, 0, 1):                   # the summer bump, around the 15th of July every year
        peak = dt.date(day.year + shift, SUMMER[0].month, SUMMER[0].day)
        m += _bump(day, peak, SUMMER[1], SUMMER[2])
    if day in hol:
        m *= HOLIDAY_DIP
    elif day - dt.timedelta(days=1) in hol:
        m *= REBOUND
    return m


@lru_cache(maxsize=1)
def hours() -> dict:
    """Hourly arrivals and ED admissions: {"start", "arrivals", "admitted"}, one value per hour."""
    rng = np.random.default_rng(SEED)
    hol = holidays(START, END)
    arrivals = np.zeros(N_DAYS * 24, dtype=np.int64)
    admitted = np.zeros(N_DAYS * 24, dtype=np.int64)
    shape = 1.0 / DAY_NOISE ** 2
    for i in range(N_DAYS):
        day = START + dt.timedelta(days=i)
        wd = day.weekday()
        level = BASE_PER_DAY * (1 + GROWTH) ** (i / 365.25) * WEEKDAY[wd] * day_multiplier(day, hol)
        level *= rng.gamma(shape, 1.0 / shape)
        profile = np.roll(HOUR, WEEKEND_HOUR_SHIFT) if wd >= 5 else HOUR
        lam = level * profile / profile.sum()
        a = rng.poisson(lam)
        p = ADMIT_BASE + ADMIT_FLU * flu_level(day) / 0.15 + ADMIT_NIGHT * np.isin(np.arange(24), (22, 23, 0, 1, 2, 3, 4, 5))
        arrivals[i * 24:(i + 1) * 24] = a
        admitted[i * 24:(i + 1) * 24] = rng.binomial(a, np.clip(p, 0, 1))
    return {"start": np.datetime64(START.isoformat(), "h"), "arrivals": arrivals, "admitted": admitted}


@lru_cache(maxsize=1)
def stays() -> dict:
    """Every inpatient stay: admission hour (index from START), length of stay in hours, kind (0 = from the
    ED, 1 = elective)."""
    rng = np.random.default_rng(SEED + 1)
    h = hours()
    ed_hours = np.repeat(np.arange(len(h["admitted"])), h["admitted"])
    ed_admit = ed_hours + rng.uniform(0, 1, len(ed_hours))
    ed_los = 24 * ED_LOS[0] * np.exp(ED_LOS[1] * rng.standard_normal(len(ed_hours)))
    hol = holidays(START, END)
    el_admit = []
    for i in range(N_DAYS):
        day = START + dt.timedelta(days=i)
        if day.weekday() < 5 and day not in hol:
            n = rng.poisson(ELECTIVE_PER_WEEKDAY)
            el_admit.append(24 * i + rng.uniform(7, 11, n))
    el_admit = np.concatenate(el_admit)
    el_los = 24 * ELECTIVE_LOS[0] * np.exp(ELECTIVE_LOS[1] * rng.standard_normal(len(el_admit)))
    # patients already in beds on the first day (so the census does not start empty)
    warm = int(0.85 * BEDS)
    warm_admit = -rng.uniform(0, 24 * 10, warm)
    warm_los = 24 * ED_LOS[0] * np.exp(ED_LOS[1] * rng.standard_normal(warm))
    keep = warm_admit + warm_los > 0
    admit = np.concatenate([warm_admit[keep], ed_admit, el_admit])
    los = np.concatenate([warm_los[keep], ed_los, el_los])
    kind = np.concatenate([np.zeros(keep.sum(), int), np.zeros(len(ed_admit), int), np.ones(len(el_admit), int)])
    order = np.argsort(admit)
    return {"admit_h": admit[order], "los_h": los[order], "kind": kind[order]}


def census_at(t_hours: np.ndarray) -> np.ndarray:
    """Patients in a bed at each time (hours from START)."""
    s = stays()
    start, stop = s["admit_h"], s["admit_h"] + s["los_h"]
    a = np.sort(start)
    b = np.sort(stop)
    t = np.asarray(t_hours, dtype=float)
    return np.searchsorted(a, t, side="right") - np.searchsorted(b, t, side="right")


@lru_cache(maxsize=1)
def daily() -> dict:
    """One row per day: arrivals, ED admissions, elective admissions and the midnight census (end of day)."""
    h = hours()
    arr = h["arrivals"].reshape(N_DAYS, 24).sum(axis=1)
    adm = h["admitted"].reshape(N_DAYS, 24).sum(axis=1)
    s = stays()
    el = np.bincount(np.floor(s["admit_h"][(s["kind"] == 1)] / 24).astype(int), minlength=N_DAYS)[:N_DAYS]
    census = census_at(24.0 * (np.arange(N_DAYS) + 1))
    return {"day": days(), "arrivals": arr, "ed_admissions": adm, "elective_admissions": el, "census": census}
