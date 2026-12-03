"""Vibration Lab: one Lambda function, one tile per call. All data is synthetic.

The 51.2 M-sample waveform is generated once per (condition, shaft speed) in a single pass that also
computes everything the other tiles show (Welch spectrum, envelope spectrum, spectrogram, KPI moments), and
cached in the system bucket under analyst/modules/vibration_lab/cache/<model>/<condition>_<rpm>/:

    parts/part-0000N.parquet   the waveform (t float64 epoch seconds, a float32 g), three parts
    slice.parquet              80 s of it (4.1 M samples), for the native resampler tile
    analysis.npz               the small arrays
    meta.json                  written last: the done marker, the KPI numbers, the parts and their sizes
    lock.json                  who is generating (conditional put; a stale or failed lock is taken over)

Every tile calls ensure() first. The first caller generates; the others wait for meta.json, so a page load
runs one 50 M-sample job, not eight. A tile's own result is then a server-side copy of the cached parts into
its execution folder (the prefix layout, manifest last) or a small frame built from analysis.npz.

Tiles follow the StrataBI tile Lambda contract (inputs nested under inputs.inputs, result to
status_context.result_s3_key, status through the status writer when async).
"""
from __future__ import annotations

import io
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

import model

_s3 = None
_cache: dict = {}
CACHE_ROOT = "analyst/modules/vibration_lab/cache"


def _client(name="s3"):
    import boto3
    global _s3
    if name == "s3":
        if _s3 is None:
            _s3 = boto3.client("s3")
        return _s3
    return boto3.client(name)


def _bucket(event=None) -> str:
    if event:
        b = (event.get("status_context") or {}).get("system_bucket")
        if b:
            return b
    return os.environ["STRATABI_SYSTEM_BUCKET"]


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
    return "" if v is None else str(v).strip()[:32]


def _choice(p: dict) -> tuple[str, int]:
    c = _text(p, "condition")
    try:
        r = int(float(_text(p, "speed")))
    except ValueError:
        r = model.DEFAULT_RPM
    return (c if c in model.CONDITIONS else model.DEFAULT_CONDITION), (r if r in model.SPEEDS else model.DEFAULT_RPM)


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


def _fail(event: dict, message: str) -> dict:
    status = {**(event.get("status_context") or {}), "status": "FAILED", "message": message[:900]}
    try:
        _report(event, status)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"report_error": type(exc).__name__}))
    return {"status": "FAILED", "message": message[:900]}


def _tile_id(event: dict) -> str:
    return str((event.get("tile") or {}).get("id") or event.get("tile_id") or "")


# ---------------------------------------------------------------------------------------- the cache --
def _root(cond: str, rpm: int) -> str:
    return f"{CACHE_ROOT}/{model.MODEL_VERSION}/{cond}_{rpm}"


def _head(bucket: str, key: str):
    from botocore.exceptions import ClientError
    try:
        return _client().head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return None
        raise


def _get_json(bucket: str, key: str):
    from botocore.exceptions import ClientError
    try:
        return json.loads(_client().get_object(Bucket=bucket, Key=key)["Body"].read())
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return None
        raise


def _try_lock(bucket: str, key: str) -> bool:
    from botocore.exceptions import ClientError
    body = json.dumps({"ts": time.time()}).encode()
    try:
        _client().put_object(Bucket=bucket, Key=key, Body=body, IfNoneMatch="*")
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("PreconditionFailed", "ConditionalRequestConflict", "412"):
            return False
        raise


def _upload(bucket: str, key: str, buf) -> None:
    from boto3.s3.transfer import TransferConfig
    _client().upload_fileobj(pa.BufferReader(buf), bucket, key,
                             Config=TransferConfig(multipart_threshold=64 << 20, multipart_chunksize=32 << 20, max_concurrency=8))


