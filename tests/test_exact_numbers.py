"""Whole numbers beyond 2^53 (long ids) keep every digit on their way to the reader (core/exact.py): while a result is
read, also beside missing values, and where it goes to the browser. Needs the real pandas and pyarrow: in the unit suite
(stubbed libraries) it is skipped; run it on its own."""
import io
import json
import re
from decimal import Decimal

import pytest

pd = pytest.importorskip("pandas")
if type(pd).__name__ == "MagicMock":
    pytest.skip("needs the real pandas (run this file on its own)", allow_module_level=True)
pa = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")

from stratabi.blocks.input_select import InputSelectBlock  # noqa: E402
from stratabi.blocks.table import TableBlock, apply_formats  # noqa: E402
from stratabi.core import big_results, exact, s3_loader, table_pages  # noqa: E402
from stratabi.core.binder import bind_figure  # noqa: E402
from stratabi.core.external_blocks import data_payload  # noqa: E402

A, B = 1234567890123456789, 1234567890123456790      # a browser shows both as 1234567890123456800


def arrow(**columns):
    return pa.table(columns)


def test_what_a_browser_holds():
    for value in (0, 2 ** 53, -(2 ** 53), 1.5e300, True, "1234567890123456789", None, Decimal("0.1"), Decimal("NaN"), Decimal("55510946.07")):
        assert not exact.beyond(value), value
    for value in (2 ** 53 + 1, -(2 ** 53) - 1, A, Decimal(A), Decimal("9007199254740993.10"), 10 ** 30):
        assert exact.beyond(value), value
    assert (exact.text(A), exact.text(Decimal("-12345678901234567890.50")), exact.text(7)) == (str(A), "-12345678901234567890.50", 7)


def test_a_long_column_is_text_and_the_others_are_as_they_were():
    df = pd.DataFrame({"id": [A, B], "n": [1, 2], "x": [0.5, 1e300], "late": [True, False], "name": ["a", "b"],
                       "big": [Decimal(10 ** 25), Decimal("1.50")], "price": [Decimal("1.10"), Decimal("2.20")]})
    got, long = exact.for_browser(df)
    assert long == [0, 5]
    assert list(got["id"]) == [str(A), str(B)] and list(got["big"]) == [str(10 ** 25), "1.50"]
    assert [str(t) for t in got.dtypes][1:4] == ["int64", "float64", "bool"] and list(got["price"]) == [Decimal("1.10"), Decimal("2.20")]
    assert df["id"].dtype == "int64"                           # the result itself is not changed
    same = df[["n", "x"]]
    assert exact.for_browser(same)[0] is same
    two = pd.DataFrame([[A, 1]], columns=["c", "c"])
    assert list(exact.for_browser(two)[0].iloc[0]) == [str(A), 1]
    assert exact.for_browser(pd.DataFrame({"id": pd.array([pd.NA, pd.NA], dtype="Int64")}))[1] == []
    assert exact.for_browser(pd.DataFrame({"id": pd.array([], dtype="int64")}))[1] == []


@pytest.mark.parametrize("kind", [pa.int64(), pa.uint64()])
def test_a_missing_value_does_not_cost_digits(kind):
    table = arrow(id=pa.array([A, None, B], kind), n=pa.array([1, None, 3], pa.int64()), x=pa.array([1e18, None, 2.0]))
    plain = arrow(id=pa.array([A, None, B], kind)).to_pandas()
    assert plain["id"].dtype == "float64"                      # what pandas does by itself
    body = io.BytesIO()
    pq.write_table(table, body)
    body = body.getvalue()
    frames = [big_results.to_frame(arrow(id=table["id"], n=table["n"], x=table["x"])),
              exact.reread_parquet(pd.read_parquet(io.BytesIO(body)), io.BytesIO(body), lambda: s3_loader._arrow_schema(body))]
    for df in frames:
        assert [None if pd.isna(v) else int(v) for v in df["id"]] == [A, None, B]
        assert df["n"].dtype == "float64" and df["x"].dtype == "float64"         # only the long column changes
    assert [r["id"] for r in table_pages.rows_for_grid(table, None)] == [str(A), None, str(B)]


