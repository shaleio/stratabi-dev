"""Result layouts (module Lambda contract, docs/result-layouts.md): the rules core applies without reading a
byte of data - which layout a row names, where a prefix result may be, what a manifest must say, what the
status writer and the sync runner keep, what a chart's filters let the loader skip, when a table pages, the
memory estimate and the refusal, and the download of a result in parts. No AWS, no pyarrow: run with pytest.
The reading itself (pyarrow, pandas) is tests/test_big_results.py, in the app image."""
import io
import json
import os
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import pytest  # noqa: E402

import stratabi.core.runner as r  # noqa: E402
from stratabi.core import big_results as br  # noqa: E402
from stratabi.core import projection, status_store  # noqa: E402
from test_lambda_deadline import World, sync_tile  # noqa: E402
from test_status_writer_executions import _fake_boto3, _load  # noqa: E402

RUN = "a" * 64
KEY = f"runtime/results/dash=0123456789abcdef/session=s1/tile=t1/run={RUN}/result.parquet"
STEM = KEY[:-len(".parquet")]
EXEC = "e" * 32
FOLDER = f"{STEM}/{EXEC}"          # each execution writes its own folder
MANIFEST = f"{FOLDER}/_manifest.json"


@pytest.fixture(autouse=True)
def system_bucket(monkeypatch):
    monkeypatch.setenv("STRATABI_SYSTEM_BUCKET", "sys")
    monkeypatch.delenv("STRATABI_RESULT_PREFIX", raising=False)
    for name in ("STRATABI_RESULT_MEMORY_MB", "STRATABI_RESULT_MEMORY_CHECK", "STRATABI_RESULT_MEMORY_RESERVE_MB",
                 "STRATABI_RESULT_MEMORY_FACTOR", "STRATABI_TABLE_MAX_ROWS"):
        monkeypatch.delenv(name, raising=False)


def row(**extra):
    return {"run_id": RUN, "execution_id": EXEC, "result_s3_key": KEY, "system_bucket": "sys",
            "result_kind": "dataframe", "result_layout": "prefix", **extra}


def manifest(parts=2, rows_each=10, size_each=100, **extra):
    entries = [{"key": f"{FOLDER}/part-{i:05d}.parquet", "rows": rows_each, "bytes": size_each} for i in range(parts)]
    return {"layout_version": 1, "format": "parquet", "rows": parts * rows_each, "bytes": parts * size_each,
            "parts": entries, "schema": [{"name": "ts", "type": "timestamp[us]"}, {"name": "v", "type": "double"}],
            "source": "postgresql_connector", **extra}


# --- which layout, and where ---------------------------------------------------------------------------
def test_the_layout_is_single_unless_the_row_says_prefix():
    assert br.layout_of({}) == "single" and br.layout_of({"result_layout": ""}) == "single"
    assert br.layout_of({"result_layout": " PREFIX "}) == "prefix"
    with pytest.raises(br.ResultRefused, match="result_layout 'zip'"):
        br.layout_of({"result_layout": "zip"})


@pytest.mark.parametrize("key,ok", [
    ("runtime/results/x/part-00000.parquet", True), ("a/../b", False), ("a//b", False), ("/a/b", False),
    ("a/./b", False), ("a\\b", False), ("a/b\n", False), ("", False), (None, False), ("x" * 1025, False)])
def test_safe_keys(key, ok):
    assert br.safe_key(key) is ok


def test_a_prefix_result_is_in_the_runs_own_folder_and_bucket():
    assert br.run_stem(row()) == ("sys", STEM)
    with pytest.raises(br.ResultRefused, match="outside StrataBI's results prefix"):
        br.run_stem(row(result_s3_key="analyst/dashboards/result.parquet"))
    with pytest.raises(br.ResultRefused, match="own result folder"):
        br.run_stem(row(run_id="b" * 64))
    with pytest.raises(br.ResultRefused, match="bucket other than"):
        br.run_stem(row(system_bucket="elsewhere"))
    with pytest.raises(br.ResultRefused, match="no usable result_s3_key"):
        br.run_stem(row(result_s3_key=KEY.replace("run=", "../run=")))


