"""Whole numbers a browser cannot hold.

JSON carries 1234567890123456789 exactly, but JavaScript reads every number as a double: beyond 2^53 whole numbers
round, silently, and two different ids show as the same one. Where a result goes to the browser to be read (a table, a
block's data, a chart's labels, a dropdown's values), a column with such a number goes as text, all of it, so that its
values stay comparable. Where it is drawn (a chart's axis) it stays a number: an axis shows far fewer digits.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

LIMIT = 2 ** 53


def beyond(value: Any) -> bool:
    """Whether a browser would round this whole number (or the whole part of this decimal)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return not -LIMIT <= value <= LIMIT
    return isinstance(value, Decimal) and value.is_finite() and not -LIMIT <= value <= LIMIT


def text(value: Any) -> Any:
    """One value as a browser can show it: text when it would be rounded, else as it is."""
    return _digits(value) if beyond(value) else value


def texts(values: list) -> list:
    """Several values that belong together (a dropdown's): all their numbers as text when one is too long, so that
    they stay comparable with each other, and in a query."""
    if not any(beyond(v) for v in values):
        return values
    return [_digits(v) if isinstance(v, (int, Decimal)) and not isinstance(v, bool) else v for v in values]


def _digits(value: Any) -> str:
    return format(value, "f") if isinstance(value, Decimal) else str(value)


def is_long(series) -> bool:
    """Whether a column holds a whole number beyond 2^53."""
    import pandas as pd

    if pd.api.types.is_bool_dtype(series.dtype):
        return False
    if pd.api.types.is_integer_dtype(series.dtype):
        present = series.dropna()
        return bool(len(present)) and (beyond(int(present.max())) or beyond(int(present.min())))
    return series.dtype == object and any(beyond(v) for v in series if not isinstance(v, str))


def column_text(series):
    """A column's values as text, every digit kept; a missing value stays missing."""
    import pandas as pd

    if pd.api.types.is_integer_dtype(series.dtype):
        return pd.Series([None if v is pd.NA else str(v) for v in series.tolist()], index=series.index, dtype=object)

    def one(value):
        if isinstance(value, str) or isinstance(value, (dict, list, tuple)):
            return value
        return None if pd.isna(value) else _digits(value)
    return pd.Series([one(v) for v in series.astype(object)], index=series.index, dtype=object)


def for_browser(df):
    """(the dataframe with its long columns as text, their positions). The same dataframe when it has none."""
    long = [i for i in range(df.shape[1]) if is_long(df.iloc[:, i])]     # by position: two columns may share a name
    if long:
        df = df.copy(deep=False)
        for i in long:
            df.isetitem(i, column_text(df.iloc[:, i]))
    return df, long


# --------------------------------------------------------------------------------------------- #
# Reading: pandas has no missing value in a plain whole-number column, so beside one it makes the
# column floats, and a number beyond 2^53 is rounded before any browser sees it. Int64 has one.
# Only those columns change: everything else keeps the type it always had.
# --------------------------------------------------------------------------------------------- #
def _int64(chunked):
    import pandas as pd
    import pyarrow as pa

    return (pd.UInt64Dtype() if pa.types.is_uint64(chunked.type) else pd.Int64Dtype()).__from_arrow__(chunked)


def _rounds(column) -> bool:
    """Whether this Arrow column would lose digits as floats."""
    import pyarrow as pa
    import pyarrow.compute as pc

    if not (pa.types.is_int64(column.type) or pa.types.is_uint64(column.type)) or not column.null_count:
        return False
    ends = pc.min_max(column)
    return any(beyond(ends[side].as_py()) for side in ("min", "max") if ends[side].is_valid)


def _put(df, name: str, values) -> None:
    import pandas as pd

    df.isetitem(list(df.columns).index(name), pd.Series(values, index=df.index))


def frame(table, **options):
    """An Arrow table as a dataframe (`to_pandas`), long whole numbers beside missing values kept."""
    kept = {name: _int64(table.column(i)) for i, name in enumerate(table.column_names) if _rounds(table.column(i))}
    df = table.to_pandas(**options)
    for name, values in kept.items():
        if name in df.columns:
            _put(df, name, values)
    return df


def records(rows: list):
    """JSON rows as a dataframe, long whole numbers beside missing values kept."""
    import pandas as pd

    df = pd.DataFrame(rows)
    for name in _rounded(df) if all(isinstance(r, dict) for r in rows) else ():
        values = [r.get(name) for r in rows]
        if all(v is None or (isinstance(v, int) and not isinstance(v, bool)) for v in values):
            try:
                _put(df, name, pd.array([pd.NA if v is None else v for v in values], dtype="Int64"))
            except OverflowError:
                _put(df, name, [None if v is None else str(v) for v in values])
    return df


def _rounded(df) -> list:
    """The float columns that may be whole numbers read beside a missing value."""
    return [c for c in df.columns if df[c].ndim == 1 and df[c].dtype == "float64" and df[c].hasnans
            and df[c].abs().max() >= LIMIT]


def reread_parquet(df, source, schema):
    """`df` as pandas read it from a Parquet `source`, with the columns that lost digits read again. `schema` gives
    the file's Arrow schema, asked only when there may be one."""
    names = _rounded(df)
    if names:
        import pyarrow as pa
        import pyarrow.parquet as pq

        types = {f.name: f.type for f in schema()}
        names = [c for c in names if c in types and (pa.types.is_int64(types[c]) or pa.types.is_uint64(types[c]))]
    if names:
        table = pq.read_table(source, columns=names)
        for name in names:
            _put(df, name, _int64(table.column(name)))
    return df


def reread_csv(df, source):
    """The same for CSV text, where only the digits tell: a column written in digits alone is whole numbers."""
    import pandas as pd

    for name in _rounded(df):
        source.seek(0)
        try:
            again = pd.read_csv(source, usecols=[name], dtype=str)[name]
        except ValueError:      # a second column of that name, which pandas renamed
            continue
        if not again.dropna().str.fullmatch(r"\s*[+-]?[0-9]+\s*").all():
            continue            # fractions or exponents: floats they are
        try:
            _put(df, name, pd.array([pd.NA if pd.isna(v) else int(v) for v in again], dtype="Int64"))
        except OverflowError:   # more than 64 bits: the text itself
            _put(df, name, again)
    return df