def test_the_same_for_csv():
    text = f"id,n,x,e\n{A},1,1.5,1e18\n,,,\n{B},3,2e18,2e18\n"
    df = exact.reread_csv(pd.read_csv(io.StringIO(text)), io.StringIO(text))
    assert [None if pd.isna(v) else int(v) for v in df["id"]] == [A, None, B]
    assert [str(df[c].dtype) for c in ("n", "x", "e")] == ["float64"] * 3
    longer = f"id\n{10 ** 24 + 1}\n\n7\n".replace("\n\n", "\n\"\"\n")
    assert list(exact.reread_csv(pd.read_csv(io.StringIO(longer)), io.StringIO(longer))["id"].dropna().astype(str)) == [str(10 ** 24 + 1), "7"]
    empty = "a,b\n,1\n,2\n"
    assert exact.reread_csv(pd.read_csv(io.StringIO(empty)), io.StringIO(empty))["a"].isna().all()


def _table(df, config):
    block = TableBlock.__new__(TableBlock)
    block.config, block.result, block.tile_id = config, df, "t"
    return block.render()


def test_a_table_gets_the_digits_and_sorts_them_as_numbers():
    df = pd.DataFrame({"id": [A, B], "n": [1, 2]})
    made = _table(df, {})
    assert [r["id"] for r in made.rowData] == [str(A), str(B)] and [r["n"] for r in made.rowData] == [1, 2]
    assert [d.get("comparator") for d in made.columnDefs] == [{"function": "sbiCompareLong"}, None]
    groups = [{"headerName": "G", "children": [{"field": "id", "filter": "agNumberColumnFilter", "cellDataType": "number"}, {"field": "n"}]}]
    nested = _table(df, {"column_defs": groups}).columnDefs[0]["children"]
    assert nested[0] == {"field": "id", "filter": "agNumberColumnFilter", "cellDataType": "text", "comparator": {"function": "sbiCompareLong"},
                         "filterValueGetter": {"function": "sbiFilterNumber(params)"}} and nested[1] == {"field": "n"}
    assert "cellDataType" in groups[0]["children"][0] and groups[0]["children"][0]["cellDataType"] == "number"      # the config is not changed
    own = _table(df, {"column_defs": [{"field": "id", "comparator": {"function": "mine"}}, {"field": "n"}]})
    assert own.columnDefs[0]["comparator"] == {"function": "mine"} and "comparator" not in own.columnDefs[1]


def test_formats_hand_long_numbers_to_the_function_that_writes_them():
    made = {f: apply_formats([{"field": "x", "format": f}])[0]["valueFormatter"]["function"]
            for f in ("integer", "number:1", "currency", "currency:2", "compact", "percent")}
    for name, call in (("integer", "sbiLongNumber(params.value, '', 0)"), ("number:1", "sbiLongNumber(params.value, '', 1)"),
                       ("currency", "sbiLongNumber(params.value, '$', 0)"), ("currency:2", "sbiLongNumber(params.value, '$', 2)")):
        assert f">= 9007199254740992 || params.value <= -9007199254740992 ? {call} : d3.format(" in made[name]
    assert "sbiLongNumber" not in made["compact"] + made["percent"]


def test_a_chart_draws_numbers_and_labels_digits():
    df = pd.DataFrame({"id": [A, B], "y": [1.0, 2.0], "n": [7, 8]})
    fig = bind_figure({"data": [{"type": "scatter", "x": "@id", "y": "@y", "text": "@id", "customdata": "@id", "hovertext": "@n"}],
                       "layout": {"title": {"text": "@id[0]"}, "annotations": [{"text": "@n[0]", "x": "@y[0]"}]}}, df)
    trace = fig["data"][0]
    assert trace["x"].dtype == "int64"
    assert trace["text"] == trace["customdata"] == [str(A), str(B)] and list(trace["hovertext"]) == [7, 8]
    assert fig["layout"]["title"]["text"] == str(A) and fig["layout"]["annotations"][0] == {"text": 7, "x": 1.0}