# --- the manifest ----------------------------------------------------------------------------------------
def test_a_whole_manifest_is_read():
    m = br.parse_manifest(manifest(), FOLDER, MANIFEST)
    assert m.rows == 20 and m.size == 200 and [p.key for p in m.parts][1].endswith("part-00001.parquet")
    assert m.names == ["ts", "v"] and m.source == "postgresql_connector"
    empty = br.parse_manifest(manifest(parts=0), FOLDER, MANIFEST)
    assert empty.rows == 0 and empty.parts == ()


@pytest.mark.parametrize("change,error,text", [
    ({"layout_version": 2}, br.ResultRefused, "layout_version"),
    ({"layout_version": True}, br.ResultRefused, "layout_version"),
    ({"format": "csv"}, br.ResultRefused, "format"),
    ({"rows": 21}, br.ResultNotFinished, "add up"),
    ({"bytes": 1}, br.ResultNotFinished, "add up"),
    ({"rows": None}, br.ResultNotFinished, "no rows, bytes or parts"),
    ({"schema": []}, br.ResultNotFinished, "no schema"),
    ({"schema": [{"name": "a", "type": "int64"}, {"name": "a", "type": "double"}]}, br.ResultRefused, "repeats"),
])
def test_a_manifest_core_will_not_read(change, error, text):
    with pytest.raises(error, match=text):
        br.parse_manifest({**manifest(), **change}, FOLDER, MANIFEST)


@pytest.mark.parametrize("key", [
    f"runtime/results/dash=0123456789abcdef/session=s1/tile=t1/run={'b' * 64}/result/part-00000.parquet",
    f"{FOLDER}/../result/part-00000.parquet", f"{FOLDER}/deeper/part-00000.parquet", f"{FOLDER}/part-00000.json",
    f"{FOLDER}x/part-00000.parquet", "analyst/dashboards/default.json", f"{FOLDER}/part 0\x00.parquet"])
def test_a_part_outside_the_runs_folder_is_refused(key):
    doc = manifest()
    doc["parts"][0]["key"] = key
    with pytest.raises(br.ResultRefused, match="not a .parquet object directly"):
        br.parse_manifest(doc, FOLDER, MANIFEST)


def test_a_part_listed_twice_or_too_many_parts_is_refused():
    doc = manifest()
    doc["parts"][1]["key"] = doc["parts"][0]["key"]
    with pytest.raises(br.ResultRefused, match="twice"):
        br.parse_manifest(doc, FOLDER, MANIFEST)
    with pytest.raises(br.ResultRefused, match="10,001 parts"):
        br.parse_manifest(manifest(parts=br.MAX_PARTS + 1), FOLDER, MANIFEST)


class Missing(Exception):
    response = {"Error": {"Code": "NoSuchKey"}}


class Objects:
    def __init__(self, objects):
        self.objects, self.gets = dict(objects), []

    def get_object(self, Bucket, Key, **_):
        self.gets.append(Key)
        if Key not in self.objects:
            raise Missing()
        body = self.objects[Key]
        return {"Body": io.BytesIO(body), "ContentLength": len(body)}

    def generate_presigned_url(self, op, Params, ExpiresIn):
        return f"https://signed.example/{Params['Bucket']}/{Params['Key']}"


def test_the_manifest_is_read_by_its_one_key_and_never_listed():
    client = Objects({MANIFEST: json.dumps(manifest()).encode()})
    assert br.read_manifest(client, "sys", FOLDER, MANIFEST).rows == 20
    assert br.read_manifest(client, "sys", FOLDER, None).rows == 20       # the key is optional
    assert client.gets == [MANIFEST, MANIFEST] and not hasattr(client, "list_objects_v2")
    with pytest.raises(br.ResultRefused, match="result_manifest_key must be"):
        br.read_manifest(client, "sys", FOLDER, f"{FOLDER}/other.json")
    with pytest.raises(br.ResultNotFinished, match="missing or not readable"):
        br.read_manifest(Objects({}), "sys", FOLDER)
    with pytest.raises(br.ResultNotFinished, match="not valid JSON"):
        br.read_manifest(Objects({MANIFEST: b"{"}), "sys", FOLDER)
    with pytest.raises(br.ResultRefused, match=r"at most 16,777,216"):
        br.read_manifest(Objects({MANIFEST: b" " * (br.MAX_MANIFEST_BYTES + 1)}), "sys", FOLDER)


