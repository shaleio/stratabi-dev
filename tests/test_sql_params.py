"""SQL :params become quoted literals safely (fixed in 1.9.4).

Before, runner._prepare_sql substituted each param over the whole SQL in turn, values included, then resolved
source macros over the result: a value containing ':other' got the other param's literal inside its quotes (two
values could break out of the literal), a backslash in a value was read as a regex escape, and a
'!parquet("s3://...")' typed into an input was resolved as a macro (a Glue table created over that location).
"""
import os
import sys

import pytest

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]

from stratabi.core import runner  # noqa: E402

SQL = "SELECT * FROM t WHERE note = :a AND region = :b"
PARAMS = {"a": "a", "b": "b"}


class _Resolver:
    """Stands in for SourceMacroResolver: records the SQL it is given, replaces a known macro, no AWS."""

    seen: list = []

    def __init__(self, database=None):
        pass

    def resolve(self, sql, ensure_tables=True):
        _Resolver.seen.append(sql)
        out = sql.replace("!parquet('s3://bucket/sales/')", "stratabi.__src_sales")

        class _Result:
            resolved_sql = out

        return _Result()


@pytest.fixture(autouse=True)
def _fake_resolver(monkeypatch):
    _Resolver.seen = []
    monkeypatch.setattr(runner, "SourceMacroResolver", _Resolver)


def prepare(sql, params, values):
    return runner._prepare_sql(sql, params, {"inputs": values})


def test_a_value_containing_another_params_name_stays_text():
    out = prepare(SQL, PARAMS, {"a": "see :b here", "b": "north"})
    assert out == "SELECT * FROM t WHERE note = 'see :b here' AND region = 'north'"


def test_two_values_cannot_break_out_of_their_literals():
    out = prepare(SQL, PARAMS, {"a": "z:b", "b": " OR 1=1 OR note = "})
    assert out == "SELECT * FROM t WHERE note = 'z:b' AND region = ' OR 1=1 OR note = '"


def test_the_order_params_are_listed_in_does_not_matter():
    values = {"a": "x :b y", "b": "p :a q"}
    one = prepare(SQL, {"a": "a", "b": "b"}, values)
    other = prepare(SQL, {"b": "b", "a": "a"}, values)
    assert one == other == "SELECT * FROM t WHERE note = 'x :b y' AND region = 'p :a q'"


@pytest.mark.parametrize("value", ["C:\\new\\1", "a\\nb", "x\\\\y", "\\g<0>", "tail\\"])
def test_backslashes_are_kept_as_written(value):
    assert prepare("WHERE p = :a", {"a": "a"}, {"a": value}) == f"WHERE p = '{value}'"


def test_a_macro_typed_into_an_input_is_never_resolved():
    typed = '!parquet("s3://some-bucket/some/prefix/")'
    out = prepare("SELECT 1 WHERE name = :a", {"a": "a"}, {"a": typed})
    assert out == f"SELECT 1 WHERE name = '{typed}'"
    assert _Resolver.seen == ["SELECT 1 WHERE name = :a"]   # the resolver saw the author's SQL only


def test_the_authors_macros_are_still_resolved_before_the_params():
    sql = "SELECT * FROM !parquet('s3://bucket/sales/') WHERE region = :a"
    out = prepare(sql, {"a": "a"}, {"a": "north"})
    assert out == "SELECT * FROM stratabi.__src_sales WHERE region = 'north'"


def test_literals_quoting_and_types_are_unchanged():
    sql = "WHERE n = :n AND f = :f AND ok = :ok AND s = :s AND l IN :l AND z = :z"
    params = {k: k for k in ("n", "f", "ok", "s", "l", "z")}
    out = prepare(sql, params, {"n": 3, "f": 2.5, "ok": True, "s": "O'Brien", "l": ["a", "b'c", 4], "z": False})
    assert out == "WHERE n = 3 AND f = 2.5 AND ok = TRUE AND s = 'O''Brien' AND l IN ('a', 'b''c', 4) AND z = FALSE"


def test_a_longer_name_is_not_taken_for_a_shorter_one():
    out = prepare("WHERE x = :ab AND y = :a", {"a": "a", "ab": "ab"}, {"a": "1", "ab": "2"})
    assert out == "WHERE x = '2' AND y = '1'"


def test_every_occurrence_of_a_param_is_replaced():
    assert prepare("WHERE :a = :a", {"a": "a"}, {"a": "v"}) == "WHERE 'v' = 'v'"


def test_a_missing_input_still_fails():
    with pytest.raises(ValueError, match="Missing input for SQL param: b"):
        prepare(SQL, PARAMS, {"a": "x"})


def test_a_nested_input_path_is_followed():
    out = runner._prepare_sql("WHERE r = :r", {"r": "filters.region"}, {"inputs": {"filters": {"region": "west"}}})
    assert out == "WHERE r = 'west'"


def test_the_single_param_helper_matches():
    assert runner._replace_sql_param("WHERE p = :a OR q = :ab", "a", "x:ab") == "WHERE p = 'x:ab' OR q = :ab"
