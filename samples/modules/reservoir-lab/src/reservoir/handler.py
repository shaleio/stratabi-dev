"""Reservoir Lab: three Lambda functions over one deterministic reservoir and economics model (model.py).
All data is synthetic.

  scenarios  lambda_index 0   tiles rate_profiles, npv_curve, scenario_table
  selected   lambda_index 1   tiles dca_fit, cashflow           (the rate chosen in the rate input)
  kpis       lambda_index 2   tiles kpi_best, kpi_npv, kpi_eur, kpi_rf (one row, four cards)

Each follows the StrataBI tile Lambda contract: write the result to status_context.result_s3_key, report
through the status writer when the run is asynchronous, and return {"status", "message"}. Page inputs
arrive nested under inputs.inputs.
"""
from __future__ import annotations

import io
import json
import time

import numpy as np
import pandas as pd

import model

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


def _number(p: dict, key: str, default: float, lo: float, hi: float) -> float:
    v = p.get(key)
    if isinstance(v, dict):
        v = v.get("value")
    if isinstance(v, list):
        v = v[0] if v else None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x or x in (float("inf"), float("-inf")):
        return default
    return min(hi, max(lo, x))


def parse(p: dict) -> tuple[dict, int]:
    d, lim = model.DEFAULT, model.LIMITS
    econ = {k: _number(p, k, d[k], *lim[k]) for k in ("price", "discount", "opex_var", "opex_fixed")}
    rate = int(round(_number(p, "rate", d["rate"], 100, 5000)))
    return econ, rate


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


# ------------------------------------------------------------------------------------------ frames --
def _label(rate: int) -> str:
    return f"{rate:,} STB/d"


def profiles_frame(econ: dict, rate: int) -> pd.DataFrame:
    parts = []
    for r in model.RATES:
        sim, _ = model.run(econ, r)
        n = sim["months"]
        parts.append(pd.DataFrame({
            "scenario": _label(r), "rate": r, "year": np.arange(n) / 12.0, "q": sim["q"].round(1),
            "pressure": sim["p"].round(0), "cum_mmstb": (sim["cum"] / 1e6).round(4),
            "rf_pct": (100 * sim["cum"] / model.FIELD["ooip"]).round(3),
            "selected": 1 if r == rate else 0}))
    return pd.concat(parts, ignore_index=True)


def curve_frame(econ: dict, rate: int) -> pd.DataFrame:
    rows = [model.summary(econ, r) for r in model.GRID]
    df = pd.DataFrame(rows)
    best = df["npv_musd"].idxmax()
    df["npv_scn"] = np.where(df["rate"].isin(model.RATES), df["npv_musd"], np.nan)
    df["npv_best"] = np.nan
    df.loc[best, "npv_best"] = df.loc[best, "npv_musd"]
    df["npv_sel"] = np.where(df["rate"] == rate, df["npv_musd"], np.nan)
    return df[["rate", "npv_musd", "npv_scn", "npv_best", "npv_sel", "eur_mmstb", "rf_pct", "capex_musd",
               "irr_pct"]].round(3)


def table_frame(econ: dict, rate: int) -> pd.DataFrame:
    best = model.best_rate(econ)["rate"]
    rows = [model.summary(econ, r) for r in model.RATES]
    df = pd.DataFrame(rows)
    df["flag"] = [", ".join(x for x in ("selected" if r == rate else "", "best rate" if r == best else "") if x)
                  for r in df["rate"]]
    return df[["rate", "plateau_years", "eur_mmstb", "rf_pct", "life_years", "capex_musd", "npv_musd",
               "irr_pct", "payback_years", "flag"]].round(3)


def _lab(f: dict) -> str:
    name = {"exponential": "Exponential", "hyperbolic": "Hyperbolic", "harmonic": "Harmonic"}[f["kind"]]
    return (f"{name}: qi {f['qi']:,.0f} STB/d, Di {100 * f['di']:.0f}%/yr, b {f['b']:.2f}, "
            f"R2 {f['r2']:.3f}, EUR {f['eur_mmstb']:.2f} MMSTB")


