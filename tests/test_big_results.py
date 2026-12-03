"""Big dataframe results read straight from S3 with pyarrow (core/big_results.py): the prefix layout
(manifest + Parquet parts), large single objects through the dataset reader, chart filters pushed to
the read, tables paged from S3, the memory check, and downsampled rows for external blocks.
Needs the real libraries (numpy, pandas, pyarrow): run it on its own, for example in a clean container:
    docker run --rm -v <repo>:/src python:3.12-bookworm sh -c "cp -r /src /app && cd /app && pip install -q -e '.[dev]' 'moto[server]>=5' && python -m pytest tests/test_big_results.py -q"
In the unit suite (stubbed libraries) every test here is skipped; tests/test_result_layouts.py covers
the pure-Python rules there."""
import hashlib
import io
import json
import os
import time

import pytest

try:
    import fcntl  # noqa: F401
except ImportError:        # Windows: no shared memory ledger (big_results._ledger yields None)
    fcntl = None
needs_ledger = pytest.mark.skipif(fcntl is None, reason="the shared memory ledger needs fcntl (Linux)")

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
if type(np).__name__ == "MagicMock" or type(pd).__name__ == "MagicMock":
    pytest.skip("needs the real numpy / pandas (run in the app image)", allow_module_level=True)
pa = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")

import stratabi.core.s3_loader as s3l  # noqa: E402
from stratabi.core import big_results as br  # noqa: E402
from stratabi.core import runner as r  # noqa: E402
from stratabi.core.binder import bind_figure  # noqa: E402
from stratabi.core.projection import load_options  # noqa: E402

BUCKET = "sys"
RUN = "a" * 64
KEY = f"runtime/results/dash=0123456789abcdef/session=s1/tile=t1/run={RUN}/result.parquet"
STEM = KEY[:-len(".parquet")]
EXEC = "e" * 32
FOLDER = f"{STEM}/{EXEC}"          # each execution writes its own folder


class NoSuchKey(Exception):
    def __init__(self, key):
        super().__init__(f"NoSuchKey: {key}")
        self.response = {"Error": {"Code": "NoSuchKey"}}


class FakeS3:
    """get_object with Range / IfMatch the way S3 answers them; counts requests and bytes."""

    def __init__(self, blobs=None):
        self.blobs = dict(blobs or {})
        self.meta = {}
        self.calls, self.bytes_sent = [], 0

    def put(self, key, body, metadata=None):
        self.blobs[key] = body
        self.meta[key] = dict(metadata or {})

    def get_object(self, Bucket, Key, Range=None, IfMatch=None):
        if Key not in self.blobs:
            raise NoSuchKey(Key)
        body = self.blobs[Key]
        self.calls.append((Key, Range))
        etag = '"%s"' % hashlib.md5(body).hexdigest()
        resp = {"ETag": etag, "ContentLength": len(body), "Metadata": dict(self.meta.get(Key) or {})}
        if Range:
            spec, n = Range[len("bytes="):], len(body)
            if spec.startswith("-"):
                start, end = max(0, n - int(spec[1:])), n - 1
            else:
                a, b = spec.split("-")
                start, end = int(a), min(int(b), n - 1)
            body = body[start:end + 1]
            resp["ContentRange"] = f"bytes {start}-{end}/{n}"
            resp["ContentLength"] = len(body)
        self.bytes_sent += len(body)
        resp["Body"] = io.BytesIO(body)
        return resp

    def generate_presigned_url(self, op, Params, ExpiresIn):
        return f"https://signed/{Params['Bucket']}/{Params['Key']}"


def frame(n, seed=1, start=0):
    rng = np.random.default_rng(seed)
    return pd.DataFrame({
        "ts": pd.date_range("2025-01-01", periods=n, freq="s") + pd.Timedelta(seconds=start),
        "value": np.cumsum(rng.standard_normal(n)),
        "flow": rng.uniform(0, 100, n),
        "well": np.array(["w%02d" % (i % 7) for i in range(start, start + n)]),
        "note": ["row %d %s" % (i, "x" * (i % 13)) for i in range(start, start + n)],
    })


def parquet(df, row_group_size=10_000):
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), buf, row_group_size=row_group_size)
    return buf.getvalue()


def put_prefix(fake, df, parts=3, row_group_size=10_000, stem=FOLDER, manifest_extra=None):
    """Write df as `parts` Parquet parts and the manifest, the way a connector module does."""
    entries, chunks = [], np.array_split(np.arange(len(df)), parts)
    for i, idx in enumerate(chunks):
        body = parquet(df.iloc[idx].reset_index(drop=True), row_group_size)
        key = f"{stem}/part-{i:05d}.parquet"
        fake.put(key, body)
        entries.append({"key": key, "rows": int(len(idx)), "bytes": len(body)})
    schema = pa.Schema.from_pandas(df, preserve_index=False)
    manifest = {"layout_version": 1, "format": "parquet", "rows": len(df),
                "bytes": sum(e["bytes"] for e in entries), "parts": entries,
                "schema": [{"name": f.name, "type": str(f.type)} for f in schema], "source": "test_connector",
                **(manifest_extra or {})}
    fake.put(f"{stem}/_manifest.json", json.dumps(manifest).encode())
    return manifest


def chunk_bytes(blob, columns):
    meta = pq.ParquetFile(io.BytesIO(blob)).metadata
    return sum(meta.row_group(g).column(i).total_compressed_size for g in range(meta.num_row_groups)
               for i in range(meta.num_columns) if meta.row_group(g).column(i).path_in_schema in columns)


def status(**extra):
    return {"run_id": RUN, "status": "SUCCEEDED", "result_kind": "dataframe", "result_format": "parquet",
            "result_s3_key": KEY, "system_bucket": BUCKET, "result_layout": "prefix",
            "result_manifest_key": f"{FOLDER}/_manifest.json", "execution_id": EXEC, **extra}