# --- the status writer and the sync runner keep the layout ---------------------------------------------------
@pytest.fixture()
def writer():
    return _load("status_writer_layout", ("infra", "lambda", "status_writer", "status_writer.py"),
                 {"boto3": _fake_boto3()})


def test_the_status_writer_stores_the_layout_a_module_reports(writer):
    item = writer._build_item({"status_context": {"runtime_tile_key": "k", "run_id": RUN, "result_s3_key": KEY},
                               "status": "SUCCEEDED", "result_layout": " Prefix", "result_manifest_key": MANIFEST})
    assert item["result_layout"] == "prefix" and item["result_manifest_key"] == MANIFEST
    item = writer._build_item({"runtime_tile_key": "k", "run_id": RUN, "status": "SUCCEEDED",
                               "result_layout": ["prefix"], "result_manifest_key": 7})
    assert "result_layout" not in item and "result_manifest_key" not in item
    item = writer._build_item({"runtime_tile_key": "k", "run_id": RUN, "status": "SUCCEEDED"})
    assert "result_layout" not in item


def test_a_sync_answer_keeps_its_layout_in_the_row_the_result_loads_from(monkeypatch):
    world = World(monkeypatch)
    seen = []
    monkeypatch.setattr(r, "load_result_from_status", lambda status, **kw: seen.append((status, kw)) or "rows")
    world.answer = {"status": "SUCCEEDED", "message": "ok", "result_layout": "PREFIX",
                    "result_manifest_key": "runtime/results/x/result/_manifest.json"}
    assert world.run(sync_tile()) == "rows"
    stored = world.table.only()
    assert stored["result_layout"] == "prefix" and stored["result_manifest_key"].endswith("/_manifest.json")
    assert seen[0][0]["result_layout"] == "prefix"
    assert seen[0][1] == {"columns": None, "page_rows": 100_000}            # a table: pages past max_rows


def test_big_result_failures_reach_the_tile_as_their_own_message(monkeypatch):
    def too_large(status, **kw):
        raise br.ResultTooLarge("Too large to load: this result needs about 9.0 GB of memory to show (...)")
    monkeypatch.setattr(r, "load_result_from_status", too_large)
    out = r._handle_status_result({"status": "SUCCEEDED", "run_id": RUN}, {"type": "table", "config": {}})
    assert out == {"status": "FAILED", "message": "Too large to load: this result needs about 9.0 GB of memory "
                                                  "to show (...)"}


def test_the_normalized_status_row_carries_the_layout():
    item = status_store._normalize_status_item({"result_layout": "prefix", "result_manifest_key": MANIFEST,
                                                "system_bucket": "sys"})
    assert (item["result_layout"], item["result_manifest_key"], item["system_bucket"]) == ("prefix", MANIFEST, "sys")


# --- what a block lets the loader skip ------------------------------------------------------------------------
def chart(*traces, **figure):
    return {"type": "plotly", "config": {"figure": {"data": list(traces), **figure}}}


F90 = {"type": "filter", "target": "flow", "operation": ">=", "value": 90}


def test_chart_filters_for_the_loader():
    a = {"x": "@ts", "y": "@v", "transforms": [F90]}
    b = {"x": "@ts", "y": "@flow", "transforms": [{"type": "sort", "target": "ts"}, F90,
                                                   {"type": "aggregate", "groups": "ts"}, {**F90, "value": 1}]}
    got = projection.figure_filters(chart(a, b))
    assert [[f["value"] for f in fs] for fs in got] == [[90], [90]]
    assert got[1][0]["attrs"] == {"x": "ts", "y": "flow"}
    assert projection.figure_filters(chart(a, {"x": "@ts", "y": "@v"})) is None          # one trace draws every row
    assert projection.figure_filters(chart(a, layout={"title": {"text": "@v[0]"}})) is None
    assert projection.figure_filters(chart({"x": "@ts", "transforms": [{"type": "aggregate"}, F90]})) is None
    assert projection.figure_filters({"type": "table", "config": {}}) is None
    assert projection.figure_filters(chart({**a, "transforms": [{**F90, "enabled": False}]})) is None


