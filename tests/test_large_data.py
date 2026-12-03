"""Large series without Python lists, never more points than the chart can draw.
Needs the real libraries (numpy, pandas, plotly, dash, tsdownsample) - run it in the app image:
    docker run --rm -v <repo>:/app -e PYTHONPATH=/app stratabi:<tag> sh -c "pip install -q pytest && python -m pytest /app/tests/test_large_data.py -q"
In the unit suite (stubbed libraries) every test here is skipped."""
import json
import os
import subprocess
import sys
import time

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
if type(np).__name__ == "MagicMock" or type(pd).__name__ == "MagicMock":
    pytest.skip("needs the real numpy / pandas (run in the app image)", allow_module_level=True)
pytest.importorskip("tsdownsample")

from plotly.io.json import to_json_plotly  # noqa: E402

from stratabi.blocks.plotly import PlotlyBlock  # noqa: E402
from stratabi.blocks.plotly_resampler import PlotlyResamplerBlock  # noqa: E402
from stratabi.blocks.table import TableBlock  # noqa: E402
from stratabi.core import large_data  # noqa: E402
from stratabi.core.binder import bind_dataframe, column_values  # noqa: E402


@pytest.fixture(autouse=True)
def spill_here(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATABI_RESAMPLE_DIR", str(tmp_path / "spill"))
    for k in ("STRATABI_PLOTLY_AUTO_RESAMPLE", "STRATABI_TABLE_MAX_ROWS", "STRATABI_AUTH_MODE"):
        monkeypatch.delenv(k, raising=False)


def series_df(n, seed=7):
    rng = np.random.default_rng(seed)
    y = np.cumsum(rng.standard_normal(n))
    y[n // 3] = 1e6          # a spike and a dip that a naive "every k-th point" would miss
    y[2 * n // 3] = -1e6
    return pd.DataFrame({"ts": pd.date_range("2025-01-01", periods=n, freq="s"), "value": y})


def line_spec(mode="lines"):
    return {"data": [{"type": "scattergl", "mode": mode, "x": "@ts", "y": "@value"}], "layout": {}}


# ---------------------------------------------------------------------------------- binding --
def test_columns_bind_as_arrays_and_serialize_like_before():
    df = pd.DataFrame({
        "ts": pd.date_range("2025-01-01", periods=3, freq="s"),
        "tz": pd.date_range("2025-01-01 08:00", periods=3, freq="h", tz="America/Chicago"),
        "i": [1, 2, 3], "f": [1.5, np.nan, 3.0], "ni": pd.array([1, None, 3], dtype="Int64"),
        "b": [True, False, True], "s": ["a", "b", None]})
    assert column_values(df["ts"]).dtype == np.dtype("datetime64[s]")             # whole seconds: no decimals
    assert column_values(df["i"]).dtype.kind == "i" and column_values(df["b"]).dtype == bool
    ni = column_values(df["ni"])
    assert ni.dtype == np.float64 and np.isnan(ni[1])
    assert column_values(df["s"]) == ["a", "b", None]                       # text stays a list
    bound = bind_dataframe({"x": "@ts", "y": "@f", "z": ["@tz"]}, df)
    out = json.loads(to_json_plotly(bound))
    # What the browser receives for timestamps is what the old strftime binding produced.
    assert out["x"] == ["2025-01-01T00:00:00", "2025-01-01T00:00:01", "2025-01-01T00:00:02"]
    assert out["z"][0][0] == "2025-01-01T08:00:00"                          # wall time, as before
    assert out["y"] == [1.5, None, 3.0]
    # Through go.Figure too (the plotly block's path): whole seconds stay whole seconds.
    g = PlotlyBlock(config={"figure": {"data": [{"type": "scatter", "x": "@ts", "y": "@i"}]}}, result=df).render()
    fig = g.figure.to_plotly_json() if hasattr(g.figure, "to_plotly_json") else g.figure
    assert json.loads(to_json_plotly(fig))["data"][0]["x"][0] == "2025-01-01T00:00:00"
    ms = pd.Series(pd.to_datetime(["2025-01-01 00:00:00.250", None]))
    assert column_values(ms).dtype == np.dtype("datetime64[ms]") and np.isnat(column_values(ms)[1])


# ----------------------------------------------------------------------------- downsampling --
def test_a_long_line_keeps_its_extremes_in_max_points():
    df = series_df(1_000_000)
    fig, series = large_data.downsample_figure(bind_dataframe(line_spec(), df), 2000)
    y = fig["data"][0]["y"]
    assert len(y) <= 2000 and y.max() == 1e6 and y.min() == -1e6            # spikes survive
    x = fig["data"][0]["x"]
    assert x.dtype.kind == "M" and np.all(x[1:] > x[:-1])
    # counted in the time column's own unit (whole seconds here): a view of the bound array, no copy
    assert series[0]["n"] == 1_000_000 and series[0]["kind"] == "datetime:s"


def test_what_is_left_alone():
    df = series_df(50_000)
    spec = bind_dataframe(line_spec("markers"), df)
    fig, series = large_data.downsample_figure(spec, 2000, lines_only=True)  # a point cloud stays whole
    assert len(fig["data"][0]["y"]) == 50_000 and not series
    short = bind_dataframe(line_spec(), series_df(1500))
    assert not large_data.downsample_figure(short, 2000)[1]
    cats = {"data": [{"type": "scatter", "x": [f"w{i}" for i in range(5000)], "y": np.arange(5000.0)}]}
    assert not large_data.downsample_figure(cats, 2000)[1]                  # categorical x
    bars = {"data": [{"type": "bar", "x": np.arange(5000), "y": np.arange(5000.0)}]}
    assert not large_data.downsample_figure(bars, 2000)[1]


def test_an_unsorted_series_is_sorted_once():
    df = series_df(20_000).sample(frac=1.0, random_state=3)
    fig, series = large_data.downsample_figure(bind_dataframe(line_spec(), df), 500)
    assert np.all(np.diff(series[0]["x"]) >= 0)
    assert np.all(np.diff(fig["data"][0]["x"].astype("datetime64[ns]").view(np.int64)) > 0)


# ------------------------------------------------------------------------------------ zoom --
def zoomed(token, df, lo, hi, owner=""):
    return large_data.refine(token, {"xaxis.range[0]": str(df["ts"][lo]).replace("T", " "),
                                     "xaxis.range[1]": str(df["ts"][hi])}, owner)


def test_zoom_redraws_the_window_from_the_full_series():
    df = series_df(1_000_000)
    fig, series = large_data.downsample_figure(bind_dataframe(line_spec(), df), 2000)
    token = large_data.spill(series, "", 2000)
    ((index, x, y),) = zoomed(token, df, 400_000, 410_000)
    assert index == 0 and len(y) <= 2000
    lo, hi = np.datetime64(df["ts"][400_000]), np.datetime64(df["ts"][410_000])
    inside = (x >= lo) & (x <= hi)
    overview_inside = ((fig["data"][0]["x"] >= lo) & (fig["data"][0]["x"] <= hi)).sum()
    assert inside.sum() >= 1500 and inside.sum() > 50 * max(1, overview_inside)   # real detail, not a stretch
    exact = zoomed(token, df, 500_000, 500_900)[0]                                  # under max_points: every point
    assert np.array_equal(exact[2][1:-1], df["value"].to_numpy()[500_000:500_901])
    reset = large_data.refine(token, {"xaxis.autorange": True}, "")[0]
    assert len(reset[2]) <= 2000 and reset[2].max() == 1e6


def test_zoom_refuses_what_it_should():
    df = series_df(10_000)
    _, series = large_data.downsample_figure(bind_dataframe(line_spec(), df), 500)
    token = large_data.spill(series, "alice", 500)
    assert zoomed(token, df, 10, 20, owner="bob") is None                           # another user's figure
    assert zoomed(token, df, 10, 20, owner="alice") is not None
    assert large_data.refine(token, {"legend.x": 0.1}, "alice") is None             # not a zoom
    assert large_data.refine(token, {"yaxis.range[0]": 0, "yaxis.range[1]": 1}, "alice") is None
    assert large_data.refine("../../etc", {"xaxis.autorange": True}, "alice") is None
    assert large_data.refine("A" * 24, {"xaxis.autorange": True}, "alice") is None  # unknown / expired


def test_a_zoom_works_from_another_process():
    """gunicorn runs several workers: the one that answers a zoom is often not the one that drew
    the chart. The full series is in memory-mapped files every worker can read."""
    df = series_df(200_000)
    _, series = large_data.downsample_figure(bind_dataframe(line_spec(), df), 1000)
    token = large_data.spill(series, "", 1000)
    code = ("import json,sys; from stratabi.core import large_data as L; "
            "r=L.refine(sys.argv[1], {'xaxis.range[0]': sys.argv[2], 'xaxis.range[1]': sys.argv[3]}, ''); "
            "print(json.dumps([len(r[0][2]), float(r[0][2].max())]))")
    done = subprocess.run([sys.executable, "-c", code, token, str(df["ts"][1000]), str(df["ts"][3000])],
                          capture_output=True, text=True, env={**os.environ}, timeout=120)
    assert done.returncode == 0, done.stderr
    n, _ = json.loads(done.stdout)
    assert n > 1000 * 0.9                                                             # ~2,000 points in, <= 1,000 out


def test_spills_are_bounded(monkeypatch):
    _, series = large_data.downsample_figure(bind_dataframe(line_spec(), series_df(100_000)), 500)
    one = large_data.spill(series, "", 500)
    size_mb = sum(f.stat().st_size for f in (large_data.spill_dir() / one).iterdir()) / 2**20
    monkeypatch.setenv("STRATABI_RESAMPLE_MAX_MB", str(int(size_mb * 2.5) or 1))
    tokens = [large_data.spill(series, "", 500) for _ in range(4)]
    kept = {d.name for d in large_data.spill_dir().iterdir()}
    assert tokens[-1] in kept and len(kept) <= 3                                      # oldest dropped first
    monkeypatch.setenv("STRATABI_RESAMPLE_TTL_SECONDS", "1")
    large_data.prune(now=time.time() + 10)
    assert not [d for d in large_data.spill_dir().iterdir() if not d.name.startswith(".")]


# ----------------------------------------------------------------------------------- blocks --
def test_the_resampler_block_sends_a_bounded_figure_with_a_zoomable_id():
    df = series_df(300_000)
    g = PlotlyResamplerBlock(config={"figure": line_spec(), "max_points": 1500}, result=df).render()
    assert g.id["type"] == large_data.GRAPH_TYPE and large_data.load(g.id["token"]) is not None
    fig = g.figure.to_plotly_json() if hasattr(g.figure, "to_plotly_json") else g.figure
    assert len(fig["data"][0]["y"]) <= 1500
    assert len(to_json_plotly(fig)) < 200_000                                          # not 12 MB


def test_the_plotly_block_downsamples_only_long_lines(monkeypatch):
    df = series_df(30_000)
    small = PlotlyBlock(config={"figure": line_spec()}, result=df).render()
    assert not getattr(small, "id", None) and len(small.figure["data"][0]["y"]) == 30_000
    monkeypatch.setenv("STRATABI_PLOTLY_AUTO_RESAMPLE", "10000")
    big = PlotlyBlock(config={"figure": line_spec()}, result=df).render()
    assert big.id["type"] == large_data.GRAPH_TYPE and len(big.figure["data"][0]["y"]) <= 2000
    whole = PlotlyBlock(config={"figure": line_spec(), "resample": False}, result=df).render()
    assert len(whole.figure["data"][0]["y"]) == 30_000
    cloud = PlotlyBlock(config={"figure": line_spec("markers")}, result=df).render()
    assert len(cloud.figure["data"][0]["y"]) == 30_000


def test_the_table_sends_at_most_max_rows(monkeypatch):
    df = pd.DataFrame({"a": np.arange(250)})
    capped = TableBlock(config={"max_rows": 100}, result=df, tile_id="t").render()
    note, grid = capped.children
    assert "first 100 of 250" in note.children and len(grid.rowData) == 100
    assert len(TableBlock(config={"max_rows": 0}, result=df, tile_id="t").render().rowData) == 250
    monkeypatch.setenv("STRATABI_TABLE_MAX_ROWS", "300")
    assert len(TableBlock(config={}, result=df, tile_id="t").render().rowData) == 250


def test_the_zoom_callback_is_registered_with_dash():
    import dash._callback as cb
    assert large_data.zoom_resampled_graph is not None
    assert any(large_data.GRAPH_TYPE in key for key in cb.GLOBAL_CALLBACK_MAP)
