"""Engine Health: three Lambda functions over one deterministic life model (model.py). All data is synthetic.

  state     lambda_index 0   the app operation `engine_state` (per-component state for the 3D colours),
                             the `fleet_table` tile and the `parts_table` tile
  analysis  lambda_index 1   the `trend` tile: a sensor history, a fitted projection and its 95% band
  kpis      lambda_index 2   the `kpis` tile: one row of headline numbers for the three cards

Each follows the StrataBI tile Lambda contract: write the result to status_context.result_s3_key, report
through the status writer when the run is asynchronous, and return {"status", "message"}. Page inputs
arrive nested under inputs.inputs. App operations arrive as event["app"] = {"op", "args"}.
"""
from __future__ import annotations

import io
import json
import os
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


def _text(p: dict, key: str) -> str:
    v = p.get(key)
    if isinstance(v, dict):
        v = v.get("value")
    if isinstance(v, list):
        v = v[0] if v else ""
    return "" if v is None else str(v).strip()[:64]


def _engine(p: dict) -> str:
    e = _text(p, "engine")
    return e if e in model.FLEET else model.DEFAULT_ENGINE


def _component(p: dict) -> str:
    c = _text(p, "component")
    return c if c in model.COMPONENTS else ""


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


def _json(event: dict, value: object) -> dict:
    return _write(event, json.dumps(value, allow_nan=False).encode(), "application/json; charset=utf-8", "Done.")


def _fail(event: dict, message: str) -> dict:
    status = {**(event.get("status_context") or {}), "status": "FAILED", "message": message[:900]}
    _report(event, status)
    return {"status": "FAILED", "message": message[:900]}


def _tile_id(event: dict) -> str:
    return str((event.get("tile") or {}).get("id") or event.get("tile_id") or "")


def _app(event: dict):
    block = event.get("app")
    if isinstance(block, dict) and isinstance(block.get("op"), str):
        return block["op"], block.get("args") if isinstance(block.get("args"), dict) else {}
    return None


# ------------------------------------------------------------------------------------------ tables --
PART_COLS = ["part", "temp_c", "temp_margin_c", "life_used_pct", "creep_pct", "thermal_pct", "lcf_pct",
             "dominant", "rul_flights", "status"]
FLEET_COLS = ["engine", "flights", "life_used_pct", "health_pct", "rul_flights", "rul_p10", "rul_p90",
              "temp_margin_c", "dominant", "status", "selected"]


def parts_frame(eid: str, cid: str) -> pd.DataFrame:
    if cid:
        rows = model.subparts(eid, cid)
    else:
        rows = [{**r, "part": r["name"]} for r in model.engine_state(eid)["components"].values()]
    return pd.DataFrame(rows)[PART_COLS].sort_values("life_used_pct", ascending=False, ignore_index=True)


def fleet_frame(eid: str, cid: str) -> pd.DataFrame:
    rows = []
    for e in model.FLEET:
        comps = model.engine_state(e)["components"]
        r = comps[cid] if cid else max(comps.values(), key=lambda c: c["life_used_pct"])
        rows.append({"engine": e, "flights": model.FLEET[e]["csn"], **{k: r[k] for k in FLEET_COLS[2:-1]},
                     "selected": "selected" if e == eid else ""})
    return pd.DataFrame(rows)[FLEET_COLS].sort_values("rul_flights", ignore_index=True)


# ------------------------------------------------------------------------------------------ trend --
def trend_frame(eid: str, cid: str) -> pd.DataFrame:
    sensor = model.COMPONENTS[cid]["sensor"] if cid else "egt"
    f, v = model.history(eid, sensor)
    p = model.fit_projection(f, v, sensor)
    n = p["n_hist"]
    nan = np.full(len(p["xs"]) - n, np.nan)
    return pd.DataFrame({
        "flight": p["xs"].astype(int),
        "value": np.concatenate([v.round(2), nan]),
        "fit": p["fit"].round(2), "lo": p["lo"].round(2), "hi": p["hi"].round(2),
        "threshold": float(p["threshold"]),
        "sensor": p["title"], "unit": p["unit"], "threshold_name": p["threshold_name"],
        "to_threshold_p50": -1 if p["p50"] is None else p["p50"],
        "to_threshold_early": -1 if p["early"] is None else p["early"],
        "to_threshold_late": -1 if p["late"] is None else p["late"],
    })


