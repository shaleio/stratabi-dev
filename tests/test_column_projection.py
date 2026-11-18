"""Reading only the columns a block binds from a parquet result in S3 (core/s3_loader.py).
Needs the real libraries (pandas, pyarrow) - run it in the app image:
    docker run --rm -v <repo>:/app -e PYTHONPATH=/app -e AWS_REGION=us-east-1 stratabi:<tag> sh -c "pip install -q pytest && python -m pytest /app/tests/test_column_projection.py -q"
In the unit suite (stubbed libraries) every test here is skipped."""
import hashlib
import io
import logging

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
if type(np).__name__ == "MagicMock" or type(pd).__name__ == "MagicMock":
    pytest.skip("needs the real numpy / pandas (run in the app image)", allow_module_level=True)
pa = pytest.importorskip("pyarrow")

import stratabi.core.s3_loader as s3l  # noqa: E402
from stratabi.core.binder import BindError, bind_dataframe  # noqa: E402
from stratabi.core.projection import columns_for_block  # noqa: E402


class PreconditionFailed(Exception):
    pass


class FakeS3:
    """get_object with Range / IfMatch the way S3 answers them; counts requests and bytes."""

    def __init__(self, blobs, honour_range=True):
        self.blobs, self.honour_range = dict(blobs), honour_range
        self.calls, self.bytes_sent = [], 0

    def etag(self, key):
        return '"%s"' % hashlib.md5(self.blobs[key]).hexdigest()

    def get_object(self, Bucket, Key, Range=None, IfMatch=None):
        body = self.blobs[Key]
        self.calls.append(Range)
        if IfMatch is not None and IfMatch != self.etag(Key):
            raise PreconditionFailed("At least one of the pre-conditions you specified did not hold")
        resp = {"ETag": self.etag(Key)}
        if Range and self.honour_range:
            spec, n = Range[len("bytes="):], len(body)
            if spec.startswith("-"):
                start, end = max(0, n - int(spec[1:])), n - 1
            else:
                a, b = spec.split("-")
                start, end = int(a), min(int(b), n - 1)
            data = body[start:end + 1]
            resp["ContentRange"] = f"bytes {start}-{end}/{n}"
        else:
            data = body
        self.bytes_sent += len(data)
        resp["Body"] = io.BytesIO(data)
        return resp


def wide_frame(n=300_000, seed=3):
    """Two numeric columns a chart draws, and the kind of columns around them it does not: nested
    (struct, list) columns between them, then a wide text column and a categorical."""
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({
        "ts": pd.date_range("2025-01-01", periods=n, freq="s"),
        "loc": [{"lat": float(i % 90), "lon": float(i % 180)} for i in range(n)],
        "tags": [["a", "b"] if i % 2 else ["c"] for i in range(n)],
        "value": np.cumsum(rng.standard_normal(n)),
        "well": ["well-%012d-%s" % (i, "x" * (i % 17)) for i in rng.integers(0, 10**9, n)],
        "cat": pd.Categorical(rng.choice(["north", "south", "east", "west"], n)),
    })
    df.index = pd.RangeIndex(n, name="row") + 1000  # a stored (non-range) index named "row"
    df.index = df.index.astype("int64")
    return df


def parquet_bytes(df, row_group_size=50_000):
    buf = io.BytesIO()
    df.to_parquet(buf, engine="pyarrow", row_group_size=row_group_size)
    return buf.getvalue()


@pytest.fixture(scope="module")
def wide():
    df = wide_frame()
    return df, parquet_bytes(df)


@pytest.fixture(autouse=True)
def projection_on(monkeypatch):
    monkeypatch.delenv("STRATABI_COLUMN_PROJECTION", raising=False)


def expected(blob, columns):
    return pd.read_parquet(io.BytesIO(blob), columns=columns)


def most_bytes_for(blob, columns):
    """The bytes a read of `columns` may fetch: their column chunks, plus the first GET's tail."""
    import pyarrow.parquet as pq
    meta = pq.ParquetFile(io.BytesIO(blob)).metadata
    chunks = sum(meta.row_group(g).column(i).total_compressed_size
                 for g in range(meta.num_row_groups) for i in range(meta.num_columns)
                 if meta.row_group(g).column(i).path_in_schema.split(".")[0] in columns)
    return chunks + s3l._TAIL_BYTES


def test_only_the_bound_columns_are_downloaded_and_loaded(wide, monkeypatch):
    _, blob = wide
    assert len(blob) > 4 * s3l._TAIL_BYTES  # big enough that the tail alone is not the file
    fake = FakeS3({"r.parquet": blob})
    # Every byte pyarrow reads must come from the parallel prefetch: no read after it.
    real_prefetch = s3l.S3RangeFile.prefetch

    def prefetch_then_forbid(self, ranges):
        real_prefetch(self, ranges)
        self._get = lambda start, end: pytest.fail(f"read outside the prefetched ranges: {start}-{end}")
    monkeypatch.setattr(s3l.S3RangeFile, "prefetch", prefetch_then_forbid)

    got = s3l.read_parquet_columns(fake, "b", "r.parquet", ["value", "ts"])

    pd.testing.assert_frame_equal(got, expected(blob, ["ts", "value"]))
    assert list(got.columns) == ["ts", "value"] and got.index.name == "row"
    assert fake.bytes_sent <= most_bytes_for(blob, ["ts", "value", "row"]), (fake.bytes_sent, len(blob))
    assert all(c is not None for c in fake.calls)  # ranged GETs only


