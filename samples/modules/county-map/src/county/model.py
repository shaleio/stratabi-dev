"""County Map: a deterministic synthetic public-health model by US county. ALL DATA IS SYNTHETIC.

Three metrics over six years (2019 to 2024), five age bands, 3,142 counties:

  diabetes_control   share of adult patients with diabetes whose blood sugar is under control   (%)
  screening          share of eligible adults up to date on colorectal cancer screening          (%)
  ed_visits          emergency department visits per 1,000 patients                              (per 1,000)

Every cell is a count pair (numerator, denominator). The published number is the rate, and a rate is
published only when the small-cell rule allows it: any cell whose numerator, denominator or (for a share)
non-event count is between 1 and 10 is suppressed (the CMS cell-size rule). Counts themselves never
leave this module's public functions: see `suppress`, `publishable` and the frames in handler.py.

The generator has no random-number library state: every value is a hash of (seed, purpose, county, year,
band), so the same inputs give the same numbers on every machine and call.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import numpy as np

SEED = 20260
YEARS = [2019, 2020, 2021, 2022, 2023, 2024]
DEFAULT_YEAR = 2024
BANDS = ["18-39", "40-54", "55-64", "65-74", "75+"]
BAND_SHARE = np.array([0.32, 0.24, 0.18, 0.15, 0.11])
SMALL = 10                      # a count from 1 to SMALL is suppressed
DEFAULT_COUNTY = "17031"
DEFAULT_METRIC = "diabetes_control"

METRICS = {
    "diabetes_control": {
        "label": "Diabetes under control", "unit": "%", "scale": 100.0, "kind": "share",
        "sentence": "of adult patients with diabetes have blood sugar under control",
        "prevalence": np.array([0.03, 0.09, 0.17, 0.23, 0.25]), "elig": np.ones(5),
        "band_shift": np.array([-0.06, -0.03, 0.0, 0.03, 0.02]),
    },
    "screening": {
        "label": "Colorectal screening up to date", "unit": "%", "scale": 100.0, "kind": "share",
        "sentence": "of eligible adults are up to date on colorectal cancer screening",
        "prevalence": np.ones(5), "elig": np.array([0.0, 0.35, 1.0, 1.0, 0.7]),
        "band_shift": np.array([0.0, -0.10, 0.0, 0.06, -0.12]),
    },
    "ed_visits": {
        "label": "ED visits per 1,000 patients", "unit": "per 1,000", "scale": 1000.0, "kind": "rate",
        "sentence": "emergency department visits per 1,000 patients",
        "prevalence": np.ones(5), "elig": np.ones(5),
        "band_shift": np.array([1.10, 0.85, 0.90, 1.00, 1.55]),
    },
}

# Large counties get a fixed round population so the map has recognisable metro areas. Rounded figures,
# not data; every other county is drawn from a log-normal.
ANCHORS = {
    "06037": 10.0e6, "17031": 5.1e6, "48201": 4.7e6, "04013": 4.5e6, "06073": 3.3e6, "06059": 3.2e6,
    "12086": 2.7e6, "48113": 2.6e6, "36047": 2.6e6, "06065": 2.4e6, "53033": 2.3e6, "32003": 2.3e6,
    "36081": 2.3e6, "48439": 2.1e6, "48029": 2.0e6, "06085": 1.9e6, "26163": 1.8e6, "06001": 1.7e6,
    "36061": 1.6e6, "42101": 1.6e6, "12057": 1.5e6, "06067": 1.5e6, "36103": 1.5e6, "12095": 1.4e6,
    "36005": 1.4e6, "36059": 1.4e6, "48453": 1.3e6, "39049": 1.3e6, "27053": 1.2e6, "42003": 1.2e6,
    "39035": 1.2e6, "49035": 1.2e6, "51059": 1.1e6, "37119": 1.1e6, "13121": 1.0e6, "15003": 1.0e6,
    "18097": 0.96e6, "34003": 0.95e6, "55079": 0.95e6, "47157": 0.9e6, "25025": 0.8e6, "41051": 0.8e6,
    "40109": 0.8e6, "08031": 0.7e6, "47037": 0.7e6, "11001": 0.7e6, "24510": 0.6e6, "36085": 0.5e6,
    "22071": 0.4e6, "02020": 0.29e6, "29510": 0.3e6,
}

_MASK = (1 << 64) - 1


# ------------------------------------------------------------------------------------ the hash --
def _mix(a: np.ndarray) -> np.ndarray:
    """splitmix64 finaliser over uint64 arrays."""
    with np.errstate(over="ignore"):
        a = (a + np.uint64(0x9E3779B97F4A7C15))
        a = (a ^ (a >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        a = (a ^ (a >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        return a ^ (a >> np.uint64(31))


def uniform(salt: int, *keys) -> np.ndarray:
    """Uniform [0, 1) from a salt and any number of integer arrays/scalars (broadcast)."""
    with np.errstate(over="ignore"):
        h = _mix(np.uint64((SEED * 1_000_003 + salt) & _MASK) + np.zeros((), dtype=np.uint64))
        for k in keys:
            h = _mix(h ^ (np.asarray(k).astype(np.uint64) * np.uint64(0xD6E8FEB86659FD93)))
    return (h >> np.uint64(11)).astype(np.float64) / float(1 << 53)


def normal(salt: int, *keys) -> np.ndarray:
    """Standard normal by Box-Muller from two hashed uniforms."""
    u1 = 1.0 - uniform(salt * 2 + 1, *keys)
    u2 = uniform(salt * 2 + 2, *keys)
    return np.sqrt(-2.0 * np.log(u1)) * np.cos(2.0 * np.pi * u2)


# ---------------------------------------------------------------------------------------- counties --
@lru_cache(maxsize=1)
def geography() -> dict:
    doc = json.loads((Path(__file__).with_name("counties.json")).read_text(encoding="utf-8"))
    rows = doc["rows"]
    return {
        "fips": [r[0] for r in rows], "name": [r[1] for r in rows], "state": np.array([r[2] for r in rows]),
        "x": np.array([r[3] for r in rows], dtype=float), "y": np.array([r[4] for r in rows], dtype=float),
        "index": {r[0]: i for i, r in enumerate(rows)}, "states": doc["states"],
        "n": len(rows),
    }


def _field(salt: int, x: np.ndarray, y: np.ndarray, k: int = 16) -> np.ndarray:
    """A smooth regional field: a sum of Gaussian bumps at hashed centres, standardised."""
    out = np.zeros_like(x)
    for j in range(k):
        cx = 40 + 900 * float(uniform(salt, j, 1))
        cy = 30 + 560 * float(uniform(salt, j, 2))
        sd = 55 + 90 * float(uniform(salt, j, 3))
        out += float(normal(salt, j, 4)) * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * sd * sd))
    return (out - out.mean()) / (out.std() or 1.0)


@lru_cache(maxsize=1)
def places() -> dict:
    """Per-county population, urbanicity and the regional fields."""
    g = geography()
    n, x, y = g["n"], g["x"], g["y"]
    ids = np.arange(n)
    metro = np.zeros(n)
    for fips in ANCHORS:
        i = g["index"].get(fips)
        if i is not None:
            metro += np.exp(-((x - x[i]) ** 2 + (y - y[i]) ** 2) / (2 * 22.0 ** 2)) * (0.5 + np.log10(ANCHORS[fips]) - 5.0)
    pop = np.exp(9.6 + 1.55 * normal(11, ids) + 1.5 * np.clip(metro, 0, 3))
    for fips, p in ANCHORS.items():
        i = g["index"].get(fips)
        if i is not None:
            pop[i] = p
    pop = np.clip(pop, 120.0, 1.05e7)
    z = (np.log(pop) - np.log(pop).mean()) / np.log(pop).std()
    st = np.array(sorted(g["states"]))
    state_idx = np.searchsorted(st, g["state"])
    state_n = normal(12, np.arange(len(st)), 1)[state_idx]
    return {"pop": pop, "urban": np.clip(z, -2.5, 2.5), "z1": _field(21, x, y), "z2": _field(22, x, y),
            "z3": _field(23, x, y), "state_n": state_n, "state_idx": state_idx, "n_states": len(st),
            "state_ids": st,
            "coverage": (0.04 + 0.025 * np.clip(normal(13, np.arange(len(st)), 1), -2, 2))[state_idx]}


# ----------------------------------------------------------------------------------------- counts --
@lru_cache(maxsize=8)
def cells(metric: str) -> dict:
    """num and den, both int64 arrays shaped (county, year, band), for one metric. The raw counts: private
    to this module and its aggregates; nothing outside a Lambda ever sees them."""
    m = METRICS[metric]
    p = places()
    g = geography()
    n = g["n"]
    ids = np.arange(n)[:, None, None]
    yi = np.arange(len(YEARS))[None, :, None]
    bi = np.arange(len(BANDS))[None, None, :]
    urban = p["urban"][:, None, None]
    adults = 0.77 * p["pop"][:, None, None]
    growth = 1.0 + 0.012 * yi
    patients = adults * p["coverage"][:, None, None] * growth * (1 + 0.04 * normal(31, ids, yi, 0))
    den_f = patients * BAND_SHARE[None, None, :] * m["prevalence"][None, None, :] * m["elig"][None, None, :]
    den = np.maximum(0, np.rint(den_f * (1 + 0.05 * normal(32, ids, yi, bi)))).astype(np.int64)
    z1, z2, z3 = (p[k][:, None, None] for k in ("z1", "z2", "z3"))
    sn = p["state_n"][:, None, None]
    noise = normal(33 + len(metric), ids, yi, bi)
    dip = np.where(yi == 1, 1.0, 0.0)
    if metric == "diabetes_control":
        q = 0.62 + 0.006 * yi + 0.045 * z1 + 0.020 * sn + 0.022 * urban + m["band_shift"][None, None, :] + 0.010 * noise
    elif metric == "screening":
        q = 0.58 + 0.012 * yi - 0.08 * dip + 0.035 * z1 + 0.030 * z2 + 0.025 * sn + 0.035 * urban + m["band_shift"][None, None, :] + 0.012 * noise
    else:
        q = (0.395 - 0.045 * dip - 0.06 * z1 + 0.035 * z3 + 0.020 * sn - 0.035 * urban) * m["band_shift"][None, None, :]
    if m["kind"] == "share":
        q = np.clip(q, 0.03, 0.97)
        mean = den * q
        num = np.rint(mean + np.sqrt(np.maximum(mean * (1 - q), 0)) * normal(34, ids, yi, bi))
        num = np.clip(num, 0, den).astype(np.int64)
    else:
        mean = den * q                                  # visits per patient, per band
        num = np.maximum(0, np.rint(mean + np.sqrt(np.maximum(mean, 0)) * normal(35, ids, yi, bi))).astype(np.int64)
    return {"num": num, "den": den}


def suppress(num, den, kind: str = "share"):
    """Boolean mask: True where the cell must not be published. The CMS cell-size rule: a count from 1
    to 10 is suppressed. For a share the non-event count (den - num) is a cell too, or the rate would give
    it away. A zero denominator is not suppressed: it is simply not reported (see `reported`)."""
    num, den = np.asarray(num), np.asarray(den)
    hit = ((num >= 1) & (num <= SMALL)) | ((den >= 1) & (den <= SMALL))
    if kind == "share":
        rest = den - num
        hit = hit | ((rest >= 1) & (rest <= SMALL))
    return hit


def publishable(num, den, kind: str = "share"):
    """(rate, status) arrays: rate as a float (NaN unless published), status 'ok', 'suppressed' or 'none'."""
    num, den = np.asarray(num, dtype=float), np.asarray(den, dtype=float)
    sup = suppress(num, den, kind)
    none = den <= 0
    with np.errstate(divide="ignore", invalid="ignore"):
        rate = num / den
    rate = np.where(sup | none, np.nan, rate)
    status = np.where(none, "none", np.where(sup, "suppressed", "ok"))
    return rate, status


def _scale(metric: str) -> float:
    return METRICS[metric]["scale"]


def _year_index(year) -> int:
    try:
        return YEARS.index(int(year))
    except (TypeError, ValueError):
        return YEARS.index(DEFAULT_YEAR)


# ----------------------------------------------------------------------------------------- views --
@lru_cache(maxsize=32)
def county_year(metric: str, yi: int) -> dict:
    """County totals for one year: rate (NaN when not published), status, patients (published only)."""
    c = cells(metric)
    num, den = c["num"][:, yi, :].sum(axis=1), c["den"][:, yi, :].sum(axis=1)
    kind = METRICS[metric]["kind"]
    rate, status = publishable(num, den, kind)
    patients = np.where(status == "ok", den, 0)
    return {"rate": rate * _scale(metric), "status": status, "patients": patients}


def _agg(metric: str, yi: int, idx: np.ndarray, band: int | None = None) -> float:
    """Rate over a set of counties (all counts, suppressed ones included: a state or nation cell is large)."""
    c = cells(metric)
    num, den = c["num"][idx, yi, :], c["den"][idx, yi, :]
    if band is not None:
        num, den = num[:, band], den[:, band]
    n, d = int(num.sum()), int(den.sum())
    rate, _ = publishable(np.array([n]), np.array([d]), METRICS[metric]["kind"])
    return float(rate[0] * _scale(metric))


def _clean(v) -> float | None:
    v = float(v)
    return None if v != v else round(v, 1)


@lru_cache(maxsize=8)
def domain(metric: str) -> tuple[float, float]:
    """A fixed colour domain per metric (2nd to 98th percentile of every published county rate in every
    year, rounded out), so changing the year never changes what a colour means."""
    vals = np.concatenate([county_year(metric, yi)["rate"] for yi in range(len(YEARS))])
    vals = vals[~np.isnan(vals)]
    lo, hi = np.percentile(vals, [2, 98])
    step = 5.0 if METRICS[metric]["scale"] == 100.0 else 25.0
    return float(np.floor(lo / step) * step), float(np.ceil(hi / step) * step)


def map_payload(metric: str, year) -> dict:
    """What the app paints: published rates, which counties are suppressed, and the legend. No counts."""
    metric = metric if metric in METRICS else DEFAULT_METRIC
    yi = _year_index(year)
    g, p = geography(), places()
    cy = county_year(metric, yi)
    values, suppressed = {}, []
    for i, fips in enumerate(g["fips"]):
        s = cy["status"][i]
        if s == "ok":
            values[fips] = round(float(cy["rate"][i]), 1)
        elif s == "suppressed":
            suppressed.append(fips)
    allc = np.arange(g["n"])
    states = {str(sid): _clean(_agg(metric, yi, np.where(p["state_idx"] == k)[0])) for k, sid in enumerate(p["state_ids"])}
    lo, hi = domain(metric)
    m = METRICS[metric]
    return {"metric": metric, "year": YEARS[yi], "label": m["label"], "unit": m["unit"], "sentence": m["sentence"],
            "domain": [lo, hi], "values": values, "suppressed": suppressed, "states": states,
            "nation": _clean(_agg(metric, yi, allc)), "default_county": DEFAULT_COUNTY,
            "years": YEARS, "metrics": [{"id": k, "label": v["label"], "unit": v["unit"]} for k, v in METRICS.items()],
            "note": "Synthetic data. A county with 1 to 10 patients behind a number shows hatched: suppressed."}


def known(fips: str) -> bool:
    return fips in geography()["index"]


def _county_ctx(fips: str):
    g, p = geography(), places()
    i = g["index"].get(fips, g["index"][DEFAULT_COUNTY])
    members = np.where(p["state_idx"] == p["state_idx"][i])[0]
    return g, p, i, members


def fmt(metric: str, v: float | None) -> str:
    if v is None or v != v:
        return "suppressed"
    return f"{v:.1f}%" if METRICS[metric]["unit"] == "%" else f"{v:,.0f} per 1,000"


def profile(fips: str, metric: str, year) -> dict:
    """One row for the county card: values, the state and nation rates and the rank. Patient counts only for
    a published county, and then they are 11 or more."""
    metric = metric if metric in METRICS else DEFAULT_METRIC
    yi = _year_index(year)
    g, p, i, members = _county_ctx(fips)
    cy = county_year(metric, yi)
    status = str(cy["status"][i])
    value = None if status != "ok" else float(cy["rate"][i])
    rep = members[cy["status"][members] == "ok"]
    rank = None
    if value is not None:
        rank = int((cy["rate"][rep] > cy["rate"][i]).sum()) + 1
    sname = g["states"][str(g["state"][i])]
    state_rate = _agg(metric, yi, members)
    nation_rate = _agg(metric, yi, np.arange(g["n"]))
    return {
        "fips": g["fips"][i], "name": g["name"][i], "state": sname, "metric": metric, "year": YEARS[yi],
        "label": METRICS[metric]["label"], "unit": METRICS[metric]["unit"],
        "status": status, "value": _clean(value) if value is not None else None,
        "value_text": fmt(metric, value) if status == "ok" else ("suppressed" if status == "suppressed" else "no data"),
        "patients": int(cy["patients"][i]) if status == "ok" else None,
        "state_value": _clean(state_rate), "state_text": fmt(metric, state_rate),
        "nation_value": _clean(nation_rate), "nation_text": fmt(metric, nation_rate),
        "vs_state": None if value is None else round(value - state_rate, 1),
        "rank": rank, "of": int(len(rep)), "counties_in_state": int(len(members)),
        "suppressed_in_state": int((cy["status"][members] == "suppressed").sum()),
    }


def trend(fips: str, metric: str) -> list[dict]:
    metric = metric if metric in METRICS else DEFAULT_METRIC
    g, p, i, members = _county_ctx(fips)
    allc = np.arange(g["n"])
    rows = []
    for yi, yr in enumerate(YEARS):
        cy = county_year(metric, yi)
        rows.append({"year": yr, "county": _clean(cy["rate"][i]), "state": _clean(_agg(metric, yi, members)),
                     "nation": _clean(_agg(metric, yi, allc)),
                     "county_status": str(cy["status"][i])})
    return rows


def bands(fips: str, metric: str, year) -> list[dict]:
    """The county's rate in each age band beside the state's. A band with a small cell is suppressed."""
    metric = metric if metric in METRICS else DEFAULT_METRIC
    yi = _year_index(year)
    g, p, i, members = _county_ctx(fips)
    c = cells(metric)
    kind = METRICS[metric]["kind"]
    rows = []
    for b, name in enumerate(BANDS):
        n, d = c["num"][i, yi, b], c["den"][i, yi, b]
        rate, status = publishable(np.array([n]), np.array([d]), kind)
        rows.append({"band": name, "county": _clean(rate[0] * _scale(metric)), "status": str(status[0]),
                     "state": _clean(_agg(metric, yi, members, b)),
                     "label": name if status[0] == "ok" else f"{name} ({'suppressed' if status[0] == 'suppressed' else 'no data'})"})
    return rows


def ranking(fips: str, metric: str, year, window: int = 5) -> list[dict]:
    """The state's counties ranked by rate (1 = highest), a window around the selected county. Counties
    that are suppressed or have no data are not ranked and are listed after the last ranked one."""
    metric = metric if metric in METRICS else DEFAULT_METRIC
    yi = _year_index(year)
    g, p, i, members = _county_ctx(fips)
    cy = county_year(metric, yi)
    state_rate = _agg(metric, yi, members)
    ok = members[cy["status"][members] == "ok"]
    order = ok[np.lexsort((ok, -cy["rate"][ok]))]
    rows = []
    for r, j in enumerate(order, start=1):
        rows.append({"rank": r, "fips": g["fips"][j], "county": g["name"][j], "value": _clean(cy["rate"][j]),
                     "vs_state": round(float(cy["rate"][j]) - state_rate, 1), "status": "ok"})
    pos = next((k for k, row in enumerate(rows) if row["fips"] == g["fips"][i]), None)
    if pos is None:                                   # the selected county is suppressed or has no data
        out = rows[: 2 * window + 1]
        out.append({"rank": None, "fips": g["fips"][i], "county": g["name"][i], "value": None, "vs_state": None,
                    "status": str(cy["status"][i])})
        return out
    lo = max(0, min(pos - window, len(rows) - (2 * window + 1)))
    return rows[lo: lo + 2 * window + 1]