def test_a_table_pages_past_its_max_rows():
    assert projection.table_page_rows({"type": "table", "config": {}}) == 100_000
    assert projection.table_page_rows({"type": "table", "config": {"max_rows": 500}}) == 500
    assert projection.table_page_rows({"type": "table", "config": {"max_rows": 0}}) is None
    assert projection.table_page_rows({"type": "plotly", "config": {}}) is None
    assert r._load_kwargs({"type": "table", "config": {"max_rows": 10}}) == {"columns": None, "page_rows": 10}
    assert r._load_kwargs(chart({"x": "@ts", "y": "@v"})) == {"columns": ["ts", "v"]}


def test_an_external_block_downsamples_only_what_it_declares():
    ext = {"module_id": "uplot_blocks", "block": "timeseries"}
    block = {"type": "raw_html", "config": {"extension": ext, "downsample": {"x": "date", "y": ["oil", "date", "oil"]}}}
    assert projection.downsample_spec(block) == {"x": "date", "y": ["oil", "date"], "max_points": 20_000}
    assert projection.columns_for_block(block) == ["date", "oil"]
    assert projection.columns_for_block({"type": "raw_html", "config": {"extension": ext}}) is None
    assert projection.downsample_spec({"config": {"downsample": {"x": "d", "y": [], "max_points": 5}}}) is None
    assert projection.downsample_spec({"config": {"downsample": {"x": "d", "y": "v", "max_points": 5}}})["max_points"] == 100


# --- the memory estimate and the refusal --------------------------------------------------------------------
def test_the_estimate_counts_arrow_and_pandas():
    est = br.estimate(10_000_000, [("ts", "timestamp[us]", None, False), ("v", "double", None, False)])
    assert est.arrow_bytes == 160_000_000 and est.pandas_bytes == 160_000_000
    assert est.peak_bytes == 320_000_000 + (16 << 20)
    text = br.estimate(1_000_000, [("well", "string", 10.0, False)])
    low = br.estimate(1_000_000, [("well", "string", 10.0, True)])
    assert text.pandas_bytes > 60_000_000 > low.pandas_bytes            # repeated values share one object
    assert br.column_cost("int32", 100) == (400, 800)                     # pandas: float64 once a value is missing


def test_a_load_that_does_not_fit_is_refused_with_what_it_needs(monkeypatch):
    monkeypatch.setattr(br, "memory_status", lambda: (4 << 30, 3 << 30, "test"))
    est = br.estimate(50_000_000, [("ts", "timestamp[us]", None, False), ("v", "double", None, False)])
    reason = br.refusal(est)
    assert reason.startswith("Too large to load: this result needs about 1.5 GB of memory to show (50,000,000 rows x 2 "
                             "columns), and this StrataBI task has about 768 MB free of 4.0 GB.")
    assert "docs/result-layouts.md" in reason
    assert br.refusal(br.estimate(1_000_000, [("v", "double", None, False)])) is None
    monkeypatch.setenv("STRATABI_RESULT_MEMORY_CHECK", "0")
    assert br.refusal(est) is None


def test_a_deployment_cap_applies_even_with_memory_to_spare(monkeypatch):
    monkeypatch.setattr(br, "memory_status", lambda: (64 << 30, 0, "test"))
    monkeypatch.setenv("STRATABI_RESULT_MEMORY_MB", "100")
    assert "STRATABI_RESULT_MEMORY_MB = 100" in br.refusal(br.estimate(10_000_000, [("v", "double", None, False)]))


def test_loads_at_the_same_time_each_count_against_the_free_memory(monkeypatch):
    monkeypatch.setattr(br, "memory_status", lambda: (4 << 30, 0, "test"))
    est = br.Estimate(rows=1, columns=1, arrow_bytes=0, pandas_bytes=0, peak_bytes=2 << 30)
    with br.check_and_reserve(est):
        with pytest.raises(br.ResultTooLarge):
            with br.check_and_reserve(est):
                pass
    with br.check_and_reserve(est):          # released again
        pass
    assert br._reserved == 0