def generate(bucket: str, cond: str, rpm: int) -> dict:
    t0 = time.perf_counter()
    root = _root(cond, rpm)
    run = model.Run(cond, rpm)
    schema = pa.schema([("t", pa.float64()), ("a", pa.float32())])
    nparts = min(3, model.NCHUNK)
    per = math.ceil(model.NCHUNK / nparts)
    parts = []
    for pi in range(nparts):
        c0, c1 = pi * per, min(model.NCHUNK, (pi + 1) * per)
        if c0 >= c1:
            break
        sink = pa.BufferOutputStream()
        writer = pq.ParquetWriter(sink, schema, compression="snappy", use_dictionary=False)
        rows = 0
        for ci in range(c0, c1):
            y = run.next_chunk()
            writer.write_table(pa.table({"t": run.time_axis(ci), "a": y}, schema=schema))
            rows += len(y)
        writer.close()
        buf = sink.getvalue()
        key = f"{root}/parts/part-{pi:05d}.parquet"
        _upload(bucket, key, buf)
        parts.append({"key": key, "rows": rows, "bytes": buf.size})
        del sink, buf
    out = run.finish()
    if run.slice:
        ys = np.concatenate(run.slice)
        ts = (model.SLICE[0] * model.CHUNK + np.arange(len(ys))) / model.FS
        b = io.BytesIO()
        pq.write_table(pa.table({"t": ts, "a": ys}, schema=schema), b, compression="snappy", use_dictionary=False)
        _client().put_object(Bucket=bucket, Key=f"{root}/slice.parquet", Body=b.getvalue())
        slice_rows = len(ys)
    else:
        slice_rows = 0
    z = io.BytesIO()
    np.savez_compressed(z, psd_f=out["psd_f"].astype(np.float32), psd=out["psd"].astype(np.float32),
                        env_f=out["env_f"].astype(np.float32), env=out["env"].astype(np.float32), wf=out["wf"])
    _client().put_object(Bucket=bucket, Key=f"{root}/analysis.npz", Body=z.getvalue())
    k = out["kpi"]
    k["faults"] = {n: [float(v[0]), float(v[1]), int(v[2]), int(v[3])] for n, v in k["faults"].items()}
    k = {a: (float(b) if isinstance(b, (np.floating, float)) else b) for a, b in k.items()}
    k["diagnosis"] = model.diagnosis(k)
    meta = {"model": model.MODEL_VERSION, "rows": sum(p["rows"] for p in parts), "bytes": sum(p["bytes"] for p in parts),
            "parts": parts, "slice_rows": slice_rows, "kpi": k, "seconds": round(time.perf_counter() - t0, 1),
            "created": time.time()}
    _client().put_object(Bucket=bucket, Key=f"{root}/meta.json", Body=json.dumps(meta).encode(),
                         ContentType="application/json")  # last: the done marker
    print(json.dumps({"generated": f"{cond}_{rpm}", "rows": meta["rows"], "bytes": meta["bytes"], "seconds": meta["seconds"]}))
    return meta


def ensure(bucket: str, cond: str, rpm: int, context=None) -> dict:
    """The meta of the cached run, generating it first if nobody has. One generator; the rest wait."""
    root = _root(cond, rpm)
    hit = _cache.get((bucket, cond, rpm))
    if hit:
        return hit
    meta = _get_json(bucket, f"{root}/meta.json")
    lock = f"{root}/lock.json"
    while meta is None:
        lk = _get_json(bucket, lock)
        mine = False
        if lk is None:
            mine = _try_lock(bucket, lock)
        elif lk.get("failed") or time.time() - float(lk.get("ts", 0)) > 600:
            _client().put_object(Bucket=bucket, Key=lock, Body=json.dumps({"ts": time.time()}).encode())
            mine = True
        if mine:
            try:
                meta = generate(bucket, cond, rpm)
            except Exception:
                _client().put_object(Bucket=bucket, Key=lock, Body=json.dumps({"ts": 0, "failed": True}).encode())
                raise
            break
        time.sleep(2)
        meta = _get_json(bucket, f"{root}/meta.json")
        if context is not None and context.get_remaining_time_in_millis() < 15000:
            raise TimeoutError("The waveform is still being generated.")
    _cache[(bucket, cond, rpm)] = meta
    return meta


def _analysis(bucket: str, cond: str, rpm: int):
    key = ("npz", bucket, cond, rpm)
    if key not in _cache:
        body = _client().get_object(Bucket=bucket, Key=f"{_root(cond, rpm)}/analysis.npz")["Body"].read()
        z = np.load(io.BytesIO(body))
        _cache[key] = {k: z[k] for k in z.files}
    return _cache[key]