@pytest.fixture
def fake(monkeypatch, tmp_path):
    f = FakeS3()
    monkeypatch.setenv("STRATABI_RESULT_MEMORY_LEDGER", str(tmp_path / "ledger.json"))
    monkeypatch.setattr(s3l, "s3", f)
    monkeypatch.setenv("STRATABI_SYSTEM_BUCKET", BUCKET)
    monkeypatch.delenv("STRATABI_RESULT_MEMORY_MB", raising=False)
    monkeypatch.delenv("STRATABI_BIG_RESULT_MB", raising=False)
    monkeypatch.delenv("STRATABI_TABLE_MAX_ROWS", raising=False)
    monkeypatch.setattr(br, "memory_status", lambda: None)
    br._frag_cache.clear()
    br._group_cache.clear()
    return f


LINE = {"type": "plotly_resampler", "config": {"figure": {"data": [
    {"type": "scattergl", "mode": "lines", "x": "@ts", "y": "@value"}]}}}


# --- the prefix layout --------------------------------------------------------------------------

def test_prefix_parts_read_as_one_frame_in_order(fake):
    df = frame(50_000)
    put_prefix(fake, df, parts=4)
    got = s3l.load_result_from_status(status())
    pd.testing.assert_frame_equal(got.reset_index(drop=True), df)


def test_prefix_reads_only_the_bound_columns(fake):
    df = frame(60_000)
    put_prefix(fake, df, parts=3)
    fake.calls.clear()
    fake.bytes_sent = 0
    got = r.load_for_block(status(), LINE)
    assert list(got.columns) == ["ts", "value"]
    pd.testing.assert_frame_equal(got.reset_index(drop=True), df[["ts", "value"]])
    # the bound columns' chunks and each part's footer (opened twice: schema, then scan), nothing else
    parts = [b for k, b in fake.blobs.items() if k.endswith(".parquet")]
    allowed = sum(chunk_bytes(b, {"ts", "value"}) + 2 * (64 << 10) for b in parts)
    assert fake.bytes_sent <= allowed + 4096, (fake.bytes_sent, allowed)
    assert fake.bytes_sent < sum(len(b) for b in parts) - sum(chunk_bytes(b, {"note"}) for b in parts)
    assert all(not k.endswith("/") for k, _ in fake.calls)   # never a listing


def test_prefix_never_lists_and_a_missing_manifest_is_not_finished(fake):
    df = frame(1000)
    put_prefix(fake, df, parts=2)
    del fake.blobs[f"{FOLDER}/_manifest.json"]
    with pytest.raises(br.ResultNotFinished, match="Result not finished:.*_manifest.json is missing"):
        s3l.load_result_from_status(status())
    out = r._handle_status_result(status(), LINE)
    assert out["status"] == "FAILED" and out["message"].startswith("Result not finished:")


@pytest.mark.parametrize("bad", [
    f"runtime/results/dash=0123456789abcdef/session=s1/tile=t1/run={'b' * 64}/result/part-00000.parquet",
    f"{FOLDER}/../other/part-00000.parquet",
    f"{FOLDER}/sub/part-00000.parquet",
    f"{FOLDER}/part-00000.csv",
    "analyst/dashboards/default.json",
])
def test_a_manifest_naming_keys_outside_the_run_is_refused(fake, bad):
    df = frame(1000)
    manifest = put_prefix(fake, df, parts=1)
    manifest["parts"][0]["key"] = bad
    fake.put(f"{FOLDER}/_manifest.json", json.dumps(manifest).encode())
    with pytest.raises(br.ResultRefused):
        s3l.load_result_from_status(status())
    assert not any(k == bad for k, _ in fake.calls)


def test_a_manifest_whose_counts_do_not_add_up_is_not_finished(fake):
    df = frame(1000)
    manifest = put_prefix(fake, df, parts=2)
    manifest["rows"] += 1
    fake.put(f"{FOLDER}/_manifest.json", json.dumps(manifest).encode())
    with pytest.raises(br.ResultNotFinished, match="add up"):
        s3l.load_result_from_status(status())


def test_a_declared_manifest_key_elsewhere_is_refused(fake):
    put_prefix(fake, frame(100), parts=1)
    with pytest.raises(br.ResultRefused, match="result_manifest_key must be"):
        s3l.load_result_from_status(status(result_manifest_key="runtime/results/other/_manifest.json"))


def test_a_row_naming_another_bucket_or_run_folder_is_refused(fake):
    put_prefix(fake, frame(100), parts=1)
    with pytest.raises(br.ResultRefused, match="bucket"):
        s3l.load_result_from_status(status(system_bucket="someone-elses"))
    with pytest.raises(br.ResultRefused, match="own result folder"):
        s3l.load_result_from_status(status(run_id="c" * 64))


def test_an_empty_prefix_result_is_an_empty_frame(fake):
    fake.put(f"{FOLDER}/_manifest.json", json.dumps({
        "layout_version": 1, "format": "parquet", "rows": 0, "bytes": 0, "parts": [],
        "schema": [{"name": "ts", "type": "timestamp[us]"}, {"name": "value", "type": "double"}]}).encode())
    got = s3l.load_result_from_status(status())
    assert got.empty and list(got.columns) == ["ts", "value"]


def test_the_chart_binds_the_same_as_from_the_whole_frame(fake):
    df = frame(30_000)
    put_prefix(fake, df, parts=3)
    got = r.load_for_block(status(), LINE)
    bound = bind_figure(LINE["config"]["figure"], got)
    full = bind_figure(LINE["config"]["figure"], df)
    np.testing.assert_array_equal(bound["data"][0]["x"], full["data"][0]["x"])
    np.testing.assert_array_equal(bound["data"][0]["y"], full["data"][0]["y"])


# --- filters pushed to the read -----------------------------------------------------------------

FILTERED = {"type": "plotly", "config": {"figure": {"data": [
    {"type": "scatter", "mode": "lines", "x": "@ts", "y": "@value",
     "transforms": [{"type": "filter", "target": "flow", "operation": ">=", "value": 90}]},
    {"type": "scatter", "mode": "lines", "x": "@ts", "y": "@flow",
     "transforms": [{"type": "filter", "target": "flow", "operation": ">=", "value": 90},
                    {"type": "filter", "target": "well", "operation": "=", "value": "w03"}]}]}}}


