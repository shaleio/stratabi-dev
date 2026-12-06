"""County Map: one Lambda over the synthetic county model (model.py). All data is synthetic.

  data   lambda_index 0   the app operation `county_map` (what the map paints) and the four tiles that
                          follow the clicked county: county_card, county_trend, county_bands, county_rank

Small-count suppression happens here, in model.publishable(): a number whose count is from 1 to 10 is never
written. No result carries a numerator or a denominator. `patients` appears only for a published cell,
so it is 11 or more.

The tile contract: write the result to status_context.result_s3_key and return {"status", "message"}.
Page inputs arrive nested under inputs.inputs. App operations arrive as event["app"] = {"op", "args"}.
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


def _text(p: dict, key: str) -> str:
    v = p.get(key)
    if isinstance(v, dict):
        v = v.get("value")
    if isinstance(v, list):
        v = v[0] if v else ""
    return "" if v is None else str(v).strip()[:64]


def _county(p: dict) -> str:
    c = _text(p, "county")
    return c if len(c) == 5 and c.isdigit() and model.known(c) else model.DEFAULT_COUNTY


def _metric(p: dict) -> str:
    m = _text(p, "metric")
    return m if m in model.METRICS else model.DEFAULT_METRIC


def _year(p: dict) -> int:
    y = _text(p, "year")
    try:
        return int(float(y)) if int(float(y)) in model.YEARS else model.DEFAULT_YEAR
    except ValueError:
        return model.DEFAULT_YEAR


# ---------------------------------------------------------------------------------------- results --
def _report(event: dict, status: dict) -> None:
    arn = event.get("status_writer_lambda_arn")
    if event.get("invocation") != "sync" and arn:
        _client("lambda").invoke(FunctionName=arn, InvocationType="Event", Payload=json.dumps(status).encode())


def _write(event: dict, body: bytes, content_type: str, message: str) -> dict:
    ctx = event.get("status_context") or {}
    _client().put_object(Bucket=ctx["system_bucket"], Key=ctx["result_s3_key"], Body=body,
                         ContentType=content_type, CacheControl="no-store")
    _report(event, {**ctx, "status": "SUCCEEDED", "message": message})
    return {"status": "SUCCEEDED", "message": message}


def _frame(event: dict, df: pd.DataFrame) -> dict:
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    return _write(event, buf.getvalue(), "application/vnd.apache.parquet", f"{len(df)} row(s)")


def _json(event: dict, value: object) -> dict:
    return _write(event, json.dumps(value, allow_nan=False, separators=(",", ":")).encode(),
                  "application/json; charset=utf-8", "Done.")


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


# ------------------------------------------------------------------------------------------ frames --
def card_frame(fips: str, metric: str, year: int) -> pd.DataFrame:
    r = model.profile(fips, metric, year)
    if r["status"] == "ok":
        rank_text = f"Ranked {r['rank']} of {r['of']} reporting counties in {r['state']} (1 is highest)."
        patients = f"Based on {r['patients']:,} patients."
        vs = f"{r['vs_state']:+.1f} vs the state." if r["unit"] == "%" else f"{r['vs_state']:+,.0f} vs the state."
    else:
        rank_text = f"Not ranked: {'suppressed' if r['status'] == 'suppressed' else 'no data'}."
        patients = ("Fewer patients than the cell-size rule allows, so no number is shown." if r["status"] == "suppressed"
                    else "No eligible patients.")
        vs = ""
    return pd.DataFrame([{
        "title": f"{r['name']}, {r['state']}", "fips": r["fips"], "metric": r["label"], "year": r["year"],
        "value_text": r["value_text"], "state_text": r["state_text"], "nation_text": r["nation_text"],
        "rank_text": rank_text, "patients_text": patients, "vs_text": vs,
        "suppressed_in_state": r["suppressed_in_state"], "counties_in_state": r["counties_in_state"],
        "status": r["status"],
    }])


def trend_frame(fips: str, metric: str) -> pd.DataFrame:
    df = pd.DataFrame(model.trend(fips, metric)).drop(columns=["county_status"])
    return df.astype({"county": "float64", "state": "float64", "nation": "float64"})


def bands_frame(fips: str, metric: str, year: int) -> pd.DataFrame:
    df = pd.DataFrame(model.bands(fips, metric, year))[["label", "county", "state"]]
    return df.astype({"county": "float64", "state": "float64"})


def rank_frame(fips: str, metric: str, year: int) -> pd.DataFrame:
    rows = model.ranking(fips, metric, year)
    df = pd.DataFrame(rows)
    df["value_text"] = [("suppressed" if r["status"] == "suppressed" else "no data") if r["value"] is None
                        else model.fmt(metric, r["value"]) for r in rows]
    df["rank_text"] = ["-" if r["rank"] is None else str(r["rank"]) for r in rows]
    df["here"] = ["selected" if r["fips"] == fips else "" for r in rows]
    df["vs_state"] = df["vs_state"].astype("float64")
    return df[["rank_text", "county", "value_text", "vs_state", "here"]]


# ------------------------------------------------------------------------------------ entry point --
def _timed(event: dict, work):
    t0 = time.perf_counter()
    try:
        out = work()
    except Exception as exc:  # noqa: BLE001 - a tile must get an answer, not a stack trace
        print(json.dumps({"tile": _tile_id(event), "error": type(exc).__name__, "detail": str(exc)[:300]}))
        return _fail(event, "County Map could not answer that.")
    print(json.dumps({"run_id": event.get("run_id"), "tile": _tile_id(event), "ms": round(1000 * (time.perf_counter() - t0), 1)}))
    return out


def data_handler(event, context=None):
    app = _app(event)
    if app:
        op, args = app
        if op == "county_map":
            return _timed(event, lambda: _json(event, model.map_payload(
                _metric({"metric": args.get("metric")}), _year({"year": args.get("year")}))))
        return _fail(event, f"No app operation {op[:40]}.")
    p = _inputs(event)
    fips, metric, year = _county(p), _metric(p), _year(p)
    tid = _tile_id(event)
    if tid == "county_card":
        return _timed(event, lambda: _frame(event, card_frame(fips, metric, year)))
    if tid == "county_trend":
        return _timed(event, lambda: _frame(event, trend_frame(fips, metric)))
    if tid == "county_bands":
        return _timed(event, lambda: _frame(event, bands_frame(fips, metric, year)))
    if tid == "county_rank":
        return _timed(event, lambda: _frame(event, rank_frame(fips, metric, year)))
    return _fail(event, f"Unknown tile {tid[:40]}.")
