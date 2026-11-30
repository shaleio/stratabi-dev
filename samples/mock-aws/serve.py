"""Run StrataBI Developer Edition against a mock S3: no AWS account, no network.

    pip install "moto[server]>=5"
    python samples/mock-aws/serve.py                  # mock S3 on 127.0.0.1:5055, app on :8050
    python samples/mock-aws/serve.py --seed-only      # start the mock, seed it, list the objects, exit
    python samples/mock-aws/serve.py --check          # run + render every tile, no browser; ok/FAIL each
    python samples/mock-aws/serve.py --data ./my-data --dashboards ./my-dashboards
                                                      # your files at s3://stratabi-mock/data/..., your JSON

What it does, all in this one process:
  1. starts moto's S3 server on 127.0.0.1 (in memory; it is gone when you stop this script),
  2. seeds the bucket `stratabi-mock` with synthetic objects: parquet and CSV tables, a one-row KPI
     result, a 1,000,000-point series, and markdown / JSON / SVG / HTML artifacts,
  3. serves the dashboards in ./dashboards with `stratabi preview`, so their tiles read those objects
     through `"exec": {"type": "cache", "cache_s3_uri": "s3://stratabi-mock/..."}`: the same code
     path a real deployment uses to read S3.

Nothing leaves this machine. AWS credentials are replaced with dummy values and every boto3 call goes
to the mock endpoint (AWS_ENDPOINT_URL). The data is synthetic (fixed seed) and describes no real
company. Athena and Lambda tiles are not mocked here; they need the AWS data plane (see CLAUDE.md).
"""

from __future__ import annotations

import argparse
import io
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUCKET = "stratabi-mock"
PREFIX = "mock"
SEED = 20261130


def _isolate_from_real_aws(endpoint: str) -> None:
    """Point every boto3 client at the mock and make sure no real credentials or profile are used.
    Must run before stratabi (or boto3 clients) are imported."""
    for var in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN"):
        os.environ.pop(var, None)
    os.environ.update({
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_REGION": "us-east-1",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_ENDPOINT_URL": endpoint,
        # The local runtime resolves relative keys and the download button against this bucket.
        "STRATABI_SYSTEM_BUCKET": BUCKET,
    })