def test_names_and_places():
    """What is read keeps its digits; what places a mark is a number, unless the figure says the axis holds names."""
    df = pd.DataFrame({"id": [A, B], "y": [1.0, 2.0]})
    spec = {"data": [{"type": "bar", "x": "@id", "y": "@y"}, {"type": "bar", "x": "@id", "y": "@y", "xaxis": "x2"}],
            "layout": {"xaxis": {"type": "category"}, "xaxis2": {}}}
    fig = bind_figure(spec, df)
    assert fig["data"][0]["x"] == [str(A), str(B)] and fig["data"][1]["x"].dtype == "int64"
    other = bind_figure({"data": [{"type": "table", "header": {"values": ["Id"]}, "cells": {"values": ["@id"], "height": 30}},
                                  {"type": "sankey", "node": {"label": "@id", "pad": 15}}, {"type": "bar", "y": "@y", "meta": "@id", "texttemplate": "@id"}],
                         "layout": {}}, df)["data"]
    assert other[0]["cells"] == {"values": [[str(A), str(B)]], "height": 30} and other[1]["node"] == {"label": [str(A), str(B)], "pad": 15}
    assert other[2]["meta"] is other[2]["texttemplate"]        # converted once
    total = bind_figure({"data": [{"type": "bar", "x": "@k", "y": "@v", "transforms": [{"type": "aggregate", "groups": "@k", "aggregations": [
        {"target": "@v", "func": "sum"}]}]}], "layout": {}}, pd.DataFrame({"k": ["a", "a"], "v": [5 * 10 ** 18, 5 * 10 ** 18]}))
    assert float(total["data"][0]["y"][0]) == 1e19             # 64 bits would wrap around to a negative number


def test_dates_json_rows_and_small_fractions():
    ns = 1764547200000000000
    table = arrow(t=pa.array([ns, None], pa.int64()))
    assert table_pages.rows_for_grid(table, [{"field": "t", "format": "date"}]) == [{"t": "2025-12-01"}, {"t": ""}]
    from stratabi.core.plotly_utils import coerce_dataframe
    for rows in ([{"id": A}, {"id": None}], {"records": [{"id": A}, {}]}):
        df = coerce_dataframe(rows)
        assert int(df["id"][0]) == A and pd.isna(df["id"][1])
    assert list(exact.records([{"x": 1.5e18}, {"x": None}])["x"].dropna()) == [1.5e18]
    third = pd.DataFrame({"x": [1 / 3]})
    assert data_payload(third)["rows"] == [[0.3333333333]] and data_payload(pd.DataFrame({"x": [1.2e-12, 0.5]}))["rows"] == [[1.2e-12], [0.5]]


def test_a_card_writes_every_digit_whatever_the_format():
    from stratabi.blocks.markdown import _RowFormatter
    card = "{v} {v:,} {v:,.0f} {v:,.2f}"
    assert _RowFormatter().format(card, v=A) == f"{A} {A:,} {A:,} {A:,}.00"
    assert _RowFormatter().format(card, v=Decimal(A)) == f"{A} {A:,} {A:,} {A:,}.00"
    assert _RowFormatter().format("{v:,.0f} {v:.1%}", v=0.5) == "0 50.0%"


def test_blocks_and_dropdowns():
    df = pd.DataFrame({"id": pd.array([A, None], dtype="Int64"), "n": [1, 2]})
    assert data_payload(df) == {"columns": ["id", "n"], "rows": [[str(A), 1], [None, 2]]}
    assert data_payload({"id": A}) == {"id": A}                # a module's own JSON passes as it wrote it
    block = InputSelectBlock.__new__(InputSelectBlock)
    block.config, block.result, block.tile_id = {"input_id": "i"}, {"options": [A, {"value": B, "label": "b"}, 7], "value": B}, "t"
    shown = json.dumps(block.render().to_plotly_json(), default=lambda o: o.to_plotly_json())
    values = [json.loads(v) for v in re.findall(r'"value": ("[^"]*"|\d+)', shown)]
    assert values == [str(A), str(B), "7", str(B)]             # all text, so that `IN :ids` compares one type
    block.result = {"options": [1, {"value": 2, "label": "b"}], "value": 2}
    shown = json.dumps(block.render().to_plotly_json(), default=lambda o: o.to_plotly_json())
    assert re.findall(r'"value": ("[^"]*"|\d+)', shown) == ["1", "2", "2"]