def test_the_task_memory_comes_from_its_cgroup(monkeypatch, tmp_path):
    files = {"/sys/fs/cgroup/memory.max": "2147483648\n", "/sys/fs/cgroup/memory.current": "1073741824\n",
             "/sys/fs/cgroup/memory.stat": "anon 1\ninactive_file 268435456\n"}
    real_open = open

    def fake_open(path, *a, **k):
        if path in files:
            return io.StringIO(files[path])
        if str(path).startswith("/sys/fs/cgroup"):
            raise OSError(path)
        return real_open(path, *a, **k)
    monkeypatch.setattr("builtins.open", fake_open)
    assert br.memory_status() == (2 << 30, (1 << 30) - (256 << 20), "cgroup v2")
    files["/sys/fs/cgroup/cpu.max"] = "50000 100000\n"
    assert br.effective_cpus() == 0.5


# --- downloads of a result in parts ---------------------------------------------------------------------------
def test_a_prefix_result_downloads_part_by_part_straight_from_s3(monkeypatch):
    import stratabi.pages.dashboard as d
    client = Objects({MANIFEST: json.dumps(manifest(parts=3)).encode()})
    monkeypatch.setattr(d, "s3", client)
    links = d.presign_prefix_result(row())
    assert links["rows"] == 30 and links["more"] == 0 and len(links["parts"]) == 3
    assert links["manifest"].endswith(MANIFEST) and links["parts"][2]["url"].endswith("part-00002.parquet")
    assert client.gets == [MANIFEST]                                      # the parts themselves are never read
    panel = d.prefix_download_panel(links, "Download")
    assert "30 rows in 3 Parquet parts" in panel.children[0].children
    del client.objects[MANIFEST]
    assert d.presign_prefix_result(row()).startswith("Result not finished:")
    refused = Objects({MANIFEST: json.dumps({**manifest(), "parts": [{"key": "analyst/x.parquet", "rows": 20,
                                                                      "bytes": 200}]}).encode()})
    monkeypatch.setattr(d, "s3", refused)
    assert d.presign_prefix_result(row()).startswith("Result refused:")


def test_the_download_dialog_picks_the_layout(monkeypatch):
    import stratabi.pages.dashboard as d
    monkeypatch.setattr(status_store, "_latest_status_for_tile", lambda **k: {**row(), "status": "SUCCEEDED"})
    monkeypatch.setattr(d, "presign_prefix_result", lambda status: {"layout": "prefix"})
    monkeypatch.setattr(d, "presign_artifact_url", lambda status, filename=None: "https://one-object")
    tile = {"id": "t1", "exec": {"type": "lambda", "module_id": "m", "lambda_index": 0}}
    assert d.get_tile_artifact_presigned_url(tile, "k", "s1") == {"layout": "prefix"}
    monkeypatch.setattr(status_store, "_latest_status_for_tile", lambda **k: {**row(result_layout=""),
                                                                               "status": "SUCCEEDED"})
    assert d.get_tile_artifact_presigned_url(tile, "k", "s1") == "https://one-object"


def test_a_cached_sync_result_too_large_fails_but_an_expired_manifest_runs_again(monkeypatch):
    world = World(monkeypatch)
    assert world.run(sync_tile()).startswith("result of")
    assert len(world.calls) == 1

    def expired(status, **kw):
        raise br.ResultNotFinished("Result not finished: ... _manifest.json is missing or not readable.")
    monkeypatch.setattr(r, "load_result_from_status", expired)
    out = world.run(sync_tile())                       # the cache missed, so the Lambda ran again (and its
    assert len(world.calls) == 2                       # new result, in this test, failed to load the same way)
    assert out["status"] == "FAILED" and out["message"].startswith("Result not finished:")

    def too_large(status, **kw):
        raise br.ResultTooLarge("Too large to load: this result needs about 9 GB ...")
    monkeypatch.setattr(r, "load_result_from_status", too_large)
    out = world.run(sync_tile())
    assert out == {"status": "FAILED", "message": "Too large to load: this result needs about 9 GB ..."}
    assert len(world.calls) == 2                       # answered from the cached row: no new call


