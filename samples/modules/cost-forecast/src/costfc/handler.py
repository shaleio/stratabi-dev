"""Cost Forecast: two Lambda functions over a synthetic cost ledger (ledger.py) and three numpy models:
SARIMA (sarima.py), classical decomposition (decompose.py) and a log-log driver regression with a
scenario projection through it (regression.py). All data is synthetic.

  forecast  lambda_index 0   tiles forecast_chart, decomposition, backtest_chart, kpi_forecast, kpi_accuracy;
                             and a direct call for any series: {"series": [...], "horizon": 12, ...}
  drivers   lambda_index 1   tiles elasticities, kpi_scenario, projection_table; the app operation "scenario"

Each tile call follows the StrataBI tile Lambda contract: write the result to status_context.result_s3_key,
report through the status writer when the run is asynchronous, and return {"status", "message"}. Page
inputs arrive nested under inputs.inputs: center, category, horizon, level, seasonal, order (the controls
on the page) and scenario (set by the scenario designer app: 16 numbers, the driver paths in percent).
"""
from __future__ import annotations

import os

# The models solve many small systems (a direct call may send up to 600 values). A multi-threaded BLAS
# spends longer starting threads than solving them, so use one thread; set before numpy is imported.
for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_var, "1")

import io  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import time  # noqa: E402
from functools import lru_cache  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import decompose  # noqa: E402
import ledger  # noqa: E402
import regression  # noqa: E402
import sarima  # noqa: E402

HORIZONS = (6, 12, 18, 24, 36)
LEVELS = (80, 90, 95, 99)
HOLDOUT = 12
KNOTS = 4                       # scenario knots per driver: at 1/4, 1/2, 3/4 and all of the horizon
SCENARIO_LIMIT = 50.0           # percent, either way
DRIVER_HISTORY = 24             # months of driver history the app draws
MAX_SERIES = 600                # values a direct call may send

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


def _first(v):
    if isinstance(v, dict):
        v = v.get("value")
    if isinstance(v, (list, tuple)) and len(v) <= 1:
        v = v[0] if v else None
    return v


def _choice(v, allowed, default):
    v = _first(v)
    return v if isinstance(v, str) and v in allowed else default


def _int_choice(v, allowed, default):
    try:
        x = int(float(_first(v)))
    except (TypeError, ValueError):
        return default
    return x if x in allowed else default


def _level(v) -> int:
    try:
        x = float(_first(v))
    except (TypeError, ValueError):
        return 95
    if 0 < x < 1:
        x *= 100
    x = int(round(x))
    return x if x in LEVELS else 95


def _seasonal(v) -> bool:
    if isinstance(v, (list, tuple)):          # a checklist sends the ticked values
        return "on" in v
    v = _first(v)
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() not in ("off", "false", "0", "no")


def _scenario(v) -> tuple:
    """16 finite numbers in percent (four knots per driver), clamped; anything else is no change."""
    if not isinstance(v, (list, tuple)) or len(v) != KNOTS * len(ledger.DRIVERS):
        return (0.0,) * (KNOTS * len(ledger.DRIVERS))
    out = []
    for x in v:
        try:
            f = float(x)
        except (TypeError, ValueError):
            f = 0.0
        if not math.isfinite(f):
            f = 0.0
        out.append(round(min(SCENARIO_LIMIT, max(-SCENARIO_LIMIT, f)), 2))
    return tuple(out)


def parse(p: dict) -> dict:
    return {
        "center": _choice(p.get("center"), ["ALL", *ledger.CENTERS], "ALL"),
        "category": _choice(p.get("category"), ["ALL", *ledger.CATEGORIES], "ALL"),
        "horizon": _int_choice(p.get("horizon"), HORIZONS, 12),
        "level": _level(p.get("level")),
        "seasonal": _seasonal(p.get("seasonal", "on")),
        "order": sarima.parse_order(_first(p.get("order"))),
        "scenario": _scenario(p.get("scenario")),
    }


# ---------------------------------------------------------------------------------- models, cached --
# A warm function keeps these between calls, so the tiles of one page that land on the same instance
# fit each model once.
@lru_cache(maxsize=64)
def _forecast(center, category, horizon, level, seasonal, order) -> sarima.Forecast:
    return sarima.forecast(ledger.series(center, category), horizon, level / 100, seasonal, 12, order, log=True)


