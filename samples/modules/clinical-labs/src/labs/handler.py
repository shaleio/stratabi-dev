"""Clinical Labs: three Lambda functions over one synthetic lab feed. ALL DATA IS SYNTHETIC.

  trend    lambda_index 0   tiles trend_kpi, trend_chart, trend_table      (one patient, one test)
  quality  lambda_index 1   tiles dq_kpi, dq_reasons, dq_time, dq_samples  (the whole feed)
  cohort   lambda_index 2   tiles coh_kpi, coh_heat, coh_table             (patients, suppressed)

Each follows the StrataBI tile Lambda contract: write the result to status_context.result_s3_key and return
{"status", "message"}; page inputs arrive nested under inputs.inputs. Patient ids are inputs, never
logged and never put in an error message. Counts of 1 to 10 are suppressed in cohort.py before a frame is built.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import re
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

import cohort
import harmonise
import labdefs as L
import synth

HERE = Path(__file__).resolve().parent
FEED = HERE / "feed.csv.gz"
DEFAULT_PATIENT = "P000306"
_s3 = None
_CACHE: dict = {}


def _client():
    import boto3
    global _s3
    if _s3 is None:
        _s3 = boto3.client("s3")
    return _s3


# ------------------------------------------------------------------------------------------ inputs --
def _inputs(event: dict) -> dict:
    raw = event.get("inputs") or {}
    if isinstance(raw, dict) and isinstance(raw.get("inputs"), dict):
        raw = raw["inputs"]
    return raw if isinstance(raw, dict) else {}


def _text(p: dict, key: str, default: str = "") -> str:
    v = p.get(key)
    if isinstance(v, dict):
        v = v.get("value")
    if isinstance(v, list):
        v = v[0] if v else None
    return default if v is None else str(v).strip()


def _choice(p: dict, key: str, allowed, default: str) -> str:
    v = _text(p, key, default)
    return v if v in allowed else default


def _day(p: dict, key: str, default: datetime) -> datetime:
    v = _text(p, key)
    try:
        return datetime.strptime(v[:10], "%Y-%m-%d")
    except ValueError:
        return default


def parse(p: dict) -> dict:
    pid = _text(p, "patient", DEFAULT_PATIENT)
    d_from, d_to = _day(p, "date_from", synth.START), _day(p, "date_to", synth.END)
    if d_from > d_to:
        d_from, d_to = d_to, d_from
    return {
        "patient": pid if re.fullmatch(r"P\d{6}", pid) else DEFAULT_PATIENT,
        "test": _choice(p, "test", L.TESTS, "glucose"), "units": _choice(p, "units", ("us", "si"), "us"),
        "flagged": _choice(p, "flagged", ("include", "hide", "only"), "include"),
        "date_from": d_from, "date_to": d_to,
        "q_test": _choice(p, "q_test", ["ALL", *L.TESTS], "ALL"),
        "q_reason": _choice(p, "q_reason", ["ALL", *L.FLAGS], "ALL"),
        "c_test": _choice(p, "c_test", L.TESTS, "glucose"),
    }


# ----------------------------------------------------------------------------------------- dataset --
def raw_feed() -> list[dict]:
    """Every raw row of the feed: the packaged feed.csv.gz when it is there, else generated (same bytes)."""
    if "raw" not in _CACHE:
        if FEED.exists():
            with gzip.open(FEED, "rt", encoding="utf-8", newline="") as f:
                _CACHE["raw"] = list(csv.DictReader(f))
        else:
            _CACHE["raw"] = synth.gen_all()[0]
    return _CACHE["raw"]


def feed_us() -> list[dict]:
    if "us" not in _CACHE:
        raw = raw_feed()
        out = harmonise.harmonise(raw, "us")
        assert len(out) == len(raw), "a row was dropped"
        _CACHE["us"] = out
    return _CACHE["us"]


# ------------------------------------------------------------------------------------------ trend --
def _series(p: dict) -> tuple[list[dict], dict]:
    idx = synth.INDEX_OF.get(p["patient"])
    if idx is None:
        raise LookupError("unknown patient")
    rows, _truth = synth.gen_patient(idx)
    return harmonise.harmonise(rows, p["units"]), synth.patient_profile(idx)


def _fmt(v, dpl) -> str:
    return "" if v is None else f"{v:,.{dpl}f}"


def _keep(r: dict, mode: str) -> bool:
    return mode == "include" or (mode == "only") == bool(r["flagged"])


def trend_frames(p: dict) -> dict[str, pd.DataFrame]:
    out, prof = _series(p)
    test, system = p["test"], p["units"]
    t = L.TESTS[test]
    dpl = L.dp(test, system)
    unit = L.unit_label(test, system)
    lo, hi = L.ref_range(test, system)
    end = p["date_to"].replace(hour=23, minute=59, second=59)
    mine = [r for r in out if r["test"] == test]
    in_window = [r for r in mine if r["collected_utc"] is None or p["date_from"] <= r["collected_utc"] <= end]
    shown = [r for r in in_window if _keep(r, p["flagged"])]
    plot = [r for r in shown if r["is_current"] and r["value"] is not None and r["collected_utc"] is not None]
    plot.sort(key=lambda r: r["collected_utc"])
    axis = f"{t['name']} ({unit})"
    if plot:
        chart = pd.DataFrame({
            "collected": [r["collected_utc"] for r in plot], "value": [r["value"] for r in plot],
            # the connecting line skips a censored result: a limit (>600) is not a measurement
            "measured": [None if r["censor_op"] else r["value"] for r in plot],
            "kind": [r["kind"] for r in plot], "ref_lo": lo, "ref_hi": hi,
            "what": [(("limit " + r["censor_op"] + _fmt(r["value"], dpl) if r["censor_op"] else "") or r["flag_text"] or "no flags") for r in plot],
            "raw": [(r["value_raw"] + " " + r["unit_raw"]).strip() for r in plot], "axis": axis})
    else:
        chart = pd.DataFrame({"collected": [pd.NaT], "value": [None], "measured": [None], "kind": ["none"], "ref_lo": [lo], "ref_hi": [hi],
                              "what": ["No plottable results for this selection"], "raw": [""], "axis": [axis]})
    table_rows = sorted(shown, key=lambda r: (r["collected_utc"] is None, r["collected_utc"] or datetime.min), reverse=True)[:400]
    table = pd.DataFrame({
        "collected_utc": [r["collected_utc"].strftime("%Y-%m-%d %H:%M") if r["collected_utc"] else "(no date)" for r in table_rows],
        "collected_raw": [r["collected_raw"] for r in table_rows], "status": [r["status"] for r in table_rows],
        "value_raw": [r["value_raw"] for r in table_rows], "unit_raw": [r["unit_raw"] for r in table_rows],
        "value": [r["value"] for r in table_rows], "unit": [r["unit"] for r in table_rows],
        "canonical": ["NULL" if r["value"] is None else f"{r['censor_op']}{_fmt(r['value'], dpl)} {r['unit']}" for r in table_rows],
        "flags": [r["flag_text"] for r in table_rows], "current": ["yes" if r["is_current"] else "no" for r in table_rows],
        "row_id": [r["row_id"] for r in table_rows]})
    if table.empty:
        table = pd.DataFrame({c: [] for c in ["collected_utc", "collected_raw", "status", "value_raw", "unit_raw",
                                              "value", "unit", "canonical", "flags", "current", "row_id"]})
    good = [r for r in in_window if r["is_current"] and r["value"] is not None and r["collected_utc"] is not None]
    good.sort(key=lambda r: r["collected_utc"])
    latest = good[-1] if good else None
    status = "no result in range"
    if latest:
        v = latest["value"]
        status = "below range" if v < lo else "above range" if v > hi else "within range"
    kpi = {
        "patient": p["patient"], "who": f"{prof['age_band']}, {prof['sex']}, {prof['department']}, {prof['clinic']}",
        "test": t["name"], "unit": unit, "ref": f"{_fmt(lo, dpl)} to {_fmt(hi, dpl)}",
        "latest": (f"{latest['censor_op']}{_fmt(latest['value'], dpl)}" if latest else "none"),
        "latest_date": latest["collected_utc"].strftime("%Y-%m-%d") if latest else "",
        "status": status, "n_results": len(in_window), "n_plotted": len(good),
        "n_flagged": sum(1 for r in in_window if r["flagged"]),
        "n_null": sum(1 for r in in_window if r["null_reason"]),
        "n_hidden": sum(1 for r in in_window if not r["is_current"]),
        "n_nodate": sum(1 for r in in_window if r["collected_utc"] is None),
        "trend": _trend_text(good, dpl, unit, lo, hi), "site": prof["site"],
    }
    return {"trend_chart": chart, "trend_table": table, "trend_kpi": pd.DataFrame([kpi])}


def _trend_text(good: list[dict], dpl: int, unit: str, lo: float, hi: float) -> str:
    """A least-squares slope over the measured points, in words. Needs 4 points and a year of span.

    A censored result (<0.5, >600) is a limit, not a measurement, so it is left out of the slope and the text says so.
    """
    left_out = sum(1 for r in good if r["censor_op"])
    note = f" ({left_out} censored result{'s' if left_out != 1 else ''} left out)" if left_out else ""
    good = [r for r in good if not r["censor_op"]]
    if len(good) < 4:
        return "too few results for a trend" + note
    t0 = good[0]["collected_utc"]
    xs = [(r["collected_utc"] - t0).total_seconds() / (365.25 * 86400) for r in good]
    ys = [r["value"] for r in good]
    if xs[-1] < 1.0:
        return "less than a year of results" + note
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return "no trend" + note
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    step = 10 ** -dpl
    if abs(slope) < 2 * step:
        return "flat" + note
    return f"{'rising' if slope > 0 else 'falling'} about {abs(slope):,.{max(dpl, 1)}f} {unit} a year" + note


# --------------------------------------------------------------------------------------- quality --
def quality_frames(p: dict) -> dict[str, pd.DataFrame]:
    raw = raw_feed()
    q = cohort.quality(len(raw), feed_us(), p["q_test"], p["q_reason"])
    k = q["kpi"]
    reasons = pd.DataFrame(q["reasons"])
    reasons = reasons[reasons["count"].notna()] if not reasons.empty else pd.DataFrame(
        {"reason_label": ["none"], "site": ["NORTH"], "count": [0], "count_label": ["0"], "class": ["housekeeping"], "meaning": [""]})
    time_df = pd.DataFrame(q["time"])
    time_df["month"] = pd.to_datetime(time_df["month"])
    sample = pd.DataFrame(q["sample"]) if q["sample"] else pd.DataFrame(
        {c: [] for c in ["row_id", "patient_id", "site", "test", "value_raw", "unit_raw", "canonical", "unit",
                         "collected_raw", "collected_utc", "flags", "current"]})
    k = {**k, "matched": f"{q['matched']:,}"}
    return {"dq_kpi": pd.DataFrame([k]), "dq_reasons": reasons, "dq_time": time_df, "dq_samples": sample}


# ---------------------------------------------------------------------------------------- cohort --
def cohort_frames(p: dict) -> dict[str, pd.DataFrame]:
    c = cohort.cohort(feed_us(), p["c_test"], p["date_from"], p["date_to"])
    t = L.TESTS[p["c_test"]]
    lo, hi = t["ref_us"]
    o = c["overall"]
    visible = [m for m in c["margins"] if m["dimension"] == "Department" and m["share_pct"] is not None]
    top = max(visible, key=lambda m: m["share_pct"]) if visible else None
    kpi = {"test": t["name"], "unit": t["us"], "ref": f"{lo:g} to {hi:g}", "patients": o["patients"],
           "out_of_range": o["out_of_range"], "share": o["share_text"],
           "top_dept": top["name"] if top else "none shown", "top_share": top["share_text"] if top else "",
           "date_from": p["date_from"].strftime("%Y-%m-%d"), "date_to": p["date_to"].strftime("%Y-%m-%d")}
    heat = pd.DataFrame(c["cells"])
    # 0 drawn with its share, 1 suppressed (<11), 2 no patients in the cell (nothing to suppress or show)
    heat["suppressed"] = [0 if pd.notna(sh) else 2 if pt == "0" else 1 for sh, pt in zip(heat["share_pct"], heat["patients"])]
    table = pd.DataFrame(c["margins"])
    return {"coh_kpi": pd.DataFrame([kpi]), "coh_heat": heat, "coh_table": table}


# --------------------------------------------------------------------------------------- results --
def _write(event: dict, df: pd.DataFrame) -> dict:
    ctx = event.get("status_context") or {}
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    _client().put_object(Bucket=ctx["system_bucket"], Key=ctx["result_s3_key"], Body=buf.getvalue(),
                         ContentType="application/vnd.apache.parquet", CacheControl="no-store")
    return {"status": "SUCCEEDED", "message": f"{len(df)} row(s)"}


def _report(event: dict, status: dict) -> None:
    arn = event.get("status_writer_lambda_arn")
    if event.get("invocation") != "sync" and arn:
        import boto3
        boto3.client("lambda").invoke(FunctionName=arn, InvocationType="Event", Payload=json.dumps(status).encode())


def _fail(event: dict, message: str) -> dict:
    status = {**(event.get("status_context") or {}), "status": "FAILED", "message": message[:300]}
    _report(event, status)
    return {"status": "FAILED", "message": message[:300]}


def _tile_id(event: dict) -> str:
    return str((event.get("tile") or {}).get("id") or event.get("tile_id") or "")


def _answer(event: dict, frames_for) -> dict:
    """Build the frames, write the one this tile asked for. Logs the tile and the time, nothing a person typed;
    errors name their type and never repeat an input."""
    t0 = time.perf_counter()
    tid = _tile_id(event)
    try:
        frames = frames_for(parse(_inputs(event)))
        if tid not in frames:
            return _fail(event, "Unknown tile.")
        out = _write(event, frames[tid])
        _report(event, {**(event.get("status_context") or {}), **out})
    except LookupError:
        return _fail(event, "That patient is not in this data set.")
    except Exception as exc:  # noqa: BLE001 - a tile must get an answer, not a stack trace
        print(json.dumps({"tile": tid, "error": type(exc).__name__}))
        return _fail(event, "Clinical Labs could not answer that.")
    print(json.dumps({"run_id": event.get("run_id"), "tile": tid, "ms": round(1000 * (time.perf_counter() - t0), 1)}))
    return out


def trend_handler(event, context=None):
    return _answer(event, trend_frames)


def quality_handler(event, context=None):
    return _answer(event, quality_frames)


def cohort_handler(event, context=None):
    return _answer(event, cohort_frames)
