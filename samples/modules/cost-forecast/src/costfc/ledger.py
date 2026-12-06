"""A synthetic monthly cost ledger for a fictional manufacturer, and the four drivers that explain it.
Deterministic (seeded), numpy only. All data is synthetic: no real company, prices or index values.

  Months       January 2019 to November 2026 (95 months)
  Cost centers Manufacturing, Logistics, Facilities, Corporate
  Categories   Labor, Materials, Energy, Freight, Maintenance, Overhead (every center has all six)
  Drivers      headcount (FTE), production volume (thousand units), CPI (index, 2019-01 = 100),
               energy price (USD per MWh)

Each ledger line (center, category) is

    cost_t = level * hc_t^b_hc * vol_t^b_vol * cpi_t^b_cpi * energy_t^b_energy * own_season * shocks * noise

with elasticities b_* set per category, so a log-log regression on the drivers can recover them, plus
seasonality of its own, a few shocks the drivers cannot explain and AR(1) noise. Amounts are USD.

To forecast your own ledger, replace `ledger()` and `drivers()` with reads of your own data (an S3
Parquet object, an Athena query); the handler only needs the same columns.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np

SEED = 1                             # any seed gives a valid ledger; this one has a typical holdout year
START = (2019, 1)
N_MONTHS = 95                       # 2019-01 .. 2026-11

CENTERS = ["Manufacturing", "Logistics", "Facilities", "Corporate"]
CATEGORIES = ["Labor", "Materials", "Energy", "Freight", "Maintenance", "Overhead"]
DRIVERS = ["headcount", "volume", "cpi", "energy"]
DRIVER_LABEL = {"headcount": "Headcount", "volume": "Production volume", "cpi": "CPI",
                "energy": "Energy price"}
DRIVER_UNIT = {"headcount": "FTE", "volume": "k units", "cpi": "index", "energy": "$/MWh"}

# True elasticities by category: headcount, volume, CPI, energy price. The regression should find these.
ELASTICITY = {
    "Labor":       (1.00, 0.15, 0.60, 0.00),
    "Materials":   (0.00, 0.95, 0.70, 0.10),
    "Energy":      (0.10, 0.45, 0.00, 0.85),
    "Freight":     (0.00, 0.85, 0.30, 0.35),
    "Maintenance": (0.20, 0.40, 0.50, 0.00),
    "Overhead":    (0.50, 0.00, 0.80, 0.05),
}

# Level in January 2019, USD thousands per month, by center and category (same order as CATEGORIES).
LEVEL = {
    "Manufacturing": (2400, 4100, 820, 260, 540, 380),
    "Logistics":     (1100, 140, 210, 1650, 230, 190),
    "Facilities":    (320, 90, 460, 25, 380, 520),
    "Corporate":     (1350, 30, 60, 12, 45, 640),
}

NOISE = {"Labor": 0.012, "Materials": 0.025, "Energy": 0.030, "Freight": 0.030, "Maintenance": 0.045,
         "Overhead": 0.020}
AR1 = 0.5

# Seasonality of a category's own, on top of what the drivers bring (multiplicative, Jan..Dec).
OWN_SEASON = {
    "Maintenance": (1.00, 0.97, 0.98, 1.00, 1.02, 1.04, 1.55, 1.05, 0.96, 0.95, 0.96, 0.92),  # July shutdown work
    "Overhead":    (0.98, 0.97, 0.99, 1.00, 1.00, 0.99, 0.97, 0.98, 1.00, 1.01, 1.02, 1.12),  # year-end
    "Labor":       (1.00, 0.99, 1.00, 1.00, 1.00, 1.01, 1.00, 0.99, 1.00, 1.00, 1.03, 1.04),  # Q4 overtime
}
CORPORATE_BONUS_MONTH = 3            # March bonus in Corporate labor
CORPORATE_BONUS = 1.22


def months() -> np.ndarray:
    """Month starts as numpy datetime64[M], 2019-01 .. 2026-11."""
    first = np.datetime64(f"{START[0]:04d}-{START[1]:02d}", "M")
    return first + np.arange(N_MONTHS)


def _calendar():
    m = months()
    month_of_year = (m.astype(int) % 12) + 1
    t = np.arange(N_MONTHS, dtype=float)
    return m, month_of_year, t


def _bump(t: np.ndarray, centre: float, width: float) -> np.ndarray:
    return np.exp(-0.5 * ((t - centre) / width) ** 2)


def _index(m: np.ndarray, ym: str) -> int:
    return int((np.datetime64(ym, "M") - m[0]).astype(int))


@lru_cache(maxsize=1)
def drivers() -> dict:
    """The four driver series (numpy arrays, one value per month)."""
    rng = np.random.default_rng(SEED)
    m, moy, t = _calendar()
    yrs = t / 12.0

    # Headcount: hiring to 2020, layoffs in May 2020, a hiring freeze from mid-2021 through 2023 (while
    # prices surge), a new production line in April 2023.
    growth = np.full(N_MONTHS, 0.03 / 12)
    growth[_index(m, "2021-07"):_index(m, "2023-04")] = 0.0
    growth[_index(m, "2023-04"):] = 0.02 / 12
    hc = 1180 * np.exp(np.concatenate([[0.0], np.cumsum(growth[1:])]))
    i_lay = _index(m, "2020-05")
    hc[i_lay:] *= 1 - 0.04 - 0.04 * np.exp(-np.maximum(0, t[i_lay:] - i_lay) / 10.0)
    hc[_index(m, "2023-04"):] *= 1.08
    hc *= np.where(np.isin(moy, (6, 7, 8)), 1.015, 1.0)          # summer interns
    hc *= np.exp(rng.normal(0, 0.004, N_MONTHS))

    # Production volume: seasonal (July shutdown, Q4 peak), a demand shock in April 2020, a soft 2023,
    # a large customer won in February 2024.
    season = np.array([0.92, 0.95, 1.03, 1.02, 1.04, 1.01, 0.86, 1.00, 1.06, 1.08, 1.07, 0.96])
    vol = 410 * np.exp(0.035 * yrs) * season[moy - 1]
    i_shock = _index(m, "2020-04")
    vol[i_shock:] *= 1 - 0.28 * np.exp(-(t[i_shock:] - i_shock) / 4.5)
    vol *= 1 - 0.08 * _bump(t, _index(m, "2023-06"), 3.0)
    vol[_index(m, "2024-02"):] *= 1.06
    vol *= np.exp(rng.normal(0, 0.025, N_MONTHS))

    # CPI: about 2% a year, an inflation surge peaking mid-2022, back to about 3%.
    infl = np.full(N_MONTHS, 0.020)
    infl += 0.065 * _bump(t, _index(m, "2022-06"), 7.0)
    infl[_index(m, "2023-06"):] += 0.007
    cpi = 100 * np.exp(np.concatenate([[0.0], np.cumsum(infl[1:] / 12.0)]))
    cpi *= np.exp(rng.normal(0, 0.0015, N_MONTHS))

    # Energy price: winter and summer peaks, a spike from late 2021 peaking in August 2022.
    e_season = np.array([1.16, 1.12, 1.00, 0.92, 0.90, 0.98, 1.07, 1.08, 0.96, 0.92, 0.98, 1.10])
    energy = 62 * np.exp(0.01 * yrs) * e_season[moy - 1]
    energy *= 1 + 0.85 * _bump(t, _index(m, "2022-08"), 6.5)
    energy[_index(m, "2023-03"):] *= 1.12                        # a higher plateau after the spike
    shocks = rng.normal(0, 0.04 * np.sqrt(1 - 0.75 ** 2), N_MONTHS)   # persistent: AR(1), phi 0.75
    noise = np.zeros(N_MONTHS)
    for i in range(1, N_MONTHS):
        noise[i] = 0.75 * noise[i - 1] + shocks[i]
    energy *= np.exp(noise)

    return {"headcount": hc.round(1), "volume": vol.round(2), "cpi": cpi.round(2), "energy": energy.round(2)}


def _ar1(rng, sigma: float) -> np.ndarray:
    e = rng.normal(0, sigma * np.sqrt(1 - AR1 ** 2), N_MONTHS)
    out = np.empty(N_MONTHS)
    out[0] = rng.normal(0, sigma)
    for i in range(1, N_MONTHS):
        out[i] = AR1 * out[i - 1] + e[i]
    return out


@lru_cache(maxsize=1)
def ledger() -> dict:
    """{(center, category): cost array in USD}, 24 ledger lines."""
    rng = np.random.default_rng(SEED + 1)
    d = drivers()
    m, moy, t = _calendar()
    log_d = {k: np.log(v / v[0]) for k, v in d.items()}
    out = {}
    for center in CENTERS:
        for j, cat in enumerate(CATEGORIES):
            b = ELASTICITY[cat]
            log_c = sum(bk * log_d[k] for bk, k in zip(b, DRIVERS))
            mult = np.ones(N_MONTHS)
            if cat in OWN_SEASON:
                mult *= np.array(OWN_SEASON[cat])[moy - 1]
            if center == "Corporate" and cat == "Labor":
                mult *= np.where(moy == CORPORATE_BONUS_MONTH, CORPORATE_BONUS, 1.0)
            # shocks the drivers do not explain
            if center == "Facilities" and cat == "Overhead":            # site consolidation, Sept 2023
                mult[_index(m, "2023-09"):] *= 0.82
            if center == "Manufacturing" and cat == "Maintenance":      # one major repair, Feb 2021
                mult[_index(m, "2021-02")] *= 1.45
            if center == "Logistics" and cat == "Freight":              # a port disruption, autumn 2019
                mult *= 1 + 0.18 * _bump(t, _index(m, "2019-10"), 1.2)
            cost = 1000.0 * LEVEL[center][j] * np.exp(log_c) * mult * np.exp(_ar1(rng, NOISE[cat]))
            out[(center, cat)] = cost.round(2)
    return out


def series(center: str = "ALL", category: str = "ALL") -> np.ndarray:
    """Monthly cost of one center and category; "ALL" sums over centers or categories."""
    centers = CENTERS if center == "ALL" else [center]
    cats = CATEGORIES if category == "ALL" else [category]
    lines = ledger()
    return np.sum([lines[(c, k)] for c in centers for k in cats], axis=0)


def rows() -> list[dict]:
    """The whole ledger as rows (month, center, category, amount_usd): what a real source would hold."""
    m = months().astype(str)
    lines = ledger()
    return [{"month": m[i], "center": c, "category": k, "amount_usd": float(v[i])}
            for (c, k), v in lines.items() for i in range(N_MONTHS)]
