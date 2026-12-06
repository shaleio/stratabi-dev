"""ED Forecast: two Lambda functions over a synthetic emergency department (hospital.py), the SARIMA
forecaster (sarima.py, the same file as the cost-forecast example) and the census model (census.py).
All data is synthetic.

  forecast  lambda_index 0   tiles census_chart, arrivals_chart, kpi_peak, kpi_days, projection_table:
                             they follow the scenario controls
  history   lambda_index 1   tiles kpi_accuracy, season_chart, pattern_heatmap: they load once

Each follows the StrataBI tile Lambda contract: write the result to status_context.result_s3_key, report
through the status writer when the run is asynchronous, and return {"status", "message"}. Page inputs arrive
nested under inputs.inputs: horizon, level, surge, beds, threshold, los.
"""
from __future__ import annotations

import os

# The models solve many small (about 180 x 180) systems. A multi-threaded BLAS spends longer starting
# threads than solving them, so use one thread; set before numpy is imported.
for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_var, "1")

import datetime as dt  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import time  # noqa: E402
from functools import lru_cache  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import census  # noqa: E402
import hospital  # noqa: E402

HORIZONS = (7, 14, 21, 28)
LEVELS = (80, 90, 95)
THRESHOLDS = (85, 90, 95, 100)
SURGE = (-30.0, 60.0)
BEDS = (250, 420)
LOS = (-30.0, 30.0)
DEFAULTS = {"horizon": 14, "level": 90, "surge": 0.0, "beds": hospital.BEDS, "threshold": 95, "los": 0.0}
HISTORY_DAYS = 56
BACKTEST_RUNS = 12                 # blind 14-day runs, four weeks apart: the past year
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

_s3 = None


def _client(name="s3"):
    import boto3
    global _s3
    if name == "s3":
        if _s3 is None:
            _s3 = boto3.client("s3")
        return _s3
    return boto3.client(name)


# ------------------------------------------------------------------------------------------ inputs --
def _inputs(event: dict) -> dict:
    raw = event.get("inputs") or {}
    if isinstance(raw, dict) and isinstance(raw.get("inputs"), dict):
        raw = raw["inputs"]
    return raw if isinstance(raw, dict) else {}


def _number(v, default: float, lo: float, hi: float) -> float:
    if isinstance(v, dict):
        v = v.get("value")
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(x):
        return default
    return min(hi, max(lo, x))


def _choice(v, allowed, default, percent=False):
    """One of the allowed values, or the default; with percent=True a fraction (0.9) is read as 90."""
    x = _number(v, default, -1e9, 1e9)
    if percent and 0 < x < 1:
        x *= 100
    return int(round(x)) if int(round(x)) in allowed else default


def parse(p: dict) -> census.Plan:
    return census.Plan(
        horizon=_choice(p.get("horizon"), HORIZONS, DEFAULTS["horizon"]),
        level=_choice(p.get("level"), LEVELS, DEFAULTS["level"], percent=True) / 100,
        surge_pct=round(_number(p.get("surge"), 0.0, *SURGE), 1),
        beds=int(round(_number(p.get("beds"), hospital.BEDS, *BEDS))),
        threshold_pct=float(_choice(p.get("threshold"), THRESHOLDS, DEFAULTS["threshold"])),
        los_pct=round(_number(p.get("los"), 0.0, *LOS), 1),
    )


@lru_cache(maxsize=32)
def _project(plan: census.Plan) -> dict:
    return census.project(plan)


def _day(d: dt.date) -> str:
    return f"{WEEKDAYS[d.weekday()]} {d.day} {d.strftime('%b')}"


# ------------------------------------------------------------------------------------ forecast tiles --
def census_frame(plan: census.Plan) -> pd.DataFrame:
    out = _project(plan)
    d = hospital.daily()
    hist_days = pd.to_datetime(d["day"][-HISTORY_DAYS:])
    fut_days = pd.to_datetime([np.datetime64(x.isoformat()) for x in out["dates"]])
    med, lo, hi = out["census"]
    likely = np.where(out["p_over"] >= 0.5, med, np.nan)
    last = float(d["census"][-1])
    df = pd.DataFrame({
        "day": list(hist_days) + list(fut_days),
        "census": np.r_[d["census"][-HISTORY_DAYS:], np.full(plan.horizon, np.nan)],
        "median": np.r_[np.full(HISTORY_DAYS - 1, np.nan), last, med],
        "lo": np.r_[np.full(HISTORY_DAYS - 1, np.nan), last, lo],
        "hi": np.r_[np.full(HISTORY_DAYS - 1, np.nan), last, hi],
        "likely_over": np.r_[np.full(HISTORY_DAYS, np.nan), likely],
    })
    df["beds"] = float(plan.beds)
    df["threshold_beds"] = out["threshold_beds"]
    df["band_label"] = f"{round(100 * plan.level)}% interval"
    df["beds_label"] = f"Staffed beds ({plan.beds})"
    df["threshold_label"] = f"Alert at {plan.threshold_pct:.0f}% ({out['threshold_beds']:.0f} beds)"
    return df.round(2)