def test_columns_behind_nested_columns_map_to_the_right_bytes(wide):
    _, blob = wide
    for cols in (["cat"], ["loc", "value"], ["tags", "well"], ["value", "cat", "loc", "tags", "ts", "well"]):
        fake = FakeS3({"r.parquet": blob})
        got = s3l.read_parquet_columns(fake, "b", "r.parquet", cols)
        keep = [c for c in ["ts", "loc", "tags", "value", "well", "cat"] if c in cols]
        pd.testing.assert_frame_equal(got, expected(blob, keep))


def test_pyarrow_backed_strings_come_back_as_pandas_reads_them(wide):
    _, blob = wide
    with pd.option_context("future.infer_string", True):
        got = s3l.read_parquet_columns(FakeS3({"r.parquet": blob}), "b", "r.parquet", ["well", "value"])
        pd.testing.assert_frame_equal(got, expected(blob, ["value", "well"]))
        assert str(got["well"].dtype).startswith("str")  # pyarrow-backed, as pd.read_parquet gives


def test_a_small_result_is_one_request():
    df = pd.DataFrame({"x": range(100), "y": [i * 0.5 for i in range(100)], "label": ["a"] * 100})
    blob = parquet_bytes(df)
    fake = FakeS3({"s.parquet": blob})
    got = s3l.read_parquet_columns(fake, "b", "s.parquet", ["y"])
    pd.testing.assert_frame_equal(got, expected(blob, ["y"]))
    assert len(fake.calls) == 1


def test_a_store_that_ignores_range_still_works(wide):
    _, blob = wide
    fake = FakeS3({"r.parquet": blob}, honour_range=False)
    got = s3l.read_parquet_columns(fake, "b", "r.parquet", ["value"])
    pd.testing.assert_frame_equal(got, expected(blob, ["value"]))
    assert len(fake.calls) == 1


def test_without_the_layout_pyarrow_fetches_range_by_range(wide, monkeypatch):
    _, blob = wide
    monkeypatch.setattr(s3l, "_column_chunk_ranges", lambda parquet_file, wanted: None)
    fake = FakeS3({"r.parquet": blob})
    got = s3l.read_parquet_columns(fake, "b", "r.parquet", ["ts", "value"])
    pd.testing.assert_frame_equal(got, expected(blob, ["ts", "value"]))
    assert fake.bytes_sent <= most_bytes_for(blob, ["ts", "value", "row"])


def test_missing_columns_fail_the_way_they_always_have(wide, monkeypatch):
    df, blob = wide
    fake = FakeS3({"r.parquet": blob})
    monkeypatch.setattr(s3l, "s3", fake)
    assert s3l.read_parquet_columns(fake, "b", "r.parquet", ["nope"]) is None
    # None of them there: the whole result, so the binder reports the missing column as before.
    whole = s3l.load_dataframe_from_s3("s3://b/r.parquet", columns=["nope"])
    pd.testing.assert_frame_equal(whole, expected(blob, None))
    # Some there: those, and the binder still names the missing one.
    some = s3l.load_dataframe_from_s3("s3://b/r.parquet", columns=["value", "nope"])
    assert list(some.columns) == ["value"]
    with pytest.raises(BindError, match="Column 'nope' not found"):
        bind_dataframe({"x": "@value", "y": "@nope"}, some)


def test_an_object_replaced_mid_read_is_read_again_whole(wide, monkeypatch, caplog):
    _, blob = wide
    newer = parquet_bytes(wide_frame(n=1000, seed=9))

    class Replaced(FakeS3):
        def get_object(self, **kw):
            resp = super().get_object(**kw)
            self.blobs["r.parquet"] = newer  # replaced right after the first response
            return resp

    fake = Replaced({"r.parquet": blob})
    monkeypatch.setattr(s3l, "s3", fake)
    with caplog.at_level(logging.WARNING, logger=s3l.__name__):
        got = s3l.load_dataframe_from_s3("s3://b/r.parquet", columns=["value"])
    pd.testing.assert_frame_equal(got, expected(newer, None))  # one version, never a mix
    assert "reading the whole object" in caplog.text


def test_projection_can_be_turned_off(wide, monkeypatch):
    _, blob = wide
    fake = FakeS3({"r.parquet": blob})
    monkeypatch.setattr(s3l, "s3", fake)
    monkeypatch.setenv("STRATABI_COLUMN_PROJECTION", "0")
    got = s3l.load_dataframe_from_s3("s3://b/r.parquet", columns=["value"])
    assert fake.calls == [None] and list(got.columns) == ["ts", "loc", "tags", "value", "well", "cat"]


def test_csv_is_read_whole():
    blob = b"a,b,c\n1,2,3\n4,5,6\n"
    fake = FakeS3({"r.csv": blob})
    s3l_s3 = s3l.s3
    s3l.s3 = fake
    try:
        got = s3l.load_dataframe_from_s3("s3://b/r.csv", columns=["a"])
    finally:
        s3l.s3 = s3l_s3
    assert list(got.columns) == ["a", "b", "c"] and fake.calls == [None]


def test_a_chart_binds_the_same_from_the_projected_result(wide, monkeypatch):
    df, blob = wide
    block = {"type": "plotly_resampler", "config": {"figure": {
        "data": [{"type": "scattergl", "mode": "lines", "x": "@ts", "y": "@value"}]}}}
    fake = FakeS3({"r.parquet": blob})
    monkeypatch.setattr(s3l, "s3", fake)
    got = s3l.load_result_from_s3("s3://b/r.parquet", columns=columns_for_block(block))
    bound = bind_dataframe(block["config"]["figure"], got)
    full = bind_dataframe(block["config"]["figure"], df)
    np.testing.assert_array_equal(bound["data"][0]["x"], full["data"][0]["x"])
    np.testing.assert_array_equal(bound["data"][0]["y"], full["data"][0]["y"])
    assert fake.bytes_sent <= most_bytes_for(blob, ["ts", "value", "row"])