# ---------------------------------------------- exec.result_layout and the settings (env) --
def _lambda_dashboard(**exec_extra):
    return {"name": "Big", "layout": [
        {"id": "big", "position": {"row": 0, "order": 0, "width": 12},
         "exec": {"type": "lambda", "module_id": "postgresql_connector", "lambda_index": 0, **exec_extra},
         "block": {"type": "table", "config": {}}}]}


def test_a_lambda_tile_may_ask_for_a_layout():
    from stratabi.core import ai_helpers as ai
    for layout in ("single", "prefix"):
        ok, err = ai.validate_dashboard(_lambda_dashboard(result_layout=layout))
        assert ok, err
    ok, err = ai.validate_dashboard(_lambda_dashboard(result_layout="parts"))
    assert not ok and "result_layout" in err


def test_the_layout_request_reaches_the_module_in_the_tile(monkeypatch):
    world = World(monkeypatch)
    world.run(sync_tile(result_layout="prefix"))
    event, _ = world.calls[-1]
    assert event["tile"]["exec"]["result_layout"] == "prefix"


def test_the_big_result_settings_are_environment_variables(monkeypatch):
    """This edition has no admin console: the big-result settings are environment variables (.env)."""
    for key in ("STRATABI_RESULT_MEMORY_CHECK", "STRATABI_TABLE_MAX_ROWS", "STRATABI_BIG_RESULT_MB"):
        monkeypatch.delenv(key, raising=False)
    assert br.memory_check_enabled()
    monkeypatch.setenv("STRATABI_RESULT_MEMORY_CHECK", "0")
    monkeypatch.setenv("STRATABI_TABLE_MAX_ROWS", "5000")
    monkeypatch.setenv("STRATABI_BIG_RESULT_MB", "32")
    assert not br.memory_check_enabled()
    assert projection.table_page_rows({"type": "table", "config": {}}) == 5000
    assert br.big_result_bytes() == 32 << 20


def test_the_peak_factor_has_a_floor(monkeypatch):
    monkeypatch.delenv("STRATABI_RESULT_MEMORY_FACTOR", raising=False)
    assert br.peak_factor() == 1.0
    monkeypatch.setenv("STRATABI_RESULT_MEMORY_FACTOR", "0.2")
    assert br.peak_factor() == br.MIN_PEAK_FACTOR == 0.75


# ------------------------------------------------------ a codec the task cannot read --
@pytest.mark.parametrize("text, codec", [
    ("While LZO compression is supported by the Parquet format in general, it is currently not supported "
     "by the C++ implementation.", "LZO"),                                  # pyarrow 15, any build
    ("Support for codec 'zstd' not built", "ZSTD"),                         # a build without the codec
    ("NotImplemented: Support for codec 'lz4_raw' not built", "LZ4_RAW"),
])
def test_a_codec_pyarrow_cannot_decode_names_itself(text, codec):
    err = br.unreadable(OSError(text))
    assert isinstance(err, br.ResultUnreadable) and isinstance(err, br.BigResultError)
    msg = str(err)
    assert msg.startswith(f"Result unreadable: the result is compressed with {codec},")
    assert "Snappy, ZSTD, LZ4, gzip or Brotli" in msg


def test_other_errors_keep_their_own_message():
    assert br.unreadable(OSError("NoSuchKey: the key does not exist")) is None
    assert br.unreadable(br.ResultTooLarge("Too large to load: ...")) is None
    with pytest.raises(KeyError):
        br.readable(lambda: {}["x"])
    with pytest.raises(br.ResultUnreadable, match="LZO"):
        br.readable(lambda: (_ for _ in ()).throw(OSError(
            "While LZO compression is supported by the Parquet format in general, it is not supported")))