def dca_frame(econ: dict, rate: int) -> pd.DataFrame:
    d = model.dca(econ, rate)
    sim, start, end = d["sim"], d["start"], d["end"]
    n = sim["months"]
    length = min(model.HORIZON, max(n, start + max(len(v) for v in d["forecast"].values())))
    year = np.arange(length) / 12.0
    nan = lambda: np.full(length, np.nan)  # noqa: E731
    obs, mod = nan(), nan()
    obs[:end] = d["obs"][:end]
    mod[:n] = sim["q"]
    cols = {"year": year, "observed": obs.round(1), "model": mod.round(1)}
    for key, name in (("hyperbolic", "fit_hyp"), ("exponential", "fit_exp"), ("harmonic", "fit_har")):
        col = nan()
        qf = d["forecast"][key]
        m = min(len(qf), length - start)
        col[start:start + m] = qf[:m]
        cols[name] = col.round(1)
    df = pd.DataFrame(cols)
    df["fit_start_year"] = start / 12.0
    df["fit_end_year"] = end / 12.0
    df["limit_stbd"] = round(d["q_lim"], 1) if np.isfinite(d["q_lim"]) else np.nan
    for key, name in (("hyperbolic", "lab_hyp"), ("exponential", "lab_exp"), ("harmonic", "lab_har")):
        df[name] = _lab(d["fits"][key])
    h = d["fits"]["hyperbolic"]
    df["qi"], df["di_pct"], df["b"], df["r2"] = round(h["qi"], 1), round(100 * h["di"], 2), round(h["b"], 3), round(h["r2"], 4)
    df["note"] = d["note"]
    return df


def cash_frame(econ: dict, rate: int) -> pd.DataFrame:
    sim, cf = model.run(econ, rate)
    n = sim["months"]
    net = cf["cf"] / 1e6
    return pd.DataFrame({
        "year": np.arange(n + 1) / 12.0,
        "net_musd": np.concatenate([[np.nan], net[1:]]).round(4),
        "capex_musd": np.concatenate([[net[0]], np.full(n, np.nan)]).round(3),
        "cum_musd": (cf["cum"] / 1e6).round(3),
        "cum_disc_musd": (cf["cum_disc"] / 1e6).round(3),
    })


def kpi_frame(econ: dict, rate: int) -> pd.DataFrame:
    best = model.best_rate(econ)
    sel = model.summary(econ, rate)
    top = model.summary(econ, model.GRID[-1])
    d = model.dca(econ, rate)
    row = {
        "discount": econ["discount"], "rate": rate, "ooip_mmstb": model.FIELD["ooip"] / 1e6,
        "best_rate": best["rate"], "best_npv": best["npv_musd"], "best_irr": best["irr_pct"],
        "best_payback": best["payback_years"], "best_capex": best["capex_musd"],
        "max_rate": top["rate"], "npv_at_max": top["npv_musd"], "gap_to_max": best["npv_musd"] - top["npv_musd"],
        "eur_mmstb": sel["eur_mmstb"], "rf_pct": sel["rf_pct"], "plateau_years": sel["plateau_years"],
        "life_years": sel["life_years"], "npv_sel": sel["npv_musd"], "irr_sel": sel["irr_pct"],
        "eur_dca": d["fits"]["hyperbolic"]["eur_mmstb"], "q_limit": min(d["q_lim"], 99999.0),
        "bad_economics": 1 if not np.isfinite(d["q_lim"]) else 0,
    }
    return pd.DataFrame([row]).round(4)


# ------------------------------------------------------------------------------------ entry points --
def _timed(event: dict, work):
    t0 = time.perf_counter()
    try:
        out = work()
    except Exception as exc:  # noqa: BLE001 - a tile must get an answer, not a stack trace
        print(json.dumps({"tile": _tile_id(event), "error": type(exc).__name__, "detail": str(exc)[:300]}))
        return _fail(event, "Reservoir Lab could not answer that.")
    print(json.dumps({"run_id": event.get("run_id"), "tile": _tile_id(event), "ms": round(1000 * (time.perf_counter() - t0), 1)}))
    return out


def scenarios_handler(event, context=None):
    econ, rate = parse(_inputs(event))
    tid = _tile_id(event)
    work = {"rate_profiles": profiles_frame, "npv_curve": curve_frame, "scenario_table": table_frame}.get(tid)
    if work is None:
        return _fail(event, f"Unknown tile {tid[:40]}.")
    return _timed(event, lambda: _frame(event, work(econ, rate)))


def selected_handler(event, context=None):
    econ, rate = parse(_inputs(event))
    tid = _tile_id(event)
    work = {"dca_fit": dca_frame, "cashflow": cash_frame}.get(tid)
    if work is None:
        return _fail(event, f"Unknown tile {tid[:40]}.")
    return _timed(event, lambda: _frame(event, work(econ, rate)))


def kpis_handler(event, context=None):
    econ, rate = parse(_inputs(event))
    return _timed(event, lambda: _frame(event, kpi_frame(econ, rate)))