def build_objects() -> dict[str, bytes]:
    """The seeded objects, key -> bytes. Deterministic: the same seed gives the same bytes."""
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(SEED)
    objects: dict[str, bytes] = {}

    def parquet(df: pd.DataFrame) -> bytes:
        buf = io.BytesIO()
        df.to_parquet(buf, index=False)
        return buf.getvalue()

    # 23 months (Jan 2025 - Nov 2026) x 4 regions: revenue, orders, margin.
    months = pd.date_range("2025-01-01", periods=23, freq="MS")
    regions = {"North": 1.00, "South": 0.82, "East": 0.67, "West": 1.21}
    rows = []
    for i, month in enumerate(months):
        season = 1 + 0.12 * np.sin(2 * np.pi * (month.month - 3) / 12)
        for region, scale in regions.items():
            orders = int(rng.normal(420 * scale * season * (1 + 0.012 * i), 18))
            revenue = round(orders * rng.normal(312, 9), 2)
            rows.append({"month": month, "region": region, "orders": orders, "revenue": revenue,
                         "margin_pct": round(float(rng.normal(31 + 2 * scale, 1.2)), 1)})
    monthly = pd.DataFrame(rows)
    objects[f"{PREFIX}/sales_monthly.parquet"] = parquet(monthly)

    # Revenue by region over the whole period (a ranking chart).
    by_region = (monthly.groupby("region", as_index=False)["revenue"].sum()
                 .sort_values("revenue").round({"revenue": 2}))
    objects[f"{PREFIX}/revenue_by_region.parquet"] = parquet(by_region)

    # 400 orders as CSV, for the AG Grid table (formats, sorting, download).
    categories = ["Fasteners", "Bearings", "Hydraulics", "Electrical", "Safety"]
    statuses = ["Delivered"] * 7 + ["In transit"] * 2 + ["Late"]
    order_dates = pd.Timestamp("2026-06-01") + pd.to_timedelta(rng.integers(0, 182, 400), unit="D")
    orders = pd.DataFrame({
        "order_id": [f"SO-{100000 + n}" for n in range(400)],
        "order_date": order_dates.strftime("%Y-%m-%d"),
        "region": rng.choice(list(regions), 400),
        "customer": [f"Customer {n:03d}" for n in rng.integers(1, 120, 400)],
        "category": rng.choice(categories, 400),
        "amount": rng.gamma(2.2, 1400, 400).round(2),
        "margin_pct": rng.normal(32, 4, 400).round(1),
        "status": rng.choice(statuses, 400),
    }).sort_values("order_date", ascending=False)
    # "\n" on every platform (pandas defaults to os.linesep), so the bytes match everywhere.
    objects[f"{PREFIX}/orders.csv"] = orders.to_csv(index=False, lineterminator="\n").encode("utf-8")

    # One row for the KPI cards: Jan-Nov 2026 against the same months of 2025.
    this_year = monthly[monthly["month"].dt.year == 2026]
    last_year = monthly[(monthly["month"].dt.year == 2025) & (monthly["month"].dt.month <= 11)]
    kpis = pd.DataFrame([{
        "revenue_ytd": round(float(this_year["revenue"].sum()), 2),
        "revenue_prior_ytd": round(float(last_year["revenue"].sum()), 2),
        "yoy_pct": round(100 * (this_year["revenue"].sum() / last_year["revenue"].sum() - 1), 1),
        "orders_ytd": int(this_year["orders"].sum()),
        "margin_pct": round(float((this_year["margin_pct"] * this_year["revenue"]).sum()
                                  / this_year["revenue"].sum()), 1),
        "late_orders": int((orders["status"] == "Late").sum()),
    }])
    objects[f"{PREFIX}/kpis.parquet"] = parquet(kpis)

    # 1,000,000 samples of one sensor (one per second, about 11.6 days), for plotly_resampler.
    n = 1_000_000
    t = np.arange(n)
    signal = (50 + 8 * np.sin(2 * np.pi * t / 86_400) + 1.5 * np.sin(2 * np.pi * t / 3_600)
              + rng.normal(0, 0.6, n))
    signal[600_000:600_900] += 14  # one excursion to find by zooming
    series = pd.DataFrame({"ts": pd.Timestamp("2026-11-01") + pd.to_timedelta(t, unit="s"),
                           "temperature_c": signal.round(3)})
    objects[f"{PREFIX}/sensor_1m.parquet"] = parquet(series)

    # Artifacts other block types read from a cache tile.
    objects[f"{PREFIX}/notes.md"] = (
        "### Read from S3\n\nThis note is the object `s3://stratabi-mock/mock/notes.md`, loaded by a "
        "`cache` tile and rendered by a **markdown** block. Replace the object and press ↻ to re-read "
        "it.\n").encode("utf-8")
    objects[f"{PREFIX}/status.svg"] = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="480" height="120" viewBox="0 0 480 120">'
        '<rect width="480" height="120" rx="14" fill="#1f6f5c"/>'
        '<text x="240" y="72" font-family="sans-serif" font-size="34" fill="#fff" '
        'text-anchor="middle">SVG artifact from S3</text></svg>').encode("utf-8")
    objects[f"{PREFIX}/report.html"] = (
        "<!doctype html><html><body style=\"font-family:sans-serif;margin:16px\">"
        "<h3 style=\"margin-top:0\">HTML artifact</h3><p>An HTML object rendered by a "
        "<code>raw_html</code> block in a sandboxed frame. Its script runs; it cannot reach the "
        "app's cookies or storage.</p><p>Frame clock: <b id=\"c\"></b></p>"
        "<script>setInterval(function(){document.getElementById('c').textContent="
        "new Date().toLocaleTimeString()},1000)</script></body></html>").encode("utf-8")
    return objects