def test_filters_every_trace_shares_are_pushed_down_and_bind_the_same(fake):
    df = frame(40_000)
    put_prefix(fake, df, parts=2, row_group_size=2_000)
    got = r.load_for_block(status(), FILTERED)
    assert len(got) == int((df["flow"] >= 90).sum())          # only the shared filter
    bound = bind_figure(FILTERED["config"]["figure"], got)
    full = bind_figure(FILTERED["config"]["figure"], df)
    for b, f in zip(bound["data"], full["data"]):
        np.testing.assert_array_equal(b["x"], f["x"])
        np.testing.assert_array_equal(b["y"], f["y"])


def test_row_groups_outside_a_time_filter_are_never_fetched(fake):
    df = frame(100_000)
    put_prefix(fake, df, parts=1, row_group_size=5_000)
    block = {"type": "plotly", "config": {"figure": {"data": [
        {"type": "scatter", "mode": "lines", "x": "@ts", "y": "@value",
         "transforms": [{"type": "filter", "target": "x", "operation": "[]",
                         "value": ["2025-01-01T00:10:00", "2025-01-01T00:20:00"]}]}]}}}
    fake.bytes_sent = 0
    got = r.load_for_block(status(), block)
    assert len(got) == 601
    whole = fake.blobs[f"{FOLDER}/part-00000.parquet"]
    assert fake.bytes_sent < 0.2 * len(whole)


def test_a_layout_reference_keeps_every_row(fake):
    block = {"type": "plotly", "config": {"figure": {
        "layout": {"title": {"text": "@value[0]"}},
        "data": FILTERED["config"]["figure"]["data"]}}}
    df = frame(5_000)
    put_prefix(fake, df, parts=1)
    assert load_options(block)["trace_filters"] is None
    assert len(r.load_for_block(status(), block)) == len(df)


# --- big single objects -------------------------------------------------------------------------

def test_a_big_single_object_goes_through_the_dataset_reader(fake, monkeypatch):
    df = frame(200_000)
    blob = parquet(df, 20_000)
    fake.put(KEY, blob)
    monkeypatch.setattr(br, "big_result_bytes", lambda: 1024)
    seen = []
    real = br.read_table
    monkeypatch.setattr(br, "read_table", lambda *a, **k: seen.append(a) or real(*a, **k))
    got = r.load_for_block({**status(), "result_layout": None}, LINE)
    assert seen and list(got.columns) == ["ts", "value"]
    pd.testing.assert_frame_equal(got.reset_index(drop=True), df[["ts", "value"]])
    # no bound column at all: every column, whole
    got = s3l.load_result_from_status({**status(), "result_layout": None})
    pd.testing.assert_frame_equal(got.reset_index(drop=True), df)


def test_small_single_objects_keep_the_ranged_read(fake, monkeypatch):
    df = frame(5_000)
    fake.put(KEY, parquet(df))
    monkeypatch.setattr(br, "read_table", lambda *a, **k: pytest.fail("dataset reader used"))
    got = r.load_for_block({**status(), "result_layout": None}, LINE)
    pd.testing.assert_frame_equal(got.reset_index(drop=True), df[["ts", "value"]])


# --- the memory check -------------------------------------------------------------------------

def test_a_result_that_does_not_fit_fails_the_tile_before_any_part_is_read(fake, monkeypatch):
    df = frame(50_000)
    put_prefix(fake, df, parts=2)
    monkeypatch.setattr(br, "memory_status", lambda: (1 << 30, (1 << 30) - (2 << 20), "test"))
    fake.calls.clear()
    out = r._handle_status_result(status(), LINE)
    assert out["status"] == "FAILED"
    assert out["message"].startswith("Too large to load: this result needs about")
    assert "50,000 rows x 2 columns" in out["message"] and "free of 1.0 GB" in out["message"]
    # Only the manifest and the parts' footers (tail reads, checked against the manifest): no column data.
    assert all(k.endswith("_manifest.json") or (rng or "").startswith("bytes=-") for k, rng in fake.calls)
    assert fake.bytes_sent < 200_000


def test_a_deployment_cap_refuses_by_estimate(fake, monkeypatch):
    put_prefix(fake, frame(50_000), parts=1)
    monkeypatch.setenv("STRATABI_RESULT_MEMORY_MB", "1")
    with pytest.raises(br.ResultTooLarge, match="STRATABI_RESULT_MEMORY_MB = 1"):
        r.load_for_block(status(), LINE)
    monkeypatch.setenv("STRATABI_RESULT_MEMORY_CHECK", "0")
    assert len(r.load_for_block(status(), LINE)) == 50_000


def test_the_estimate_is_above_what_the_load_holds(fake):
    df = frame(100_000)
    put_prefix(fake, df, parts=2)
    source = br.prefix_source(status())
    for cols in (["ts", "value"], ["value", "well"], None):
        est = br.footer_estimate(br.verified_fragments(source), br.projected(source.names, cols))
        got = br.to_frame(br.read_table(BUCKET, source.parts, cols))
        held = int(got.memory_usage(deep=True).sum())
        assert est.pandas_bytes >= 0.8 * held, (cols, est, held)
        assert est.peak_bytes >= held, (cols, est.peak_bytes, held)


# --- tables paged from S3 -----------------------------------------------------------------------

TABLE = {"type": "table", "config": {"max_rows": 1000, "column_defs": [
    {"field": "ts", "format": "datetime"}, {"field": "value"}, {"field": "well"}]}}


def test_a_long_table_is_paged_not_loaded(fake):
    df = frame(25_000)
    put_prefix(fake, df, parts=3, row_group_size=1_000)
    fake.calls.clear()
    paged = r.load_for_block(status(), TABLE)
    assert isinstance(paged, br.PagedResult) and paged.rows == 25_000
    assert paged.names == ["ts", "value", "well"]
    assert all(k.endswith("_manifest.json") for k, _ in fake.calls)       # nothing loaded
    for start, end in ((0, 100), (8_300, 8_400), (8_000, 9_500), (24_950, 25_100)):
        got = paged.read_rows(start, end).to_pandas()
        pd.testing.assert_frame_equal(got, df[["ts", "value", "well"]].iloc[start:min(end, 25_000)]
                                      .reset_index(drop=True))