def arrivals_frame(plan: census.Plan) -> pd.DataFrame:
    out = _project(plan)
    d = hospital.daily()
    med, lo, hi = out["arrivals"]
    days = list(pd.to_datetime(d["day"][-HISTORY_DAYS:])) + list(pd.to_datetime([np.datetime64(x.isoformat()) for x in out["dates"]]))
    nan = np.full(HISTORY_DAYS, np.nan)
    df = pd.DataFrame({
        "day": days,
        "arrivals": np.r_[d["arrivals"][-HISTORY_DAYS:], np.full(plan.horizon, np.nan)],
        "median": np.r_[nan, med], "lo": np.r_[nan, lo], "hi": np.r_[nan, hi],
        "base": np.r_[nan, out["arrivals_base"]] if plan.surge_pct else np.full(HISTORY_DAYS + plan.horizon, np.nan),
    })
    df["forecast_label"] = f"Forecast, {out['model']}" + (f", surge {plan.surge_pct:+.0f}%" if plan.surge_pct else "")
    df["band_label"] = f"{round(100 * plan.level)}% interval"
    return df.round(2)


def kpi_peak_frame(plan: census.Plan) -> pd.DataFrame:
    out = _project(plan)
    med = out["census"][0]
    i = int(np.argmax(med))
    return pd.DataFrame([{
        "peak_census": float(med[i]), "peak_occ": 100 * float(med[i]) / plan.beds, "peak_day": _day(out["dates"][i]),
        "beds": plan.beds, "horizon": plan.horizon,
        "room": (f"{plan.beds - float(med[i]):.0f} beds free" if med[i] <= plan.beds
                 else f"{float(med[i]) - plan.beds:.0f} beds short"),
        "now": int(hospital.daily()["census"][-1]), "now_occ": 100 * float(hospital.daily()["census"][-1]) / plan.beds,
    }]).round(1)


def kpi_days_frame(plan: census.Plan) -> pd.DataFrame:
    out = _project(plan)
    likely = [out["dates"][k] for k in range(plan.horizon) if out["p_over"][k] >= 0.5]
    first = f"First likely: {_day(likely[0])}." if likely else "No day is more likely than not."
    return pd.DataFrame([{
        "expected_days": out["expected_days_over"], "likely_days": out["likely_days_over"],
        "full_days": out["expected_days_full"], "horizon": plan.horizon, "threshold_pct": plan.threshold_pct,
        "first": first}]).round(1)


def projection_frame(plan: census.Plan) -> pd.DataFrame:
    out = _project(plan)
    a_med, a_lo, a_hi = out["arrivals"]
    c_med, c_lo, c_hi = (x.round(0) for x in out["census"])
    p = out["p_over"]
    status = np.where(p >= 0.5, "Over", np.where(p >= 0.2, "Watch", "OK"))
    return pd.DataFrame({
        "date": [x.isoformat() for x in out["dates"]], "dow": [WEEKDAYS[x.weekday()] for x in out["dates"]],
        "arrivals": a_med.round(0), "arrivals_lo": a_lo.round(0), "arrivals_hi": a_hi.round(0),
        "ed_admissions": out["ed_admissions"].round(0), "electives": out["electives"].round(1),
        "census": c_med, "census_lo": c_lo, "census_hi": c_hi,
        "occupancy_pct": (100 * c_med / plan.beds).round(1), "p_over_pct": (100 * p).round(0), "status": status,
    })


# ------------------------------------------------------------------------------------- history tiles --
@lru_cache(maxsize=1)
def _backtest() -> dict:
    return census.backtest(runs=BACKTEST_RUNS, step=28, horizon=14, level=0.90)


