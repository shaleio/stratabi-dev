"""A synchronous Athena tile's values arrive with their types (core/athena_runner.py), so a chart draws numbers as
numbers. Needs the real pandas: in the unit suite (stubbed libraries) it is skipped; run it on its own."""
from decimal import Decimal

import pytest

pd = pytest.importorskip("pandas")
if type(pd).__name__ == "MagicMock":
    pytest.skip("needs the real pandas (run this file on its own)", allow_module_level=True)

from stratabi.core import athena_runner  # noqa: E402


def result(columns, rows):
    """What get_query_results answers: text in every cell, the types beside it, a missing value as an empty cell."""
    def cells(row):
        return {"Data": [{} if v is None else {"VarCharValue": v} for v in row]}
    first = {"ResultSet": {"Rows": [cells([n for n, _ in columns])] + [cells(r) for r in rows[:2]],
                           "ResultSetMetadata": {"ColumnInfo": [{"Name": n, "Type": t} for n, t in columns]}}}
    runner = athena_runner.AthenaRunner.__new__(athena_runner.AthenaRunner)
    runner.client = type("C", (), {"get_paginator": lambda self, _: type("P", (), {
        "paginate": lambda self, **kw: [first, {"ResultSet": {"Rows": [cells(r) for r in rows[2:]]}}]})()})()
    return runner._fetch_results("q")


def test_numbers_are_numbers_and_dates_stay_iso():
    df = result([("month", "varchar"), ("revenue", "double"), ("orders", "bigint"), ("total", "decimal"), ("late", "boolean"), ("day", "date")],
                [["2026-01", "5.551094607E7", "17071", "12.50", "true", "2026-05-10"], ["2026-02", "45.1", "3", "0.10", "false", "2026-05-11"],
                 ["2026-03", "NaN", "4", "1.00", "true", "2026-05-12"]])
    assert [str(t) for t in df.dtypes] == ["object", "float64", "int64", "object", "bool", "object"]
    assert df["revenue"][0] == 55510946.07 and pd.isna(df["revenue"][2])
    assert list(df["day"]) == ["2026-05-10", "2026-05-11", "2026-05-12"]
    assert list(df["month"]) == ["2026-01", "2026-02", "2026-03"]


def test_missing_values():
    df = result([("n", "integer"), ("x", "real"), ("b", "boolean"), ("id", "bigint"), ("s", "varchar")],
                [["1", None, None, "9007199254740993", None], [None, "2.5", "true", None, "a"]])
    assert str(df["n"].dtype) == "Int64" and df["n"][0] == 1 and pd.isna(df["n"][1])
    assert pd.isna(df["x"][0]) and df["b"][1] is True
    assert str(df["id"].dtype) == "Int64" and df["id"][0] == 9007199254740993      # a float would make it ...992


def test_long_whole_numbers_stay_exact():
    """Still numbers here; where they go to the browser they become text (core/exact.py, tests/test_exact_numbers.py)."""
    for value in ("1234567890123456789", "-9007199254740993"):
        assert list(result([("id", "bigint")], [[value], ["1"]])["id"]) == [int(value), 1]
    df = result([("id", "decimal")], [["12345678901234567890"], [None], ["1.50"]])
    assert list(df["id"].dropna()) == [Decimal("12345678901234567890"), Decimal("1.50")]
    assert str(result([("total", "decimal")], [["12.50"], [None]])["total"][0]) == "12.50"       # with its scale


def test_what_does_not_fit_or_is_not_described_stays_text():
    assert list(result([("n", "integer")], [["1"], ["x"]])["n"]) == ["1", "x"]
    assert list(result([("a", "array"), ], [["[1, 2]"]])["a"]) == ["[1, 2]"]
    assert list(result([("n", "")], [["1"]])["n"]) == ["1"]


def test_two_columns_with_one_name_and_no_rows():
    df = result([("n", "integer"), ("n", "varchar")], [["1", "one"], ["2", "two"]])
    assert list(df.iloc[:, 0]) == [1, 2] and list(df.iloc[:, 1]) == ["one", "two"]
    assert list(result([("n", "integer"), ("x", "double")], []).columns) == ["n", "x"]


def test_a_chart_gets_a_number_axis():
    from stratabi.core.binder import bind_figure
    df = result([("x", "varchar"), ("y", "double")], [["a", "52.2"], ["b", "142.3"]])
    fig = bind_figure({"data": [{"type": "bar", "x": "@x", "y": "@y"}], "layout": {}}, df)
    assert all(isinstance(float(v), float) and not isinstance(v, str) for v in fig["data"][0]["y"])