def test_a_single_object_table_is_paged_from_its_footer(fake):
    df = frame(12_000)
    fake.put(KEY, parquet(df, 1_000))
    paged = r.load_for_block({**status(), "result_layout": None}, TABLE)
    assert isinstance(paged, br.PagedResult) and paged.rows == 12_000
    got = paged.read_rows(5_500, 5_600).to_pandas()
    pd.testing.assert_frame_equal(got, df[["ts", "value", "well"]].iloc[5_500:5_600].reset_index(drop=True))


def test_the_grid_is_served_its_rows_through_the_run_it_was_drawn_for(fake, monkeypatch):
    from stratabi.core import table_pages
    df = frame(25_000)
    put_prefix(fake, df, parts=3, row_group_size=1_000)
    tile = {"id": "t1", "exec": {"type": "lambda", "module_id": "m", "lambda_index": 0}, "block": TABLE}
    asked = {}

    def tile_run(tile_, dashboard_key, session, run):
        asked.update(dashboard_key=dashboard_key, session=session, run=run)
        return status() if run == RUN else None
    monkeypatch.setattr(r, "tile_run", tile_run)
    out = table_pages.serve(tile, "dash-key", "s1", RUN, 100, 110)
    assert out["rowCount"] == 25_000 and len(out["rowData"]) == 10
    assert out["rowData"][0]["ts"] == "2025-01-01 00:01" and out["rowData"][0]["well"] == df["well"][100]
    assert asked == {"dashboard_key": "dash-key", "session": "s1", "run": RUN}
    with pytest.raises(table_pages.PageError):
        table_pages.serve(tile, "dash-key", "s1", "f" * 64, 0, 10)
    big = table_pages.serve(tile, "dash-key", "s1", RUN, 0, 1_000_000)
    assert len(big["rowData"]) == table_pages.MAX_PAGE_ROWS


def test_the_table_block_draws_an_infinite_grid_for_a_paged_result(fake):
    from stratabi.blocks.table import TableBlock
    put_prefix(fake, frame(5_000), parts=1)
    paged = r.load_for_block(status(), TABLE)
    out = TableBlock(config=TABLE["config"], result=paged, tile_id="t1").render()
    grid = out.children[1]
    assert grid.rowModelType == "infinite"
    assert grid.id == {"type": "sbi-paged-table", "tile_id": "t1", "run": RUN}
    assert all(d["sortable"] is False and d["filter"] is False for d in grid.columnDefs)
    assert "5,000 rows" in out.children[0].children


# --- external blocks (uPlot): downsampled rows -------------------------------------------------

def test_downsampled_rows_keep_every_peak_and_stay_whole():
    from stratabi.core import large_data
    n = 2_000_000
    df = pd.DataFrame({"t": pd.date_range("2025-01-01", periods=n, freq="s"),
                       "a": np.sin(np.arange(n) / 5000.0), "b": np.cos(np.arange(n) / 7000.0), "c": "x"})
    df.loc[123_456, "a"] = 50.0
    df.loc[1_500_000, "b"] = -60.0
    got = large_data.downsample_rows(df, "t", ["a", "b"], 5_000)
    assert len(got) <= 10_000 and got["a"].max() == 50.0 and got["b"].min() == -60.0
    assert got["t"].is_monotonic_increasing
    pd.testing.assert_frame_equal(got, df.loc[got.index])       # whole rows, unchanged
    shuffled = df.sample(frac=1.0, random_state=3)
    again = large_data.downsample_rows(shuffled, "t", ["a"], 5_000)
    assert again["t"].is_monotonic_increasing and again["a"].max() == 50.0


# --- pyarrow's own S3 client against an S3 endpoint --------------------------------------------

def test_the_native_s3_client_reads_a_prefix_result(monkeypatch):
    moto_server = pytest.importorskip("moto.server")
    boto3 = pytest.importorskip("boto3")
    server = moto_server.ThreadedMotoServer(ip_address="127.0.0.1", port=0)
    server.start()
    try:
        host, port = server.get_host_and_port()
        endpoint = f"http://{host}:{port}"
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
        monkeypatch.setenv("AWS_ENDPOINT_URL_S3", endpoint)
        monkeypatch.setenv("STRATABI_SYSTEM_BUCKET", BUCKET)
        monkeypatch.setattr(br, "_session", None)
        monkeypatch.setattr(br, "_fs_cache", None)
        monkeypatch.setattr(br, "memory_status", lambda: None)
        client = boto3.client("s3", region_name="us-east-1", endpoint_url=endpoint)
        client.create_bucket(Bucket=BUCKET)
        monkeypatch.setattr(s3l, "s3", client)
        staged = FakeS3()
        df = frame(40_000)
        put_prefix(staged, df, parts=4, row_group_size=4_000)
        for key, body in staged.blobs.items():
            client.put_object(Bucket=BUCKET, Key=key, Body=body)
        from pyarrow import fs as pafs
        assert isinstance(br.arrow_filesystem(), pafs.S3FileSystem)
        got = r.load_for_block(status(), LINE)
        pd.testing.assert_frame_equal(got.reset_index(drop=True), df[["ts", "value"]])
        paged = r.load_for_block(status(), TABLE)
        pd.testing.assert_frame_equal(paged.read_rows(9_990, 10_010).to_pandas(),
                                      df[["ts", "value", "well"]].iloc[9_990:10_010].reset_index(drop=True))
    finally:
        server.stop()


# --- the chart's zoom files ----------------------------------------------------------------------