@lru_cache(maxsize=64)
def _backtest(center, category, level, seasonal, order) -> dict:
    return sarima.backtest(ledger.series(center, category), HOLDOUT, level / 100, seasonal, 12, order, log=True)


@lru_cache(maxsize=32)
def _regression(center, category) -> regression.Regression:
    return regression.fit(ledger.series(center, category), ledger.drivers(), ledger.DRIVERS, _month_of_year())


@lru_cache(maxsize=8)
def _driver_base(horizon: int) -> dict:
    """Each driver's own base path: an airline model, SARIMA(0,1,1)(0,1,1)12 on its log."""
    return {k: sarima.forecast(v, horizon, 0.95, True, 12, (0, 1, 1), log=True).mean
            for k, v in ledger.drivers().items()}


def _month_of_year() -> np.ndarray:
    return (ledger.months().astype(int) % 12) + 1


def _future_months(horizon: int) -> np.ndarray:
    return ledger.months()[-1] + np.arange(1, horizon + 1)


def _ts(m: np.ndarray) -> pd.DatetimeIndex:
    return pd.to_datetime(m.astype("datetime64[D]"))


def _paths(s: dict) -> dict:
    """{driver: fractional change against its base path, month by month over the horizon}."""
    knots = np.asarray(s["scenario"], dtype=float).reshape(len(ledger.DRIVERS), KNOTS) / 100.0
    return {k: regression.ramp(knots[i], s["horizon"]) for i, k in enumerate(ledger.DRIVERS)}


def _scenario_factors(s: dict, reg: regression.Regression) -> np.ndarray:
    """exp(sum_k b_k log(1 + d_k(t))) for each future month t."""
    paths = _paths(s)
    b = dict(zip(reg.names, reg.coef[1:1 + len(reg.names)]))
    eta = sum(b[k] * np.log1p(np.maximum(paths[k], -0.95)) for k in ledger.DRIVERS)
    return np.exp(eta)


def _what(s: dict) -> str:
    c = "all cost centers" if s["center"] == "ALL" else s["center"]
    k = "all categories" if s["category"] == "ALL" else s["category"].lower()
    return f"{c}, {k}"


def _model_label(s: dict, fc: sarima.Forecast) -> str:
    how = "auto (AICc)" if s["order"] is None else "fixed"
    return f"{fc.fit.spec.label()}, {how}"


# ------------------------------------------------------------------------------------ tile frames --
def forecast_frame(s: dict) -> pd.DataFrame:
    """History, the base forecast with its interval, and the scenario line, one row per month."""
    y = ledger.series(s["center"], s["category"])
    fc = _forecast(s["center"], s["category"], s["horizon"], s["level"], s["seasonal"], s["order"])
    factor = _scenario_factors(s, _regression(s["center"], s["category"]))
    n, h = len(y), s["horizon"]
    drawn = any(s["scenario"])                    # no scenario line until one is drawn
    lines = ["base", "lo", "hi", "scenario"]
    hist = pd.DataFrame({"month": _ts(ledger.months()), "actual": y / 1e6, **{c: np.nan for c in lines}})
    hist.loc[n - 1, lines if drawn else lines[:3]] = y[-1] / 1e6   # the lines start at the last actual month
    scen = fc.mean * factor / 1e6 if drawn else np.full(h, np.nan)
    fut = pd.DataFrame({"month": _ts(_future_months(h)), "actual": np.nan, "base": fc.mean / 1e6,
                        "lo": fc.lo / 1e6, "hi": fc.hi / 1e6, "scenario": scen})
    df = pd.concat([hist, fut], ignore_index=True)
    df["base_label"] = f"Base forecast, {fc.fit.spec.label()}"
    df["band_label"] = f"{s['level']}% interval"
    df["scenario_label"] = "Scenario" if any(s["scenario"]) else "Scenario (no driver change yet)"
    assert len(df) == n + h
    return df.round(6)


def decomposition_frame(s: dict) -> pd.DataFrame:
    y = ledger.series(s["center"], s["category"])
    d = decompose.decompose(y, 12)
    return pd.DataFrame({
        "month": _ts(ledger.months()), "observed": y / 1e6, "trend": d["trend"] / 1e6,
        "seasonal_pct": 100 * (d["seasonal"] - 1), "residual_pct": 100 * (d["residual"] - 1),
    }).round(5)


