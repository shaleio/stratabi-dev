"""Which result columns a block reads (core/projection.py), and that the runner hands them to the
S3 loader. The reads themselves (real parquet, ranged GETs) are in test_column_projection.py."""
import os
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import stratabi.core.runner as r  # noqa: E402
from stratabi.core.projection import columns_for_block  # noqa: E402


def figure_block(figure, btype="plotly", **config):
    return {"type": btype, "config": {"figure": figure, **config}}


LINE = {"data": [{"type": "scattergl", "mode": "lines", "x": "@ts", "y": "@value",
                  "customdata": ["@well", "@depth"], "name": "flow"}],
        "layout": {"title": {"text": "Flow"}}}


def test_figure_blocks_read_their_column_refs():
    assert columns_for_block(figure_block(LINE)) == ["depth", "ts", "value", "well"]
    assert columns_for_block(figure_block(LINE, "plotly_resampler")) == ["depth", "ts", "value", "well"]


def test_refs_anywhere_in_the_figure_or_an_inline_template_count():
    fig = {"data": [{"x": "@a", "y": "@b"}], "layout": {"annotations": [{"text": "@c"}]}}
    block = figure_block(fig, template={"layout": {"title": {"text": "@d"}}})
    assert columns_for_block(block) == ["a", "b", "c", "d"]


def test_a_figure_without_refs_reads_everything():
    # Nothing is bound, but an empty result must still say "No rows returned."
    assert columns_for_block(figure_block({"data": [{"x": [1, 2], "y": [3, 4]}]})) is None
    assert columns_for_block({"type": "plotly", "config": {}}) is None


def test_table_reads_the_fields_of_plain_column_defs():
    block = {"type": "table", "config": {
        "column_defs": [{"field": "well", "headerName": "Well", "pinned": "left"},
                        {"field": "rate", "filter": "agNumberColumnFilter", "sortable": True},
                        {"field": "well"}],
        "default_col_def": {"resizable": True}, "dash_grid_options": {"rowSelection": "single"}}}
    assert columns_for_block(block) == ["well", "rate"]


def test_table_dotted_field_keeps_both_spellings():
    block = {"type": "table", "config": {"column_defs": [{"field": "loc.lat"}]}}
    assert columns_for_block(block) == ["loc.lat", "loc"]


def test_table_reads_everything_when_the_browser_could_reach_other_fields():
    no_defs = {"type": "table", "config": {}}
    getter = {"type": "table", "config": {"column_defs": [
        {"field": "a"}, {"headerName": "Sum", "valueGetter": {"function": "params.data.b + params.data.c"}}]}}
    renderer = {"type": "table", "config": {"column_defs": [{"field": "a", "cellRenderer": "Link"}]}}
    group = {"type": "table", "config": {"column_defs": [{"headerName": "G", "children": [{"field": "a"}]}]}}
    formatter_default = {"type": "table", "config": {"column_defs": [{"field": "a"}],
                                                     "default_col_def": {"valueFormatter": {"function": "x"}}}}
    row_id = {"type": "table", "config": {"column_defs": [{"field": "a"}],
                                          "dash_grid_options": {"getRowId": "params.data.id"}}}
    row_style = {"type": "table", "config": {"column_defs": [{"field": "a"}],
                                             "dash_grid_options": {"rowClassRules": {"bad": "params.data.x < 0"}}}}
    for block in (no_defs, getter, renderer, group, formatter_default, row_id, row_style):
        assert columns_for_block(block) is None, block


def test_other_blocks_and_external_blocks_read_everything():
    assert columns_for_block({"type": "markdown", "config": {"text": "@x"}}) is None
    assert columns_for_block({"type": "input_select", "config": {"options": "@x"}}) is None
    ext = {"type": "raw_html", "config": {"extension": {"module_id": "uplot"}, "figure": LINE}}
    assert columns_for_block(ext) is None
    assert columns_for_block(None) is None and columns_for_block("plotly") is None


# --- the runner hands the columns to the loader ------------------------------------------------

def test_cache_tiles_load_only_bound_columns(monkeypatch):
    seen = {}
    monkeypatch.setattr(r, "load_result_from_s3", lambda uri, columns=None, **_: seen.update(uri=uri, columns=columns))
    tile = {"id": "t", "exec": {"type": "cache", "cache_s3_uri": "s3://b/k.parquet"}, "block": figure_block(LINE)}
    r.execute_tile(tile)
    assert seen == {"uri": "s3://b/k.parquet", "columns": ["depth", "ts", "value", "well"]}


def test_finished_runs_load_only_bound_columns(monkeypatch):
    seen = {}
    monkeypatch.setattr(r, "load_result_from_status", lambda status, columns=None, **_: seen.update(columns=columns))
    r._handle_status_result({"status": "SUCCEEDED"}, figure_block(LINE))
    assert seen["columns"] == ["depth", "ts", "value", "well"]
    r._handle_status_result({"status": "SUCCEEDED"}, {"type": "table", "config": {}})
    assert seen["columns"] is None


def test_running_runs_do_not_work_out_columns(monkeypatch):
    monkeypatch.setattr(r, "load_options", lambda block: (_ for _ in ()).throw(AssertionError("called")))
    assert r._handle_status_result({"status": "RUNNING", "run_id": "x"}, figure_block(LINE))["status"] == "RUNNING"
