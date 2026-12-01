"""Dashboard schema 1.12.0: what models naturally write for KPIs and multi-series charts works.
- "@column[i]" single values; an indicator bound to a column shows its last value
- split_by and Plotly-style transforms (filter / groupby / aggregate / sort) applied to the rows
- markdown config.template filled from the first row (live KPI cards)
- table column_defs[].format (named number / date formats)
Needs the real libraries (pandas, plotly, dash): run it in the app image (see test_large_data.py)."""
import json
import os

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
if type(np).__name__ == "MagicMock" or type(pd).__name__ == "MagicMock":
    pytest.skip("needs the real numpy / pandas (run in the app image)", allow_module_level=True)

import plotly.graph_objects as go  # noqa: E402

from stratabi.blocks.markdown import MarkdownBlock, template_fields  # noqa: E402
from stratabi.blocks.plotly import PlotlyBlock  # noqa: E402
from stratabi.blocks.table import TableBlock, apply_formats  # noqa: E402
from stratabi.core import runner  # noqa: E402
from stratabi.core.binder import BindError, bind_dataframe, bind_figure  # noqa: E402
from stratabi.core.projection import columns_for_block  # noqa: E402


@pytest.fixture(autouse=True)
def spill_here(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATABI_RESAMPLE_DIR", str(tmp_path / "spill"))


def long_df():
    days = pd.date_range("2026-10-01", periods=5, freq="D")
    rows = [(d, w, f, float(i * 10 + k)) for i, (w, f) in enumerate([("W-1", "A"), ("W-2", "A"), ("W-3", "B")])
            for k, d in enumerate(days)]
    return pd.DataFrame(rows, columns=["date", "well", "field", "oil"])


def kpis():
    return pd.DataFrame([{"revenue_ytd": 26480000, "yoy_pct": 8.7, "target": 27000000, "note": None}])


# --- single values and indicators --------------------------------------------------------------
def test_indexed_refs_bind_one_plain_value():
    df = long_df()
    out = bind_dataframe({"first": "@oil[0]", "last": "@oil[-1]", "when": "@date[0]"}, df)
    assert out == {"first": 0.0, "last": 24.0, "when": "2026-10-01T00:00:00"}
    with pytest.raises(BindError, match="Row 99 of column 'oil' does not exist"):
        bind_dataframe("@oil[99]", df)


def test_a_column_literally_named_with_brackets_still_binds_whole():
    df = pd.DataFrame({"x[0]": [1, 2]})
    assert list(bind_dataframe("@x[0]", df)) == [1, 2]


def test_an_indicator_bound_to_a_column_shows_its_last_value_and_renders():
    fig = {"data": [{"type": "indicator", "mode": "number+delta", "value": "@revenue_ytd",
                     "delta": {"reference": "@target"}}]}
    bound = bind_figure(fig, kpis())
    assert bound["data"][0]["value"] == 26480000 and bound["data"][0]["delta"]["reference"] == 27000000
    go.Figure(bound)   # the validation that failed with "Invalid value of type numpy.ndarray"
    PlotlyBlock(config={"figure": fig}, result=kpis(), tile_id="k").render()


# --- split_by and transforms --------------------------------------------------------------------
def test_split_by_draws_one_trace_per_value_in_first_seen_order():
    fig = {"data": [{"type": "scatter", "mode": "lines", "x": "@date", "y": "@oil", "split_by": "well"}]}
    traces = bind_figure(fig, long_df())["data"]
    assert [t["name"] for t in traces] == ["W-1", "W-2", "W-3"]
    assert [list(t["y"]) for t in traces][1] == [10.0, 11.0, 12.0, 13.0, 14.0]
    assert all("split_by" not in t for t in traces)
    named = bind_figure({"data": [{"x": "@date", "y": "@oil", "split_by": "@well", "name": "Oil"}]}, long_df())
    assert named["data"][0]["name"] == "W-1 · Oil"


def test_plotly_groupby_transform_is_applied_with_its_styles():
    fig = {"data": [{"type": "scatter", "x": "@date", "y": "@oil", "transforms": [
        {"type": "groupby", "groups": "@well", "styles": [{"target": "W-2", "value": {"line": {"dash": "dot"}}}]}]}]}
    traces = bind_figure(fig, long_df())["data"]
    assert len(traces) == 3 and traces[1]["line"] == {"dash": "dot"} and "transforms" not in traces[0]
    PlotlyBlock(config={"figure": fig}, result=long_df(), tile_id="g").render()


def test_filter_aggregate_and_sort_transforms():
    df = long_df()
    only_a = bind_figure({"data": [{"x": "@date", "y": "@oil", "transforms": [
        {"type": "filter", "target": "@field", "operation": "=", "value": "A"}]}]}, df)["data"][0]
    assert len(only_a["y"]) == 10
    recent = bind_figure({"data": [{"x": "@date", "y": "@oil", "transforms": [
        {"type": "filter", "target": "x", "operation": ">=", "value": "2026-10-04"}]}]}, df)["data"][0]
    assert len(recent["y"]) == 6                         # a date string compared as a date
    some = bind_figure({"data": [{"x": "@well", "y": "@oil", "transforms": [
        {"type": "filter", "target": "@well", "operation": "{}", "value": ["W-1", "W-3"]}]}]}, df)["data"][0]
    assert sorted(set(some["x"])) == ["W-1", "W-3"]
    totals = bind_figure({"data": [{"type": "bar", "x": "@field", "y": "@oil", "transforms": [
        {"type": "aggregate", "groups": "x", "aggregations": [{"target": "y", "func": "sum"}]},
        {"type": "sort", "target": "y", "order": "descending"}]}]}, df)["data"][0]
    assert list(totals["x"]) == ["B", "A"] and list(totals["y"]) == [110.0, 70.0]


def test_unsupported_transforms_and_too_many_series_say_what_to_do():
    with pytest.raises(BindError, match="transform type 'fit' is not supported"):
        bind_figure({"data": [{"x": "@date", "y": "@oil", "transforms": [{"type": "fit"}]}]}, long_df())
    many = pd.DataFrame({"k": range(100), "v": range(100)})
    with pytest.raises(BindError, match="makes 100 series"):
        bind_figure({"data": [{"x": "@k", "y": "@v", "split_by": "k"}]}, many)


# --- markdown templates -------------------------------------------------------------------------
def test_a_markdown_template_is_a_live_kpi():
    block = MarkdownBlock(config={"template": "### ${revenue_ytd:,.0f}\n{yoy_pct:+.1f}% vs last year · {note}",
                                  "content": "loading"}, result=kpis(), tile_id="k")
    md = block.render()
    assert md.children == "### $26,480,000\n+8.7% vs last year · —"


def test_whole_numbers_that_arrived_as_floats_print_as_whole_numbers():
    df = pd.DataFrame({"orders": [150400.0], "rate": [3.0], "share": [0.25]})
    text = MarkdownBlock(config={"template": "{orders:,} · {orders} · {rate:.1f} · {share:.0%} · {orders:d}"},
                         result=df, tile_id="k").render().children
    assert text == "150,400 · 150400 · 3.0 · 25% · 150400"


def test_template_fields_are_plain_column_names_only():
    with pytest.raises(ValueError, match="must be a plain column name"):
        MarkdownBlock(config={"template": "{revenue_ytd.__class__}"}, result=kpis(), tile_id="k").render()
    with pytest.raises(ValueError, match="Column 'nope' not found"):
        MarkdownBlock(config={"template": "{nope}"}, result=kpis(), tile_id="k").render()
    assert template_fields(["### {revenue_ytd:,.0f}", "{_rows} rows, {yoy_pct}"]) == ["revenue_ytd", "yoy_pct"]


def test_a_template_without_data_shows_its_content():
    md = MarkdownBlock(config={"template": "{x}", "content": "Waiting for data"}, result=None, tile_id="k").render()
    assert md.children == "Waiting for data"


# --- table formats --------------------------------------------------------------------------------
def test_named_formats_become_fixed_formatters():
    defs = apply_formats([{"field": "amount", "format": "currency:2"}, {"field": "pct", "format": "percent"},
                          {"field": "d", "format": "date"}, {"field": "plain"}])
    assert defs[0]["valueFormatter"]["function"].endswith("d3.format('$,.2f')(params.value)")
    assert defs[0]["type"] == "numericColumn" and "format" not in defs[0]
    assert defs[1]["valueFormatter"]["function"].endswith("+ '%'")
    assert "type" not in defs[2] and "valueFormatter" not in defs[2] and defs[3] == {"field": "plain"}
    with pytest.raises(ValueError, match="Unknown column format 'money'"):
        apply_formats([{"field": "a", "format": "money"}])
    with pytest.raises(ValueError):
        apply_formats([{"field": "a", "format": "number:9"}])
    grid = TableBlock(config={"column_defs": [{"field": "revenue_ytd", "headerName": "Revenue", "format": "compact"}]},
                      result=kpis(), tile_id="t").render()
    assert grid.columnDefs[0]["valueFormatter"]["function"].endswith("d3.format('.3~s')(params.value)")


# --- projection, runner, schema --------------------------------------------------------------------
def test_projection_reads_every_column_the_new_features_use():
    fig = {"data": [{"x": "@date", "y": "@oil", "split_by": "well", "transforms": [
        {"type": "filter", "target": "@field", "value": "A"}]},
        {"type": "indicator", "value": "@kpi[-1]"}]}
    assert columns_for_block({"type": "plotly", "config": {"figure": fig}}) == \
        ["date", "field", "kpi", "kpi[-1]", "oil", "well"]
    assert columns_for_block({"type": "markdown", "config": {"template": "{a:,.0f} / {b}"}}) == ["a", "b"]
    assert columns_for_block({"type": "table", "config": {"column_defs": [{"field": "a", "format": "integer"}]}}) == ["a"]


def test_a_templated_markdown_tile_asks_for_rows():
    tile = {"block": {"type": "markdown", "config": {"template": "{x}"}}, "exec": {"type": "athena"}}
    assert runner._result_defaults_for_tile(tile)["result_kind"] == "dataframe"
    plain = {"block": {"type": "markdown", "config": {"content": "x"}}, "exec": {"type": "athena"}}
    assert runner._result_defaults_for_tile(plain)["result_format"] == "md"


def test_schema_1_12_accepts_the_new_fields():
    jsonschema = pytest.importorskip("jsonschema")
    path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "stratabi", "data", "schemas", "dashboard.schema.json")
    schema = json.load(open(path, encoding="utf-8"))
    assert tuple(map(int, schema["x-schema-version"].split("."))) >= (1, 12, 0)   # 1.12.0 added these
    v = jsonschema.Draft202012Validator(schema)
    doc = {"name": "D", "layout": [
        {"id": "k", "position": {"row": 0, "order": 0, "width": 3}, "exec": {"type": "cache", "cache_s3_uri": "s3://b/k.parquet"},
         "block": {"type": "markdown", "config": {"template": "### {a:,.0f}", "content": "…"}}},
        {"id": "t", "position": {"row": 0, "order": 1, "width": 9}, "exec": {"type": "cache", "cache_s3_uri": "s3://b/t.parquet"},
         "block": {"type": "table", "config": {"column_defs": [{"field": "a", "headerName": "A", "format": "currency:2"}]}}}]}
    assert not list(v.iter_errors(doc))
    doc["layout"][1]["block"]["config"]["column_defs"][0]["format"] = "money"
    assert list(v.iter_errors(doc))