def backtest_frame(s: dict) -> pd.DataFrame:
    y = ledger.series(s["center"], s["category"])
    bt = _backtest(s["center"], s["category"], s["level"], s["seasonal"], s["order"])
    show = 36
    m = _ts(ledger.months()[-show:])
    nan = np.full(show - HOLDOUT, np.nan)
    fc = bt["forecast"]
    return pd.DataFrame({
        "month": m, "actual": y[-show:] / 1e6,
        "holdout_fc": np.r_[nan, fc.mean / 1e6], "lo": np.r_[nan, fc.lo / 1e6], "hi": np.r_[nan, fc.hi / 1e6],
        "naive": np.r_[nan, bt["naive"] / 1e6],
        "lab_model": f"{bt['model']}: MAPE {bt['mape']:.1f}%",
        "lab_naive": f"Seasonal naive: MAPE {bt['mape_naive']:.1f}%",
    }).round(6)


def kpi_forecast_frame(s: dict) -> pd.DataFrame:
    y = ledger.series(s["center"], s["category"])
    fc = _forecast(s["center"], s["category"], s["horizon"], s["level"], s["seasonal"], s["order"])
    total, lo, hi = fc.total_interval()
    h = s["horizon"]
    before = float(y[-h:].sum())
    return pd.DataFrame([{
        "total_m": total / 1e6, "lo_m": lo / 1e6, "hi_m": hi / 1e6, "horizon": h, "level_pct": s["level"],
        "change_pct": 100 * (total / before - 1), "what": _what(s), "model": _model_label(s, fc)}]).round(4)


def kpi_accuracy_frame(s: dict) -> pd.DataFrame:
    bt = _backtest(s["center"], s["category"], s["level"], s["seasonal"], s["order"])
    inside = int(round(bt["coverage"] * HOLDOUT))
    return pd.DataFrame([{
        "mape": bt["mape"], "mape_naive": bt["mape_naive"], "inside": inside, "holdout": HOLDOUT,
        "level_pct": s["level"], "model": bt["model"],
        "verdict": "beats" if bt["mape"] < bt["mape_naive"] else "does not beat"}]).round(3)


def elasticity_frame(s: dict) -> pd.DataFrame:
    reg = _regression(s["center"], s["category"])
    rows = reg.elasticities(s["level"] / 100)
    true = ledger.ELASTICITY.get(s["category"]) if s["category"] != "ALL" else None
    df = pd.DataFrame(rows)
    df["label"] = [ledger.DRIVER_LABEL[k] for k in df["driver"]]
    df["err_hi"] = df["hi"] - df["elasticity"]
    df["err_lo"] = df["elasticity"] - df["lo"]
    df["generator"] = [true[i] if true else np.nan for i in range(len(df))]
    df["r2"] = reg.r2
    df["n"] = reg.n
    df["level_pct"] = s["level"]
    df["band_label"] = f"Fitted, {s['level']}% interval (HAC); R² {reg.r2:.3f}, {reg.n} months"
    df["gen_label"] = ("Generator's value (synthetic data)" if true else
                       "Generator's value: pick one category to compare")
    return df[["driver", "label", "elasticity", "lo", "hi", "err_lo", "err_hi", "se", "generator", "r2", "n",
               "level_pct", "band_label", "gen_label"]].iloc[::-1].round(4)   # reversed: the first driver on top


def _scenario_summary(s: dict) -> dict:
    reg = _regression(s["center"], s["category"])
    fc = _forecast(s["center"], s["category"], s["horizon"], s["level"], s["seasonal"], s["order"])
    paths = _paths(s)
    end = {k: float(paths[k][-1]) for k in ledger.DRIVERS}
    at_end = reg.scenario_factor(end, s["level"] / 100)
    factor = _scenario_factors(s, reg)
    base_total = float(fc.mean.sum())
    delta = float((fc.mean * (factor - 1)).sum())
    lever = max(at_end["contrib"].items(), key=lambda kv: abs(kv[1]))
    return {"reg": reg, "fc": fc, "end": end, "at_end": at_end, "factor": factor, "base_total": base_total,
            "delta": delta, "lever": lever}