def test_series_sharing_one_time_column_share_its_conversion_and_its_zoom_file(tmp_path, monkeypatch):
    import time as _time
    from stratabi.core import large_data
    monkeypatch.setenv("STRATABI_RESAMPLE_DIR", str(tmp_path / "spill"))
    n = 600_000
    df = pd.DataFrame({"ts": pd.date_range("2025-01-01", periods=n, freq="s").astype("datetime64[us]"),
                       "a": np.sin(np.arange(n) / 900.0), "b": np.cos(np.arange(n) / 700.0)})
    fig = bind_figure({"data": [{"type": "scattergl", "mode": "lines", "x": "@ts", "y": "@a"},
                                {"type": "scattergl", "mode": "lines", "x": "@ts", "y": "@b"}]}, df)
    assert fig["data"][0]["x"] is fig["data"][1]["x"]                        # one conversion of ts
    assert fig["data"][0]["x"].dtype == np.dtype("datetime64[s]")
    fig, series = large_data.downsample_figure(fig, 1000)
    assert series[0]["x"] is series[1]["x"] and series[0]["kind"] == "datetime:s"
    token = large_data.spill(series, "", 1000, background=True)              # drawn before it is written
    deadline = _time.time() + 20
    while large_data.load(token) is None and _time.time() < deadline:
        _time.sleep(0.05)
    meta, arrays = large_data.load(token)
    assert [t["x_slot"] for t in meta["traces"]] == [0, 0]
    assert sorted(p.name for p in (tmp_path / "spill" / token).iterdir()) == ["meta.json", "x0.npy", "y0.npy", "y1.npy"]
    lo, hi = "2025-01-02 00:00:00", "2025-01-02 06:00:00"
    out = large_data.refine(token, {"xaxis.range[0]": lo, "xaxis.range[1]": hi}, "")
    assert len(out) == 2
    xs = out[0][1]
    assert xs.dtype.kind == "M" and xs.min() <= np.datetime64(lo.replace(" ", "T")) <= xs.max()
    assert xs.max() >= np.datetime64(hi.replace(" ", "T"))


# --- compression codecs ------------------------------------------------------------------------

def coded(df, codec, row_group_size=10_000):
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), buf, row_group_size=row_group_size,
                   compression=codec)
    return buf.getvalue()


def as_lzo(blob):
    """The same file with every column chunk's codec set to LZO (Parquet allows it; pyarrow never
    implemented it): the footer's ColumnMetaData.codec, SNAPPY (1) -> LZO (3)."""
    raw = bytearray(blob)
    flen = int.from_bytes(raw[-8:-4], "little")
    start = len(raw) - 8 - flen
    footer = bytes(raw[start:len(raw) - 8])
    meta = pq.ParquetFile(io.BytesIO(blob)).metadata
    for name in {meta.schema.column(i).path for i in range(meta.num_columns)}:
        needle = bytes([0x18, len(name)]) + name.encode() + b"\x15\x02"   # path_in_schema, then codec
        at = footer.find(needle)
        while at >= 0:
            raw[start + at + len(needle) - 1] = 0x06
            at = footer.find(needle, at + 1)
    out = bytes(raw)
    codecs = {pq.ParquetFile(io.BytesIO(out)).metadata.row_group(g).column(i).compression
              for g in range(meta.num_row_groups) for i in range(meta.num_columns)}
    assert codecs == {"LZO"}, codecs
    return out


@pytest.mark.parametrize("codec", ["snappy", "zstd", "lz4", "gzip", "brotli", "none"])
def test_every_common_codec_reads_in_both_layouts(fake, monkeypatch, codec):
    df = frame(30_000)
    fake.put(KEY, coded(df, codec))
    got = r.load_for_block({**status(), "result_layout": None}, LINE)                 # ranged read
    pd.testing.assert_frame_equal(got.reset_index(drop=True), df[["ts", "value"]])
    monkeypatch.setattr(br, "big_result_bytes", lambda: 1024)
    got = r.load_for_block({**status(), "result_layout": None}, LINE)                 # dataset reader
    pd.testing.assert_frame_equal(got.reset_index(drop=True), df[["ts", "value"]])
    fake.put(f"{FOLDER}/part-00000.parquet", coded(df, codec))                          # prefix
    fake.put(f"{FOLDER}/_manifest.json", json.dumps({
        "layout_version": 1, "format": "parquet", "rows": len(df), "bytes": len(coded(df, codec)),
        "parts": [{"key": f"{FOLDER}/part-00000.parquet", "rows": len(df), "bytes": len(coded(df, codec))}],
        "schema": [{"name": f.name, "type": str(f.type)} for f in pa.Schema.from_pandas(df, preserve_index=False)],
        "source": "test_connector"}).encode())
    got = r.load_for_block(status(), LINE)
    pd.testing.assert_frame_equal(got.reset_index(drop=True), df[["ts", "value"]])


def test_a_codec_the_task_cannot_read_names_itself(fake, monkeypatch):
    df = frame(30_000)
    lzo = as_lzo(coded(df, "snappy"))
    fake.put(KEY, lzo)
    single = {**status(), "result_layout": None}
    for big in (64 << 20, 1024):                    # ranged read, then the dataset reader
        monkeypatch.setattr(br, "big_result_bytes", lambda big=big: big)
        with pytest.raises(br.ResultUnreadable, match=r"compressed with LZO.*Snappy, ZSTD, LZ4, gzip or Brotli"):
            r.load_for_block(single, LINE)
        with pytest.raises(br.ResultUnreadable, match="LZO"):
            s3l.load_result_from_status(single)    # whole object, no projection
    # The tile fails with that message (sync path), coded result_unreadable.
    out = {}
    try:
        r.load_for_block(single, LINE)
    except br.BigResultError as e:
        out = {"status": "FAILED", "message": str(e)}
    assert out["message"].startswith("Result unreadable:")
    # A paged table fails at its first page, not with an empty grid.
    from stratabi.blocks.table import TableBlock
    fake.put(KEY, as_lzo(coded(frame(12_000), "snappy", 1_000)))
    br._frag_cache.clear()
    br._group_cache.clear()
    paged = r.load_for_block(single, TABLE)
    assert isinstance(paged, br.PagedResult)
    with pytest.raises(br.ResultUnreadable, match="LZO"):
        TableBlock(config=TABLE["config"], result=paged, tile_id="t1").render()


# --- filters pushed to the read keep exactly the rows pandas keeps -----------------------------