def kpi_accuracy_frame(_plan=None) -> pd.DataFrame:
    bt = _backtest()
    return pd.DataFrame([{
        "mape_census": bt["mape_census"], "mape_census_naive": bt["mape_census_naive"],
        "mape_arrivals": bt["mape_arrivals"], "mape_arrivals_naive": bt["mape_arrivals_naive"],
        "inside": bt["inside"], "days": bt["days"], "runs": len(bt["runs"]), "horizon": bt["horizon"],
        "inside_pct": 100 * bt["inside"] / bt["days"], "model": bt["model"]}]).round(2)


def season_frame(_plan=None) -> pd.DataFrame:
    d = hospital.daily()
    y = d["arrivals"].astype(float)
    n = len(y)
    idx = census.annual_index(n)
    mean28 = pd.Series(y).rolling(28, center=True, min_periods=14).mean().to_numpy()
    dates = census._dates(0, n)
    hol = hospital.holidays(hospital.START, hospital.END)
    return pd.DataFrame({
        "day": pd.to_datetime(d["day"]), "arrivals": y, "mean28": mean28,
        "season_pct": [100 * (idx[census._doy(x) - 1] - 1) for x in dates],
        "holiday": [y[i] if dates[i] in hol else np.nan for i in range(n)],
        "occupancy_pct": 100 * d["census"] / hospital.BEDS,
    }).round(2)


def heatmap_frame(_plan=None) -> pd.DataFrame:
    h = hospital.hours()["arrivals"]
    n = hospital.N_DAYS
    hol = hospital.holidays(hospital.START, hospital.END)
    days = census._dates(n - 91, 91)
    block = h[24 * (n - 91):].reshape(91, 24).astype(float)
    rows = []
    for wd in range(7):
        sel = [i for i, x in enumerate(days) if x.weekday() == wd and x not in hol]
        mean = block[sel].mean(axis=0)
        rows += [{"weekday": WEEKDAYS[wd], "hour": hr, "arrivals": round(float(mean[hr]), 2)} for hr in range(24)]
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------------------- results --
def _report(event: dict, status: dict) -> None:
    arn = event.get("status_writer_lambda_arn")
    if event.get("invocation") != "sync" and arn:
        _client("lambda").invoke(FunctionName=arn, InvocationType="Event", Payload=json.dumps(status).encode())


def _write(event: dict, body: bytes, content_type: str, message: str) -> dict:
    ctx = event.get("status_context") or {}
    _client().put_object(Bucket=ctx["system_bucket"], Key=ctx["result_s3_key"], Body=body,
                         ContentType=content_type, CacheControl="no-store")
    status = {**ctx, "status": "SUCCEEDED", "message": message}
    _report(event, status)
    return {"status": "SUCCEEDED", "message": message}


def _frame(event: dict, df: pd.DataFrame) -> dict:
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    return _write(event, buf.getvalue(), "application/vnd.apache.parquet", f"{len(df)} row(s)")


def _fail(event: dict, message: str) -> dict:
    status = {**(event.get("status_context") or {}), "status": "FAILED", "message": message[:900]}
    _report(event, status)
    return {"status": "FAILED", "message": message[:900]}


def _tile_id(event: dict) -> str:
    return str((event.get("tile") or {}).get("id") or event.get("tile_id") or "")


def _timed(event: dict, work):
    t0 = time.perf_counter()
    try:
        out = work()
    except Exception as exc:  # noqa: BLE001 - a tile must get an answer, not a stack trace
        print(json.dumps({"tile": _tile_id(event), "error": type(exc).__name__, "detail": str(exc)[:300]}))
        return _fail(event, "ED Forecast could not answer that.")
    print(json.dumps({"run_id": event.get("run_id"), "tile": _tile_id(event), "ms": round(1000 * (time.perf_counter() - t0), 1)}))
    return out


FORECAST_TILES = {"census_chart": census_frame, "arrivals_chart": arrivals_frame, "kpi_peak": kpi_peak_frame,
                  "kpi_days": kpi_days_frame, "projection_table": projection_frame}
HISTORY_TILES = {"kpi_accuracy": kpi_accuracy_frame, "season_chart": season_frame, "pattern_heatmap": heatmap_frame}


def forecast_handler(event, context=None):
    work = FORECAST_TILES.get(_tile_id(event))
    if work is None:
        return _fail(event, f"Unknown tile {_tile_id(event)[:40]}.")
    plan = parse(_inputs(event))
    return _timed(event, lambda: _frame(event, work(plan)))


def history_handler(event, context=None):
    work = HISTORY_TILES.get(_tile_id(event))
    if work is None:
        return _fail(event, f"Unknown tile {_tile_id(event)[:40]}.")
    return _timed(event, lambda: _frame(event, work()))