# ------------------------------------------------------------------------------------------- kpis --
def kpi_frame(eid: str, cid: str) -> pd.DataFrame:
    state = model.engine_state(eid)
    comps = state["components"]
    c = comps[cid] if cid else max(comps.values(), key=lambda r: r["life_used_pct"])
    sensor = c["sensor"]
    f, v = model.history(eid, sensor)
    p = model.fit_projection(f, v, sensor)
    title, unit = p["title"], p["unit"]
    last = float(v[-12:].mean())
    to_thr = "beyond the 320-flight projection" if p["p50"] is None else f"about {p['p50']} flight{'' if p['p50'] == 1 else 's'} to the threshold"
    row = {
        "engine": eid, "flights": state["flights"], "hours": state["hours"],
        "scope": "Whole engine, most worn component" if not cid else "Selected component",
        "name": c["name"], "life_used_pct": c["life_used_pct"], "health_pct": c["health_pct"],
        "rul_flights": c["rul_flights"], "rul_p10": c["rul_p10"], "rul_p90": c["rul_p90"],
        "temp_c": c["temp_c"], "temp_limit_c": c["temp_limit_c"], "temp_margin_c": c["temp_margin_c"],
        "dominant": c["dominant"], "creep_pct": c["creep_pct"], "thermal_pct": c["thermal_pct"],
        "lcf_pct": c["lcf_pct"], "status": c["status"],
        "sensor": title, "sensor_unit": unit, "sensor_now": round(last, 1), "sensor_to_threshold": to_thr,
        "egt_margin_c": round(float(model.history(eid, "egt")[1][-12:].mean()), 1),
    }
    return pd.DataFrame([row])


# --------------------------------------------------------------------------------------- app ops --
def app_state(args: dict) -> dict:
    eid = args.get("engine") if args.get("engine") in model.FLEET else model.DEFAULT_ENGINE
    st = model.engine_state(eid)
    return {**st, "engines": [{"id": e, "flights": model.FLEET[e]["csn"]} for e in model.FLEET],
            "colour_by": ["temperature", "life", "health"]}


# ------------------------------------------------------------------------------------ entry points --
def _timed(event: dict, work):
    t0 = time.perf_counter()
    try:
        out = work()
    except Exception as exc:  # noqa: BLE001 - a tile must get an answer, not a stack trace
        print(json.dumps({"tile": _tile_id(event), "error": type(exc).__name__, "detail": str(exc)[:300]}))
        return _fail(event, "Engine Health could not answer that.")
    print(json.dumps({"run_id": event.get("run_id"), "tile": _tile_id(event), "ms": round(1000 * (time.perf_counter() - t0), 1)}))
    return out


def state_handler(event, context=None):
    app = _app(event)
    p = _inputs(event)
    tid = _tile_id(event)
    if app:
        op, args = app
        if op == "engine_state":
            return _timed(event, lambda: _json(event, app_state(args)))
        return _fail(event, f"No app operation {op[:40]}.")
    if tid == "fleet_table":
        return _timed(event, lambda: _frame(event, fleet_frame(_engine(p), _component(p))))
    if tid == "parts_table":
        return _timed(event, lambda: _frame(event, parts_frame(_engine(p), _component(p))))
    return _fail(event, f"Unknown tile {tid[:40]}.")


def analysis_handler(event, context=None):
    p = _inputs(event)
    return _timed(event, lambda: _frame(event, trend_frame(_engine(p), _component(p))))


def kpis_handler(event, context=None):
    p = _inputs(event)
    return _timed(event, lambda: _frame(event, kpi_frame(_engine(p), _component(p))))