# ------------------------------------------------------- review fixes: folders, ledger, downloads --
def test_each_execution_reads_its_own_folder():
    assert br.execution_folder(row()) == ("sys", FOLDER)
    assert br.execution_folder(row(execution_id="f" * 32)) == ("sys", f"{STEM}/{'f' * 32}")
    for bad in (None, "", "E" * 32, "e" * 31, "../" + "e" * 29, "e" * 33):
        with pytest.raises(br.ResultRefused, match="execution_id"):
            br.execution_folder(row(execution_id=bad))
    with pytest.raises(br.ResultRefused, match="result_manifest_key must be"):
        br.read_manifest(Objects({}), "sys", FOLDER, f"{STEM}/_manifest.json")   # the old, shared key


def test_the_key_segments_must_be_the_rows_own():
    full = row(dashboard_key_hash="0123456789abcdef", runtime_session_id="s1", tile_id="t1")
    assert br.run_stem(full) == ("sys", STEM)
    for field, value in (("dashboard_key_hash", "ffffffffffffffff"), ("runtime_session_id", "s2"),
                         ("tile_id", "t10"), ("run_id", "b" * 64)):
        with pytest.raises(br.ResultRefused, match="own result folder"):
            br.run_stem({**full, field: value})
    with pytest.raises(br.ResultRefused, match="not a run's result key"):
        br.run_stem(row(result_s3_key=f"runtime/results/dash=x/run={RUN}/result.parquet"))
    with pytest.raises(br.ResultRefused, match="not a run's result key"):
        br.run_stem(row(result_s3_key=f"runtime/results/dash=x/session=s/tile=t/extra=1/run={RUN}/result.parquet"))


def test_a_reservation_is_counted_once_however_far_its_load_has_got():
    """The ledger counts each load from the usage when it reserved up to that plus its estimate, so the
    memory it has already allocated (in `used` now) is not counted again."""
    gb = 1 << 30
    entries = [{"pid": 1, "bytes": 2 * gb, "base": 1 * gb}]
    assert br._committed(entries, 1 * gb) == 2 * gb           # nothing allocated yet: all of it to come
    assert br._committed(entries, 2 * gb) == 1 * gb           # half allocated: half to come
    assert br._committed(entries, 4 * gb) == 0                # more than estimated already in use
    entries.append({"pid": 2, "bytes": 1 * gb, "base": 2 * gb})
    assert br._committed(entries, 2 * gb) == 2 * gb           # from the earliest base: 1 + 3 - 2
    assert br._committed([], 3 * gb) == 0


def test_a_part_name_cannot_break_the_download_header():
    import stratabi.pages.dashboard as d
    assert d.attachment_disposition("part-00000.parquet") == (
        'attachment; filename="part-00000.parquet"; filename*=UTF-8\'\'part-00000.parquet')
    evil = 'p"; filename="x.exe\r\nSet-Cookie: a=b.parquet'
    header = d.attachment_disposition(evil)
    plain = header.split('filename="', 1)[1].split('"', 1)[0]
    assert set(plain) <= set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
    assert "\r" not in header and "\n" not in header and header.count('"') == 2


# ------------------------------------------------------- a result the module cut (truncated) --
class Framed:
    """Stands in for a DataFrame: what mark_cut needs is its attrs dict."""
    def __init__(self):
        self.attrs = {}


def test_a_cut_says_how_many_rows_who_cut_and_why():
    cut = br.Cut(rows=50_000, reason="max_rows", source="postgresql_connector")
    assert cut.text() == ("Showing the first 50,000 rows: postgresql_connector cut the result at its row "
                          "limit (max_rows).")
    assert br.Cut(rows=12, reason="type").text() == (
        "Showing the first 12 rows: the module cut the result where a later value did not fit its column's "
        "type (type).")
    assert br.Cut(rows=3, reason="quota").text() == "Showing the first 3 rows: the module cut the result (quota)."
    assert br.Cut().text() == "Showing part of the result: the module cut it."