def test_a_mixed_number_list_keeps_every_matching_row(fake):
    """Review C1: [1, 2.5] against a float column kept only 1.0 (the set took the first value's type)."""
    from stratabi.core.binder import _filter
    table = pa.table({"x": pa.array([1.0, 2.5, 3.0])})
    t = {"type": "filter", "target": "x", "operation": "{}", "value": [1, 2.5]}
    expr = br.filter_expression([[t]], table.schema)
    kept = table.filter(expr).column("x").to_pylist() if expr is not None else [1.0, 2.5]
    assert kept == [1.0, 2.5]
    assert _filter(table.to_pandas(), t, {})["x"].tolist() == [1.0, 2.5]


COLUMN_TYPES = {
    "int8": pa.array([-128, -3, 0, 1, 2, 3, 127], pa.int8()),
    "uint8": pa.array([0, 1, 2, 3, 200, 255, 7], pa.uint8()),
    "int64": pa.array([-(2 ** 62), -1, 0, 1, 2, 3, 2 ** 62], pa.int64()),
    "int64_nulls": pa.array([None, -1, 0, 1, 2, None, 3], pa.int64()),
    "float32": pa.array([0.1, 0.5, 1.0, 2.5, 3.0, -1.5, 1e30], pa.float32()),
    "float64": pa.array([0.1, 0.5, 1.0, 2.5, 3.0, -1.5, None], pa.float64()),
    "text": pa.array(["a", "b", "c", "1", "2.5", "", None], pa.string()),
    "bool": pa.array([True, False, True, None, False, True, False], pa.bool_()),
    "ts": pa.array(pd.to_datetime(["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-04",
                                   "2025-01-05", "2025-01-06", "2025-01-07"]).values, pa.timestamp("us")),
}
VALUES = [0, 1, 2, -1, 2.5, 2.0, 0.1, -128, 255, 300, -129, 2 ** 63, 1e40, True, "a", "2.5",
          "2025-01-03", "2025-01-03 12:00", [1, 2.5], [0.1, 0.5], [1, 2], [2.0, 3], ["a", "c"],
          [True], [-1, 300], ["2025-01-02", "2025-01-04"], [0, 3], [1e40, 2]]
OPS = ["=", "<", "<=", ">", ">=", "{}", "[]", "()", "[)", "(]"]


@pytest.mark.parametrize("name", sorted(COLUMN_TYPES))
def test_pushed_down_filters_keep_the_rows_pandas_keeps(name):
    """Every operation a push-down accepts, on every column type, for numbers of every shape: the
    rows Arrow keeps are the rows the binder keeps from the whole frame. A filter Arrow could get
    wrong is not pushed (expression None), and then the binder alone decides."""
    from stratabi.core.binder import BindError, _filter
    def make():
        return pa.table({"c": COLUMN_TYPES[name], "i": pa.array(range(7))})
    table = make()
    frame_all = br.to_frame(make())        # to_frame releases its table's buffers: a table of its own
    checked = 0
    for op in OPS:
        for value in VALUES:
            t = {"type": "filter", "target": "c", "operation": op, "value": value}
            try:
                expected = sorted(_filter(frame_all, t, {})["i"].tolist())
            except (BindError, TypeError, ValueError):
                expected = None                 # pandas refuses: then nothing may be pushed either
            expr = br.filter_expression([[t]], table.schema)
            if expr is None:
                continue
            assert expected is not None, (name, op, value)
            got = sorted(br.to_frame(table.filter(expr))["i"].tolist())
            assert got == expected, (name, op, value, got, expected)
            checked += 1
    assert checked > 5



# --- review fixes: the manifest is checked against the parts, reservations, paging, reruns ---------

def rewrite_manifest(fake, **change):
    key = f"{FOLDER}/_manifest.json"
    doc = json.loads(fake.blobs[key])
    for name, fn in change.items():
        doc[name] = fn(doc[name])
    fake.put(key, json.dumps(doc).encode())


def test_a_manifest_that_understates_its_parts_is_refused_before_the_check(fake, monkeypatch):
    """Review S1: a manifest claiming 1 row per part passed the memory check, then the real parts ran
    the task out of memory. The footers are read first; their rows must be the manifest's."""
    put_prefix(fake, frame(20_000), parts=2)
    rewrite_manifest(fake, parts=lambda parts: [{**p, "rows": 1} for p in parts], rows=lambda _: 2)
    checked = []
    monkeypatch.setattr(br, "check_and_reserve", lambda *a, **k: checked.append(a) or pytest.fail("checked"))
    with pytest.raises(br.ResultRefused, match="holds 10,000 rows; the manifest says 1"):
        r.load_for_block(status(), LINE)
    assert not checked


def test_the_estimate_comes_from_the_footers_not_the_manifest(fake, monkeypatch):
    """A manifest claiming a narrower type of the same kind (int8 for int64) is read, but estimated from
    what the parts store; another kind (text for a number) is refused."""
    df = frame(30_000)
    df["n"] = np.arange(len(df), dtype="int64")
    put_prefix(fake, df, parts=2)
    rewrite_manifest(fake, schema=lambda cols: [{**c, "type": "int8"} if c["name"] == "n" else c for c in cols])
    seen = []
    real = br.check_and_reserve
    monkeypatch.setattr(br, "check_and_reserve", lambda est, *a: seen.append(est) or real(est, *a))
    got = r.load_for_block(status(), {"type": "plotly_resampler", "config": {"figure": {"data": [
        {"type": "scattergl", "mode": "lines", "x": "@ts", "y": "@n"}]}}})
    assert len(got) == 30_000 and seen[0].rows == 30_000
    assert seen[0].arrow_bytes >= 30_000 * 16                  # ts and n at 8 bytes each, not n at 1
    rewrite_manifest(fake, schema=lambda cols: [{**c, "type": "string"} if c["name"] == "value" else c
                                                for c in cols])
    with pytest.raises(br.ResultRefused, match="column 'value' of part .* is double; the manifest says string"):
        r.load_for_block(status(), LINE)