# ------------------------------------------------------------------------------------------ tiles --
def _markers(f0: float, groups, x, y, fmax: float, fmin: float = 0.0, lift: float = 1.6):
    rows = []
    for label, freq, color in groups:
        if not fmin < freq < fmax:
            continue
        w = (x >= freq * 0.97) & (x <= freq * 1.03)
        rows.append((freq, float(y[w].max()) * lift if w.any() else float(y.max()), label, color))
    return rows


def _pad(rows, n):
    cols = {"mk_f": np.full(n, np.nan), "mk_y": np.full(n, np.nan), "mk_text": [""] * n, "mk_color": ["rgba(0,0,0,0)"] * n}
    for i, (fq, yy, tx, co) in enumerate(rows[:n]):
        cols["mk_f"][i], cols["mk_y"][i], cols["mk_text"][i], cols["mk_color"][i] = fq, yy, tx, co
    return cols


SHAFT_C, GEAR_C, OUTER_C, INNER_C, ROLL_C = "#4aa3ff", "#b48cf2", "#f5a524", "#e5534b", "#3fb950"


def spectrum_frame(a: dict, f0: float) -> pd.DataFrame:
    f, p = a["psd_f"][1:], a["psd"][1:]
    z = model.TEETH
    groups = [("1x", f0, SHAFT_C), ("2x", 2 * f0, SHAFT_C), ("gear mesh", z * f0, GEAR_C), ("2x mesh", 2 * z * f0, GEAR_C),
              ("BPFO", model.BPFO * f0, OUTER_C), ("BPFI", model.BPFI * f0, INNER_C),
              ("2xBSF", 2 * model.BSF * f0, ROLL_C), ("FTF", model.FTF * f0, ROLL_C)]
    df = pd.DataFrame({"f": f.astype(float), "psd": p.astype(float)})
    mk = _markers(f0, groups, f, p, 25000, fmin=8, lift=2.0)
    return pd.concat([df, pd.DataFrame(_pad(mk, len(df)))], axis=1)


def envelope_frame(a: dict, f0: float) -> pd.DataFrame:
    f, e = a["env_f"], a["env"]
    keep = f >= 3
    f, e = f[keep], e[keep]
    groups = [("1x", f0, SHAFT_C)]
    for h in (1, 2, 3, 4):
        groups.append(("BPFO" if h == 1 else f"{h}xBPFO", h * model.BPFO * f0, OUTER_C))
        groups.append(("BPFI" if h == 1 else f"{h}xBPFI", h * model.BPFI * f0, INNER_C))
    groups += [("2xBSF", 2 * model.BSF * f0, ROLL_C), ("FTF", model.FTF * f0, ROLL_C)]
    df = pd.DataFrame({"f": f.astype(float), "env": e.astype(float)})
    mk = _markers(f0, groups, f, e, model.ENV_FMAX, fmin=3, lift=1.15)
    return pd.concat([df, pd.DataFrame(_pad(mk, len(df)))], axis=1)


def waterfall_frame(a: dict) -> pd.DataFrame:
    wf = a["wf"]
    nt, nf = wf.shape
    t = (np.arange(nt) * 5.0 + 2.5)
    fk = (np.arange(nf) * 5 + 2.5) * 6.25 / 1000.0
    tt, ff = np.meshgrid(t, fk, indexing="ij")
    return pd.DataFrame({"t": tt.ravel(), "f_khz": ff.ravel(), "db": np.round(wf.ravel(), 1)})


def kpi_frame(kind: str, meta: dict, cond: str, rpm: int) -> pd.DataFrame:
    k = meta["kpi"]
    scope = f"{model.LABELS[cond]} at {rpm:,} rpm"
    if kind == "kpi_vel":
        z = model.zone(k["v_rms"])
        row = {"scope": scope, "v_rms": round(k["v_rms"], 2), "zone": z, "zone_text": model.ZONE_TEXT[z],
               "v1": round(k["v1"], 2), "v2": round(k["v2"], 2)}
    elif kind == "kpi_wave":
        row = {"scope": scope, "peak_g": round(k["peak_g"], 2), "rms_g": round(k["rms_g"], 3),
               "crest": round(k["crest"], 1), "kurtosis": round(k["kurtosis"], 1)}
    else:
        row = {"scope": scope, "diagnosis": k["diagnosis"]}
    return pd.DataFrame([row])