def kpi_scenario_frame(s: dict) -> pd.DataFrame:
    x = _scenario_summary(s)
    a = x["at_end"]
    if not any(s["scenario"]):
        note = "No driver change yet. Drag a driver path in the scenario designer, then Apply scenario."
    else:
        k, c = x["lever"]
        sign = "+" if x["delta"] >= 0 else "-"
        note = (f"{sign}${abs(x['delta']) / 1e6:,.2f} M over {s['horizon']} months. In month {s['horizon']}: "
                f"{100 * (a['lo'] - 1):+.1f}% to {100 * (a['hi'] - 1):+.1f}% ({s['level']}%, elasticity "
                f"uncertainty). Biggest lever: {ledger.DRIVER_LABEL[k].lower()} ({100 * c:+.1f}%).")
    return pd.DataFrame([{"impact_pct": 100 * (a["factor"] - 1), "lo_pct": 100 * (a["lo"] - 1),
                          "hi_pct": 100 * (a["hi"] - 1), "delta_m": x["delta"] / 1e6,
                          "base_m": x["base_total"] / 1e6, "horizon": s["horizon"], "note": note}]).round(4)


def projection_frame(s: dict) -> pd.DataFrame:
    x = _scenario_summary(s)
    fc, factor = x["fc"], x["factor"]
    paths = _paths(s)
    df = pd.DataFrame({
        "period": [str(m) for m in _future_months(s["horizon"])],
        "base": (fc.mean / 1e6).round(4), "lo": (fc.lo / 1e6).round(4), "hi": (fc.hi / 1e6).round(4),
        "scenario": (fc.mean * factor / 1e6).round(4), "change_pct": (100 * (factor - 1)).round(2),
    })
    for k in ledger.DRIVERS:
        df[f"{k}_pct"] = (100 * paths[k]).round(2)
    return df


# --------------------------------------------------------------------------------- app operation --
def app_scenario(args: dict) -> dict:
    """What the scenario designer draws: each driver's recent history, its base path over the horizon,
    its elasticity for the selected ledger line, and the effect of the path the user drew."""
    s = parse({"center": args.get("center"), "category": args.get("category"), "horizon": args.get("horizon"),
               "level": args.get("level"), "scenario": args.get("path")})
    reg = _regression(s["center"], s["category"])
    base = _driver_base(s["horizon"])
    el = {r["driver"]: r for r in reg.elasticities(s["level"] / 100)}
    hist_m = [str(m) for m in ledger.months()[-DRIVER_HISTORY:]]
    fut_m = [str(m) for m in _future_months(s["horizon"])]
    paths = _paths(s)
    end = {k: float(paths[k][-1]) for k in ledger.DRIVERS}
    at_end = reg.scenario_factor(end, s["level"] / 100)
    drivers = []
    for k in ledger.DRIVERS:
        v = ledger.drivers()[k]
        drivers.append({
            "id": k, "label": ledger.DRIVER_LABEL[k], "unit": ledger.DRIVER_UNIT[k],
            "history": [round(float(x), 3) for x in v[-DRIVER_HISTORY:]],
            "base": [round(float(x), 3) for x in base[k]],
            "elasticity": round(el[k]["elasticity"], 4), "lo": round(el[k]["lo"], 4), "hi": round(el[k]["hi"], 4),
            "effect_pct": round(100 * at_end["contrib"][k], 3),
        })
    return {"what": _what(s), "horizon": s["horizon"], "level": s["level"], "history_months": hist_m,
            "future_months": fut_m, "drivers": drivers, "knots": KNOTS, "limit": SCENARIO_LIMIT,
            "impact_pct": round(100 * (at_end["factor"] - 1), 3), "impact_lo_pct": round(100 * (at_end["lo"] - 1), 3),
            "impact_hi_pct": round(100 * (at_end["hi"] - 1), 3), "r2": round(reg.r2, 4),
            "synthetic": True}