def local_files(folder: Path) -> dict[str, Path]:
    """Your own files for the mock: every file under `folder`, keyed data/<path inside the folder>."""
    return {f"data/{p.relative_to(folder).as_posix()}": p
            for p in sorted(folder.rglob("*")) if p.is_file()}


def seed(endpoint: str, data: Path | None = None) -> dict[str, int]:
    import boto3

    s3 = boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1")
    existing = {b["Name"] for b in s3.list_buckets().get("Buckets", [])}
    if BUCKET not in existing:
        s3.create_bucket(Bucket=BUCKET)
    sizes = {}
    for key, body in build_objects().items():
        s3.put_object(Bucket=BUCKET, Key=key, Body=body)
        sizes[key] = len(body)
    for key, path in (local_files(data) if data else {}).items():
        s3.upload_file(str(path), BUCKET, key)
        sizes[key] = path.stat().st_size
    return sizes


def _port_free(port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _describe(result) -> str:
    if result is None:
        return "static"
    if hasattr(result, "shape"):
        return f"{result.shape[0]:,} row(s) x {result.shape[1]} column(s)"
    if isinstance(result, str):
        return f"{len(result):,} characters"
    if isinstance(result, dict) and result.get("data_uri"):
        return "image"
    return type(result).__name__


def check_tiles(folder: Path, timings: bool = False) -> int:
    """Without a browser: run every tile of every dashboard in `folder` the way the Dashboard page
    does (execute_tile, then render_block) against the seeded mock, and print one line per tile.
    Athena and Lambda tiles cannot run here: they are listed as skipped, not failed. With
    `timings`, also each tile's milliseconds (run, render, and serializing what the page sends) and
    the size it sends the browser. Returns the number of tiles that failed."""
    import json
    import time

    from stratabi.core.renderer import render_block
    from stratabi.core.runner import execute_tile

    to_json = None
    if timings:
        from plotly.io.json import to_json_plotly as to_json

    failed = skipped = total = 0
    for path in sorted(folder.glob("*.json")):
        try:
            layout = json.loads(path.read_text(encoding="utf-8")).get("layout") or []
        except (OSError, ValueError) as exc:
            print(f"  FAIL {path.name}: not valid JSON ({exc})")
            failed += 1
            continue
        for tile in layout:
            total += 1
            label = f"{path.stem}/{tile.get('id')}"
            exec_type = (tile.get("exec") or {}).get("type")
            if exec_type in ("athena", "lambda"):
                print(f"  skip {label}: {exec_type} tile, runs only on AWS (check a cache stand-in "
                      "of it locally)")
                skipped += 1
                continue
            started = time.perf_counter()
            try:
                result = execute_tile(tile, dashboard_key=path.stem) if tile.get("exec") else None
                if isinstance(result, dict) and str(result.get("status", "")).upper() == "FAILED":
                    raise RuntimeError(result.get("message") or "the run failed")
                component = render_block(tile["block"], result, tile_id=tile.get("id"))
                payload = to_json(component) if to_json else ""
            except Exception as exc:  # noqa: BLE001 - report every tile, then the count
                print(f"  FAIL {label}: {type(exc).__name__}: {exc}")
                failed += 1
                continue
            line = f"  ok   {label}: {_describe(result)}"
            if timings:
                ms = (time.perf_counter() - started) * 1000
                kb = len(payload) / 1024
                line += f"  {ms:,.0f} ms  {kb:,.1f} KB" if kb < 10 else f"  {ms:,.0f} ms  {kb:,.0f} KB"
                line += " to the browser"
            print(line)
    tail = f", {skipped} skipped (need AWS)" if skipped else ""
    print(f"{total - failed - skipped} tile(s) ok, {failed} failed{tail}")
    return failed


def _reachable(endpoint: str) -> bool:
    import urllib.error
    import urllib.request

    try:
        urllib.request.urlopen(endpoint, timeout=3)
    except urllib.error.HTTPError:
        return True          # it answered (S3 endpoints answer / with 403 or XML)
    except OSError:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="StrataBI Developer Edition against a mock S3 (moto).")
    p.add_argument("--host", default="127.0.0.1", help="App interface (default 127.0.0.1).")
    p.add_argument("--port", type=int, default=8050, help="App port (default 8050).")
    p.add_argument("--s3-port", type=int, default=5055, help="Mock S3 port (default 5055).")
    p.add_argument("--endpoint-url", default=None,
                   help="Use an S3 mock that is already running (moto or LocalStack in Docker, e.g. "
                        "http://127.0.0.1:5000) instead of starting one in this process.")
    p.add_argument("--seed-only", action="store_true", help="Seed the mock, list the objects, and exit.")
    p.add_argument("--check", action="store_true",
                   help="Seed the mock, run and render every tile of the dashboards (no browser), "
                        "print ok/FAIL per tile, and exit (1 if any failed).")
    p.add_argument("--timings", action="store_true",
                   help="With --check: also print each tile's time (run + render) and the size of "
                        "what it sends the browser.")
    p.add_argument("--dashboards", default=str(HERE / "dashboards"),
                   help="Folder of dashboard JSON to serve (default: ./dashboards next to this script).")
    p.add_argument("--data", default=None,
                   help="Also upload every file in this folder to s3://stratabi-mock/data/<path> "
                        "(your own .csv / .parquet / .json / .md / .html / .png / .svg).")
    args = p.parse_args(argv)
    try:
        sys.stdout.reconfigure(line_buffering=True)  # progress shows up when output goes to a file
    except (AttributeError, ValueError):
        pass

    external = args.endpoint_url.rstrip("/") if args.endpoint_url else None
    ThreadedMotoServer = None
    if not external:
        try:
            from moto.server import ThreadedMotoServer
        except ImportError:
            print('error: moto is not installed. Run: pip install "moto[server]>=5" '
                  "(or start a mock in Docker and pass --endpoint-url)", file=sys.stderr)
            return 1
    data = Path(args.data).expanduser().resolve() if args.data else None
    if data and not data.is_dir():
        print(f"error: --data {args.data}: not a folder", file=sys.stderr)
        return 1
    serve_app = not (args.seed_only or args.check)
    ports = ([] if external else [args.s3_port]) + ([args.port] if serve_app else [])
    busy = [p for p in ports if not _port_free(p)]
    if busy:
        print(f"error: port {', '.join(map(str, busy))} is in use (another StrataBI or mock running?). "
              "Stop it, or pick others with --port / --s3-port.", file=sys.stderr)
        return 1
    if external and not _reachable(external):
        print(f"error: nothing answers at {external}. Start the mock first, e.g.\n"
              f"  docker run --rm -d -p 5000:5000 --name stratabi-mock-s3 motoserver/moto",
              file=sys.stderr)
        return 1

    endpoint = external or f"http://127.0.0.1:{args.s3_port}"
    _isolate_from_real_aws(endpoint)

    import logging
    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # no line per mock S3 request
    logging.getLogger("botocore").setLevel(logging.WARNING)  # no "Found endpoint ... via environment"
    server = None
    if not external:
        server = ThreadedMotoServer(ip_address="127.0.0.1", port=args.s3_port, verbose=False)
        server.start()
    try:
        sizes = seed(endpoint, data)
        where = "running elsewhere" if external else "in memory"
        print(f"mock S3: {endpoint}  bucket {BUCKET}  ({len(sizes)} objects, {where})")
        for key, size in sizes.items():
            print(f"  s3://{BUCKET}/{key}  {size:,} bytes")
        if args.seed_only:
            return 0
        if args.check:
            os.environ["STRATABI_MODE"] = "local"  # as `stratabi preview` serves them
            folder = Path(args.dashboards).expanduser().resolve()
            return 1 if check_tiles(folder, timings=args.timings) else 0
        from stratabi.cli import main as stratabi_main
        return stratabi_main(["preview", args.dashboards, "--host", args.host, "--port", str(args.port)])
    finally:
        if server is not None:
            server.stop()


if __name__ == "__main__":
    raise SystemExit(main())