def test_bound_bubble_sizes_are_scaled_to_the_data():
    df = pd.DataFrame({"x": [1, 2, 3], "y": [1, 2, 3], "units": [400.0, 2500.0, 900.0]})
    absurd = {"data": [{"type": "scatter", "mode": "markers", "x": "@x", "y": "@y",
                        "marker": {"size": "@units", "sizemode": "area", "sizeref": 0.02}}]}
    marker = bind_figure(absurd, df)["data"][0]["marker"]
    assert marker["sizeref"] == pytest.approx(2 * 2500 / 40 ** 2) and marker["sizemin"] == 4
    sane = {"data": [{"x": "@x", "y": "@y", "marker": {"size": "@units", "sizemode": "area", "sizeref": 3.0}}]}
    assert bind_figure(sane, df)["data"][0]["marker"]["sizeref"] == 3.0      # ~29 px: left alone
    plain = bind_figure({"data": [{"x": "@x", "y": "@y", "marker": {"size": "@units"}}]}, df)["data"][0]["marker"]
    assert plain["sizeref"] == pytest.approx(2500 / 40)


def test_dates_are_written_as_text_and_integers_stay_integers():
    df = pd.DataFrame({"since": pd.to_datetime(["2026-11-07", None]), "at": ["2026-11-16T08:30:00", "x"],
                       "n": [212, 5]})
    grid = TableBlock(config={"column_defs": [{"field": "since", "format": "date"},
                                              {"field": "at", "format": "datetime"}, {"field": "n"}]},
                      result=df, tile_id="t").render()
    assert [r["since"] for r in grid.rowData] == ["2026-11-07", ""]
    assert [r["at"] for r in grid.rowData] == ["2026-11-16 08:30", ""]
    md = MarkdownBlock(config={"template": "{n:,} units"}, result=pd.DataFrame({"n": [212], "x": [1.5]}),
                       tile_id="k").render()
    assert md.children == "212 units"