# ------------------------------------------------------------------------- generic forecast (direct) --
def forecast_series(event: dict) -> dict:
    """Any regular series in, forecast out, for a direct Lambda invoke (not a tile):
        {"series": [...], "start": "2019-01", "period": 12, "horizon": 12, "level": 0.95,
         "seasonal": true, "order": "auto" | "1,1,1", "log": true, "holdout": 12}
    Returns the chosen model, the forecast with its interval and, with holdout > 0, the backtest."""
    raw = event.get("series")
    if not isinstance(raw, list) or not 2 <= len(raw) <= MAX_SERIES:
        return {"status": "FAILED", "message": f"series must be a list of 2 to {MAX_SERIES} numbers"}
    try:
        y = np.asarray([float(v) for v in raw], dtype=float)
    except (TypeError, ValueError):
        return {"status": "FAILED", "message": "series must hold numbers only"}
    if not np.all(np.isfinite(y)):
        return {"status": "FAILED", "message": "series has a missing or infinite value"}
    period = int(event.get("period", 12))
    horizon = int(event.get("horizon", 12))
    level = float(event.get("level", 0.95))
    seasonal = bool(event.get("seasonal", True)) and period > 1
    log = bool(event.get("log", True))
    holdout = int(event.get("holdout", 0))
    order = sarima.parse_order(event.get("order"))
    if not (1 <= period <= 52 and 1 <= horizon <= 120 and 0.5 <= level < 1 and 0 <= holdout < len(y) // 3):
        return {"status": "FAILED", "message": "period 1-52, horizon 1-120, level 0.5-0.999, holdout under a third"}
    if log and np.any(y <= 0):
        return {"status": "FAILED", "message": "log=true needs positive values (send log=false)"}
    if len(y) < (2 * period if seasonal else 0) + 16:
        return {"status": "FAILED", "message": "series too short for this model"}
    try:
        fc = sarima.forecast(y, horizon, level, seasonal, period, order, log)
        out = {"status": "SUCCEEDED", "model": fc.fit.spec.label(), "aicc": round(fc.fit.aicc, 4),
               "params": fc.fit.params(), "level": level,
               "forecast": [{"step": i + 1, "median" if log else "mean": float(fc.mean[i]), "lo": float(fc.lo[i]),
                             "hi": float(fc.hi[i])} for i in range(horizon)]}
        start = event.get("start")
        if isinstance(start, str) and period == 12:
            first = np.datetime64(start, "M") + np.timedelta64(len(y), "M")
            for i, row in enumerate(out["forecast"]):
                row["month"] = str(first + np.timedelta64(i, "M"))
        if holdout:
            bt = sarima.backtest(y, holdout, level, seasonal, period, order, log)
            out["backtest"] = {"model": bt["model"], "mape": bt["mape"], "mape_naive": bt["mape_naive"],
                               "coverage": bt["coverage"]}
        return out
    except (ValueError, np.linalg.LinAlgError) as exc:
        return {"status": "FAILED", "message": str(exc)[:300]}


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


def _json(event: dict, payload: dict) -> dict:
    return _write(event, json.dumps(payload).encode(), "application/json", "ok")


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
        return _fail(event, "Cost Forecast could not answer that.")
    print(json.dumps({"run_id": event.get("run_id"), "tile": _tile_id(event), "ms": round(1000 * (time.perf_counter() - t0), 1)}))
    return out


# ------------------------------------------------------------------------------------ entry points --
FORECAST_TILES = {"forecast_chart": forecast_frame, "decomposition": decomposition_frame,
                  "backtest_chart": backtest_frame, "kpi_forecast": kpi_forecast_frame,
                  "kpi_accuracy": kpi_accuracy_frame}
DRIVER_TILES = {"elasticities": elasticity_frame, "kpi_scenario": kpi_scenario_frame,
                "projection_table": projection_frame}


def forecast_handler(event, context=None):
    if "series" in event and "status_context" not in event:
        return forecast_series(event)
    s = parse(_inputs(event))
    work = FORECAST_TILES.get(_tile_id(event))
    if work is None:
        return _fail(event, f"Unknown tile {_tile_id(event)[:40]}.")
    return _timed(event, lambda: _frame(event, work(s)))


def drivers_handler(event, context=None):
    app = event.get("app")
    if isinstance(app, dict):
        if app.get("op") != "scenario":
            return _fail(event, "Unknown operation.")
        args = app.get("args") if isinstance(app.get("args"), dict) else {}
        return _timed(event, lambda: _json(event, app_scenario(args)))
    s = parse(_inputs(event))
    work = DRIVER_TILES.get(_tile_id(event))
    if work is None:
        return _fail(event, f"Unknown tile {_tile_id(event)[:40]}.")
    return _timed(event, lambda: _frame(event, work(s)))