def copy_waveform(event: dict, meta: dict, bucket: str) -> dict:
    ctx = event.get("status_context") or {}
    exe = str(ctx.get("execution_id") or "")
    if len(exe) != 32:
        return _fail(event, "The waveform needs the prefix result layout, and this run has no execution id.")
    stem = ctx["result_s3_key"].rsplit(".", 1)[0]
    folder = f"{stem}/{exe}"
    s3 = _client()

    def one(i_part):
        i, p = i_part
        dst = f"{folder}/part-{i:05d}.parquet"
        s3.copy_object(Bucket=ctx["system_bucket"], Key=dst, CopySource={"Bucket": bucket, "Key": p["key"]})
        return {"key": dst, "rows": p["rows"], "bytes": p["bytes"]}

    with ThreadPoolExecutor(max_workers=len(meta["parts"])) as ex:
        parts = list(ex.map(one, enumerate(meta["parts"])))
    manifest = {"layout_version": 1, "format": "parquet", "rows": meta["rows"], "bytes": meta["bytes"], "parts": parts,
                "schema": [{"name": "t", "type": "double"}, {"name": "a", "type": "float"}],
                "source": "vibration_lab", "truncated": False, "truncated_reason": ""}
    mkey = f"{folder}/_manifest.json"
    s3.put_object(Bucket=ctx["system_bucket"], Key=mkey, Body=json.dumps(manifest).encode(), ContentType="application/json")
    message = f"{meta['rows']:,} rows"
    status = {**ctx, "status": "SUCCEEDED", "message": message, "result_layout": "prefix", "result_manifest_key": mkey}
    _report(event, status)
    return {"status": "SUCCEEDED", "message": message, "result_layout": "prefix", "result_manifest_key": mkey}


def copy_slice(event: dict, meta: dict, bucket: str, cond: str, rpm: int) -> dict:
    ctx = event.get("status_context") or {}
    _client().copy_object(Bucket=ctx["system_bucket"], Key=ctx["result_s3_key"],
                          CopySource={"Bucket": bucket, "Key": f"{_root(cond, rpm)}/slice.parquet"})
    message = f"{meta['slice_rows']:,} rows"
    _report(event, {**ctx, "status": "SUCCEEDED", "message": message})
    return {"status": "SUCCEEDED", "message": message}


def handler(event, context=None):
    t0 = time.perf_counter()
    tid = _tile_id(event)
    cond, rpm = _choice(_inputs(event))
    try:
        bucket = _bucket(event)
        meta = ensure(bucket, cond, rpm, context)
        t1 = time.perf_counter()
        f0 = rpm / 60.0
        if tid == "waveform":
            out = copy_waveform(event, meta, bucket)
        elif tid == "waveform_slice":
            out = copy_slice(event, meta, bucket, cond, rpm)
        elif tid == "spectrum":
            out = _frame(event, spectrum_frame(_analysis(bucket, cond, rpm), f0))
        elif tid == "envelope":
            out = _frame(event, envelope_frame(_analysis(bucket, cond, rpm), f0))
        elif tid == "waterfall":
            out = _frame(event, waterfall_frame(_analysis(bucket, cond, rpm)))
        elif tid in ("kpi_vel", "kpi_wave", "diagnosis"):
            out = _frame(event, kpi_frame(tid, meta, cond, rpm))
        else:
            return _fail(event, f"Unknown tile {tid[:40]}.")
    except Exception as exc:  # noqa: BLE001 - a tile must get an answer, not a stack trace
        print(json.dumps({"tile": tid, "error": type(exc).__name__, "detail": str(exc)[:300]}))
        return _fail(event, "Vibration Lab could not answer that.")
    print(json.dumps({"run_id": event.get("run_id"), "tile": tid, "wait_ms": round(1000 * (t1 - t0), 1),
                      "ms": round(1000 * (time.perf_counter() - t0), 1)}))
    return out