def test_filters_and_series_names_as_on_an_asynchronous_tile():
    from stratabi.core.binder import bind_figure
    df = result([("year", "integer"), ("n", "double")], [["2023", "1.5"], ["2024", "2.5"], [None, "3.5"]])

    def drawn(**t):
        fig = bind_figure({"data": [{"type": "bar", "x": "@year", "y": "@n", "transforms": [{"type": "filter", "target": "@year", **t}]}],
                           "layout": {}}, df)
        return [float(v) for v in fig["data"][0]["y"]]
    assert drawn(operation="=", value="2024") == drawn(operation="=", value=2024) == [2.5]
    assert drawn(operation="{}", value=["2023", 2024]) == [1.5, 2.5]
    assert drawn(operation=">", value="2023") == [2.5]
    ids = result([("id", "bigint"), ("n", "double")], [["1234567890123456789", "1"], ["7", "2"]])
    fig = bind_figure({"data": [{"type": "bar", "x": "@id", "y": "@n", "transforms": [{"type": "filter", "target": "@id", "operation": "=", "value": 7}]}],
                       "layout": {}}, ids)
    assert [float(v) for v in fig["data"][0]["y"]] == [2.0]
    assert drawn(operation="!=", value=2024) == [1.5, 3.5]             # a missing year is not 2024
    assert drawn(operation="}{", value=[2024]) == [1.5, 3.5] and drawn(operation="[]", value=[2023, 2024]) == [1.5, 2.5]
    named = bind_figure({"data": [{"type": "bar", "x": "@n", "y": "@n", "split_by": "year"}], "layout": {}}, df)
    assert [t["name"] for t in named["data"]] == ["2023", "2024", "(blank)"]


def test_a_block_gets_small_fractions_and_missing_values():
    from stratabi.core.external_blocks import data_payload
    df = result([("n", "integer"), ("x", "double")], [["1", "1.2E-12"], [None, "0.1"]])
    assert data_payload(df) == {"columns": ["n", "x"], "rows": [[1, 1.2e-12], [None, 0.1]]}


def test_a_card_formats_numbers_and_shows_a_dash_for_a_missing_one():
    from stratabi.blocks.markdown import _RowFormatter, _row_values
    cols = [("n", "integer"), ("x", "double"), ("id", "bigint")]
    rows = [["17071", "5.551094607E7", "1234567890123456789"], [None, None, None]]
    card = "{n:,} | {x:,.0f} | {id}"
    assert _RowFormatter().format(card, **_row_values(result(cols, rows))) == "17,071 | 55,510,946 | 1234567890123456789"
    assert _RowFormatter().format(card, **_row_values(result(cols, rows[::-1]))) == "— | — | —"


def test_the_first_row_does_not_decide_what_a_filter_compares():
    from stratabi.core.binder import bind_figure

    def kept(kind, values, value, operation="="):
        df = result([("k", kind), ("n", "integer")], [[v, str(i)] for i, v in enumerate(values)])
        fig = bind_figure({"data": [{"type": "bar", "x": "@k", "y": "@n", "transforms": [
            {"type": "filter", "target": "@k", "operation": operation, "value": value}]}], "layout": {}}, df)
        return [int(v) for v in fig["data"][0]["y"]]
    assert kept("varchar", [None, "10", "7"], 10) == [1]
    assert kept("decimal", [None, "5.00", "7.10"], "5") == [1] and kept("decimal", [None, "5.00", "7.10"], "6", ">") == [2]
    for values in (["true", "false"], [None, "true", "false"]):
        for value in (True, "true", "True"):
            assert kept("boolean", values, value) == [values.index("true")], (values, value)


def test_a_style_for_true_finds_its_series():
    from stratabi.core.binder import bind_figure
    df = result([("late", "boolean"), ("n", "integer")], [["true", "1"], ["false", "2"]])
    fig = bind_figure({"data": [{"type": "bar", "x": "@n", "y": "@n", "transforms": [{"type": "groupby", "groups": "@late", "styles": [
        {"target": "true", "value": {"marker": {"color": "red"}}}]}]}], "layout": {}}, df)
    assert [(t["name"], t.get("marker")) for t in fig["data"]] == [("True", {"color": "red"}), ("False", None)]