def test_the_manifest_footer_object_and_status_markers_are_read():
    m = br.parse_manifest(manifest(truncated=True, truncated_reason="max_rows"), FOLDER, MANIFEST)
    assert m.cut == br.Cut(rows=20, reason="max_rows", source="postgresql_connector")
    assert br.parse_manifest(manifest(truncated=False, truncated_reason=""), FOLDER, MANIFEST).cut is None
    assert br.parse_manifest(manifest(), FOLDER, MANIFEST).cut is None
    footer = {b"ARROW:schema": b"...", b"strata.connector": b"postgresql_connector", b"strata.rows": b"50000",
              b"strata.truncated": b"true", b"strata.truncated_reason": b"max_rows"}
    assert br.cut_from_metadata(footer) == br.Cut(rows=50_000, reason="max_rows", source="postgresql_connector")
    assert br.cut_from_metadata({**footer, b"strata.truncated": b"false"}) is None
    assert br.cut_from_metadata({"strata-truncated": "true", "strata-rows": "7"}) == br.Cut(rows=7)  # S3 metadata
    assert br.cut_from_metadata(None) is None and br.cut_from_metadata({}) is None
    from decimal import Decimal
    row_ = {"truncated": True, "rows": Decimal(50000), "module_id": "pg",
            "message": "Showing the first 50,000 rows: this connector keeps at most 50,000."}
    assert br.cut_from_status(row_) == br.Cut(rows=50_000, source="pg", message=row_["message"])
    assert br.cut_from_status({"truncated": "true"}) == br.Cut()
    assert br.cut_from_status({"truncated": False, "rows": 5}) is None and br.cut_from_status(None) is None
    odd = br.cut_from_metadata({b"strata.truncated": b"true", b"strata.truncated_reason": b"<b>x</b>\x00\n" + b"y" * 99})
    assert "\x00" not in odd.reason and "\n" not in odd.reason and len(odd.reason) <= 60


def test_a_result_carries_its_cut_and_the_status_fills_in_what_the_file_lacks():
    frame = br.mark_cut(Framed(), br.Cut(rows=50_000, reason="max_rows", source="postgresql_connector"))
    br.mark_cut(frame, br.Cut(rows=1, reason="other", message="the module's words"))
    assert br.cut_of(frame) == br.Cut(rows=50_000, reason="max_rows", source="postgresql_connector",
                                      message="the module's words")
    assert br.cut_of(Framed()) is None and br.cut_of("text") is None and br.mark_cut("text", br.Cut()) == "text"
    paged = br.PagedResult(br.ResultSource(bucket="sys", parts=(), layout="prefix", rows=0, names=["a"]), None)
    assert br.cut_of(br.mark_cut(paged, br.Cut(rows=9))) == br.Cut(rows=9)


def test_a_sync_answer_s_cut_is_kept_in_its_row_and_marks_the_result(monkeypatch):
    world = World(monkeypatch)
    world.answer = {"status": "SUCCEEDED", "message": "Showing the first 50,000 rows: this connector keeps at "
                    "most 50,000.", "rows": 50_000, "truncated": True, "columns": ["ts", "v"]}
    monkeypatch.setattr(r, "load_result_from_status", lambda status, **_: Framed())
    result = world.run(sync_tile())
    cut = br.cut_of(result)
    assert cut is not None and cut.rows == 50_000 and cut.message.startswith("Showing the first 50,000 rows")
    row_ = world.table.puts[-1]
    assert row_["truncated"] is True and row_["rows"] == 50_000 and row_["status"] == "SUCCEEDED"


def test_the_tile_shows_the_cut_above_the_block_and_still_renders():
    import stratabi.pages.dashboard as d
    tile = {"id": "t1"}
    rendered = "the chart"
    assert d.with_cut_notice(tile, Framed(), rendered) is rendered
    frame = br.mark_cut(Framed(), br.Cut(rows=50_000, reason="max_rows", source="postgresql_connector",
                                         message="Showing the first 50,000 rows: this connector keeps at most 50,000."))
    out = d.with_cut_notice(tile, frame, rendered)
    notice, block = out.children
    assert block is rendered
    assert notice.children == ("Showing the first 50,000 rows: postgresql_connector cut the result at its row "
                               "limit (max_rows).")
    assert "sbi-result-cut" in notice.className and notice.title.startswith("Showing the first")