def test_a_paged_part_is_checked_when_its_footer_is_first_read(fake):
    put_prefix(fake, frame(12_000), parts=2, row_group_size=1_000)
    rewrite_manifest(fake, parts=lambda parts: [parts[0], {**parts[1], "rows": 5_000}],
                     rows=lambda _: 11_000)
    paged = r.load_for_block(status(), TABLE)
    assert isinstance(paged, br.PagedResult)
    assert len(paged.read_rows(0, 100)) == 100
    with pytest.raises(br.ResultRefused, match="holds 6,000 rows; the manifest says 5,000"):
        paged.read_rows(6_500, 6_600)


def ledger_entries():
    path = os.environ["STRATABI_RESULT_MEMORY_LEDGER"]
    return json.loads(open(path).read() or "[]") if os.path.exists(path) else []


@needs_ledger
def test_the_reservation_is_held_until_the_frame_exists(fake, monkeypatch):
    """Review S3: the reservation ended before pandas conversion, which is the load's peak."""
    put_prefix(fake, frame(20_000), parts=2)
    during = []
    real = br.to_frame
    monkeypatch.setattr(br, "to_frame", lambda table: during.append(len(ledger_entries())) or real(table))
    r.load_for_block(status(), LINE)
    assert during == [1] and ledger_entries() == []


@needs_ledger
def test_another_workers_reservation_is_counted(fake, monkeypatch):
    """Review S3: gunicorn's workers each saw the same free memory. Their reservations share a ledger;
    a reservation of a worker that is gone is dropped."""
    put_prefix(fake, frame(20_000), parts=2)
    gb = 1 << 30
    monkeypatch.setattr(br, "memory_status", lambda: (4 * gb, 1 * gb, "test"))
    other = {"pid": os.getppid(), "id": "other", "bytes": 3 * gb, "base": 1 * gb, "at": time.time()}
    with open(os.environ["STRATABI_RESULT_MEMORY_LEDGER"], "w") as fh:
        json.dump([other], fh)
    with pytest.raises(br.ResultTooLarge, match="free of 4.0 GB"):
        r.load_for_block(status(), LINE)
    with open(os.environ["STRATABI_RESULT_MEMORY_LEDGER"], "w") as fh:
        json.dump([{**other, "pid": 2 ** 22 + 12345}], fh)        # no such process: dropped
    assert len(r.load_for_block(status(), LINE)) == 20_000
    assert ledger_entries() == []


def test_concurrent_requests_for_one_row_group_decode_it_once(fake, monkeypatch):
    """Review S2: every viewer's request decoded the group again, at the same time."""
    import threading as th
    put_prefix(fake, frame(12_000), parts=1, row_group_size=4_000)
    paged = r.load_for_block(status(), TABLE)
    decodes = []
    real = br.check_and_reserve
    monkeypatch.setattr(br, "check_and_reserve",
                        lambda est, what="this result": decodes.append(what) or real(est, what))
    gate = th.Barrier(8)
    out = []

    def page():
        gate.wait()
        out.append(paged.read_rows(4_100, 4_200).num_rows)
    workers = [th.Thread(target=page) for _ in range(8)]
    [w.start() for w in workers]
    [w.join() for w in workers]
    assert out == [100] * 8 and decodes == ["this page of the table"]


def test_a_row_group_too_large_to_decode_is_streamed(fake, monkeypatch):
    """Review S2: one 20M-row group decoded whole per page ran the task out of memory. A group larger
    than STRATABI_TABLE_PAGE_GROUP_MB is read batch by batch, nothing kept past the page."""
    df = frame(200_000)
    put_prefix(fake, df, parts=1, row_group_size=200_000)
    monkeypatch.setenv("STRATABI_TABLE_PAGE_GROUP_MB", "1")
    monkeypatch.setattr(br, "_row_group", lambda *a, **k: pytest.fail("decoded whole"))
    paged = r.load_for_block(status(), TABLE)
    got = paged.read_rows(150_000, 150_100).to_pandas()
    pd.testing.assert_frame_equal(got, df[["ts", "value", "well"]].iloc[150_000:150_100].reset_index(drop=True))
    assert not br._group_cache


def test_a_rerun_writes_a_new_folder_and_each_row_reads_its_own(fake):
    """Review C2: reruns wrote the same part keys, so a reader holding the old manifest got new bytes.
    Each execution has its own folder; a manifest's parts never change."""
    first, second = frame(5_000, seed=1), frame(7_000, seed=2)
    put_prefix(fake, first, parts=2)
    rerun = "f" * 32
    put_prefix(fake, second, parts=3, stem=f"{STEM}/{rerun}")
    a = r.load_for_block(status(), LINE)
    b = r.load_for_block(status(execution_id=rerun, result_manifest_key=f"{STEM}/{rerun}/_manifest.json"), LINE)
    pd.testing.assert_frame_equal(a.reset_index(drop=True), first[["ts", "value"]])
    pd.testing.assert_frame_equal(b.reset_index(drop=True), second[["ts", "value"]])
    with pytest.raises(br.ResultRefused, match="execution_id"):
        r.load_for_block(status(execution_id=None), LINE)


def test_a_replaced_object_of_the_same_size_never_serves_cached_rows(fake):
    """Review C2: the page caches were keyed on size; a cache tile's object replaced by another of the
    same size kept serving the old rows. They key on the object's ETag."""
    def blob(seed):
        rng = np.random.default_rng(seed)
        t = pa.table({"a": pa.array(rng.integers(0, 10 ** 9, 6_000)), "b": pa.array(rng.random(6_000))})
        buf = io.BytesIO()
        pq.write_table(t, buf, row_group_size=1_000, compression="none", write_statistics=False)
        return buf.getvalue(), t
    (old, t_old), (new, t_new) = blob(1), blob(2)
    assert len(old) == len(new) and old != new
    block = {"type": "table", "config": {"max_rows": 1000}}
    uri = f"s3://{BUCKET}/runtime/cache/table.parquet"
    fake.put("runtime/cache/table.parquet", old)
    first = r._load_kwargs(block)
    paged = s3l.load_result_from_s3(uri, **first)
    assert paged.read_rows(0, 5).column("a").to_pylist() == t_old.column("a").to_pylist()[:5]
    fake.put("runtime/cache/table.parquet", new)
    paged = s3l.load_result_from_s3(uri, **first)
    assert paged.read_rows(0, 5).column("a").to_pylist() == t_new.column("a").to_pylist()[:5]


