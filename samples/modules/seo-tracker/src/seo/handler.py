"""SEO Tracker: two Lambda entry points over one deterministic synthetic data set (model.py, tiles.py).

  overview  lambda_index 0   the six KPI cards, the daily trend and the weekly clicks by page group
  detail    lambda_index 1   keywords, landing pages, content decay, audience split, Core Web Vitals, backlinks

Each follows the StrataBI tile Lambda contract: write the result to status_context.result_s3_key, report
through the status writer when the run is asynchronous, and return {"status", "message"}. Page inputs
arrive nested under inputs.inputs. The functions read no data store and make no network call.
"""
from __future__ import annotations

import io
import json
import time

import pandas as pd

import tiles

OVERVIEW = {"kpi_sessions", "kpi_clicks", "kpi_impressions", "kpi_ctr", "kpi_position", "kpi_conversions", "trend", "groups"}
DETAIL = {"keywords", "pages", "decay", "audience", "cwv_now", "cwv_rank", "backlinks"}

_s3 = None


def _client(name="s3"):
    import boto3
    global _s3
    if name == "s3":
        if _s3 is None:
            _s3 = boto3.client("s3")
        return _s3
    return boto3.client(name)


def _inputs(event: dict) -> dict:
    raw = event.get("inputs") or {}
    if isinstance(raw, dict) and isinstance(raw.get("inputs"), dict):
        raw = raw["inputs"]
    out = {}
    for k, v in (raw if isinstance(raw, dict) else {}).items():
        if isinstance(v, dict):
            v = v.get("value")
        if isinstance(v, list):
            v = v[0] if v else ""
        out[str(k)] = "" if v is None else str(v).strip()[:32]
    return out


def _tile_id(event: dict) -> str:
    return str((event.get("tile") or {}).get("id") or event.get("tile_id") or "")


def _report(event: dict, status: dict) -> None:
    arn = event.get("status_writer_lambda_arn")
    if event.get("invocation") != "sync" and arn:
        _client("lambda").invoke(FunctionName=arn, InvocationType="Event", Payload=json.dumps(status).encode())


def _frame(event: dict, df: pd.DataFrame) -> dict:
    ctx = event.get("status_context") or {}
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    _client().put_object(Bucket=ctx["system_bucket"], Key=ctx["result_s3_key"], Body=buf.getvalue(),
                         ContentType="application/vnd.apache.parquet", CacheControl="no-store")
    message = f"{len(df)} row(s)"
    _report(event, {**ctx, "status": "SUCCEEDED", "message": message})
    return {"status": "SUCCEEDED", "message": message}


def _fail(event: dict, message: str) -> dict:
    _report(event, {**(event.get("status_context") or {}), "status": "FAILED", "message": message[:900]})
    return {"status": "FAILED", "message": message[:900]}


def _run(event: dict, allowed: set) -> dict:
    tid = _tile_id(event)
    if tid not in allowed:
        return _fail(event, f"Unknown tile {tid[:40]}.")
    t0 = time.perf_counter()
    try:
        out = _frame(event, tiles.BUILDERS[tid](tiles.parse_inputs(_inputs(event))))
    except Exception as exc:  # noqa: BLE001 - a tile must get an answer, not a stack trace
        print(json.dumps({"tile": tid, "error": type(exc).__name__, "detail": str(exc)[:300]}))
        return _fail(event, "SEO Tracker could not answer that.")
    print(json.dumps({"run_id": event.get("run_id"), "tile": tid, "ms": round(1000 * (time.perf_counter() - t0), 1)}))
    return out


def overview_handler(event, context=None):
    return _run(event, OVERVIEW)


def detail_handler(event, context=None):
    return _run(event, DETAIL)