def test_a_spill_left_half_written_is_pruned_by_age(tmp_path, monkeypatch):
    from stratabi.core import large_data
    monkeypatch.setenv("STRATABI_RESAMPLE_DIR", str(tmp_path))
    stale, fresh = tmp_path / ".old.tmp", tmp_path / ".new.tmp"
    stale.mkdir()
    fresh.mkdir()
    (stale / "x0.npy").write_bytes(b"x" * 10)
    os.utime(stale, (time.time() - 7200, time.time() - 7200))
    large_data.prune()
    assert not stale.exists() and fresh.exists()



# --- a result the module cut: shown, never silent ----------------------------------------------

KIT_FOOTER = {"strata.connector": "postgresql_connector", "strata.rows": "", "strata.truncated": "true",
              "strata.truncated_reason": "max_rows"}
CUT_TEXT = "Showing the first {n:,} rows: postgresql_connector cut the result at its row limit (max_rows)."


def kit_parquet(df, row_group_size=10_000, cut=True):
    """Parquet the way a connector module writes it: its marker in the footer's key-value metadata (the module
    calls ParquetWriter.add_key_value_metadata, pyarrow 17+; with this image's pyarrow 15 the schema's
    metadata lands in the same footer map)."""
    table = pa.Table.from_pandas(df, preserve_index=False)
    marker = {**KIT_FOOTER, "strata.rows": str(len(df)), "strata.truncated": "true" if cut else "false"}
    table = table.replace_schema_metadata({**(table.schema.metadata or {}), **{k.encode(): v.encode()
                                                                                 for k, v in marker.items()}})
    buf = io.BytesIO()
    pq.write_table(table, buf, row_group_size=row_group_size, compression="snappy")
    meta = pq.ParquetFile(io.BytesIO(buf.getvalue())).metadata.metadata
    assert meta[b"strata.truncated"] == marker["strata.truncated"].encode()    # in the footer's key-value map
    return buf.getvalue()


def test_a_cut_prefix_result_says_so_on_the_frame_and_the_paged_table(fake):
    df = frame(30_000)
    put_prefix(fake, df, parts=3, manifest_extra={"truncated": True, "truncated_reason": "max_rows",
                                                  "source": "postgresql_connector"})
    got = r.load_for_block(status(), LINE)
    assert len(got) == 30_000 and br.cut_of(got).text() == CUT_TEXT.format(n=30_000)
    paged = r.load_for_block(status(), TABLE)
    assert isinstance(paged, br.PagedResult) and br.cut_of(paged).text() == CUT_TEXT.format(n=30_000)
    put_prefix(fake, df, parts=3)                                     # not cut: no notice
    assert br.cut_of(r.load_for_block(status(), LINE)) is None


@pytest.mark.parametrize("path", ["ranged", "dataset", "paged", "whole"])
def test_a_cut_single_object_says_so_on_every_read_path(fake, monkeypatch, path):
    """A connector module marks a single Parquet object in its footer (strata.truncated ...)."""
    df = frame(12_000)
    fake.put(KEY, kit_parquet(df, 1_000))
    single = {**status(), "result_layout": None}
    if path == "dataset":
        monkeypatch.setattr(br, "big_result_bytes", lambda: 1024)
    block = {"ranged": LINE, "dataset": LINE, "paged": TABLE, "whole": None}[path]
    got = r.load_for_block(single, block)
    if path == "paged":
        assert isinstance(got, br.PagedResult)
    assert br.cut_of(got).text() == CUT_TEXT.format(n=12_000), path
    fake.put(KEY, kit_parquet(df, 1_000, cut=False))
    br._frag_cache.clear()
    assert br.cut_of(r.load_for_block(single, block)) is None


def test_an_objects_s3_metadata_is_read_as_a_fallback(fake):
    """An object written in one PUT may carry x-amz-meta-strata-truncated (a CSV has no footer)."""
    key = KEY.replace(".parquet", ".csv")
    fake.put(key, frame(500).to_csv(index=False).encode(), metadata={"strata-truncated": "true", "strata-rows": "500"})
    got = r.load_for_block({**status(), "result_layout": None, "result_s3_key": key, "result_format": "csv"}, None)
    assert len(got) == 500 and br.cut_of(got).text() == "Showing the first 500 rows: the module cut the result."


def test_a_cut_csv_says_so_from_its_status_row(fake):
    """A streamed CSV carries no mark at all (no footer, and a multipart upload has no user metadata):
    its status row, with the reason, is the one the tile shows."""
    key = KEY.replace(".parquet", ".csv")
    fake.put(key, frame(500).to_csv(index=False).encode())
    row_ = {**status(), "result_layout": None, "result_s3_key": key, "result_format": "csv", "truncated": True,
            "rows": 500, "truncated_reason": "max_bytes", "module_id": "postgresql_connector"}
    got = r.load_for_block(row_, None)
    assert len(got) == 500 and br.cut_of(got).text() == (
        "Showing the first 500 rows: postgresql_connector cut the result at its size limit (max_bytes).")
    assert br.cut_of(r.load_for_block({**row_, "truncated": False}, None)) is None


def test_the_status_row_marks_a_result_whose_file_does_not(fake):
    """A row the module reported as cut (async: the status writer keeps "truncated"; sync: core keeps the
    answer's) marks the result even when the file carries no marker; with both, they combine."""
    df = frame(8_000)
    fake.put(KEY, parquet(df))
    row_ = {**status(), "result_layout": None, "truncated": True, "rows": 8_000, "module_id": "pg",
            "message": "Showing the first 8,000 rows: this connector keeps at most 8,000."}
    got = r.load_for_block(row_, LINE)
    assert br.cut_of(got) == br.Cut(rows=8_000, source="pg", message=row_["message"])
    fake.put(KEY, kit_parquet(df))
    got = r.load_for_block(row_, LINE)
    assert br.cut_of(got) == br.Cut(rows=8_000, reason="max_rows", source="postgresql_connector",
                                    message=row_["message"])
