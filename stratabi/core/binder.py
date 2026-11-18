# stratabi/binder.py

import numpy as np
import pandas as pd


class BindError(Exception):
    pass


def bind_dataframe(obj, df: pd.DataFrame):
    """
    Recursively bind @column references in a Plotly figure spec
    to values from a pandas DataFrame.

    Columns become NumPy arrays (numbers, booleans, timestamps), never per-value Python objects:
    Dash serializes arrays with orjson. Turning 5M values into Python objects and timestamps into
    strings was a 21 s / +1.4 GiB step at 5M points. Text columns
    stay lists.
    """

    if isinstance(obj, str):
        if obj.startswith("@"):
            col = obj[1:]
            if col not in df.columns:
                raise BindError(f"Column '{col}' not found in DataFrame")

            return column_values(df[col])

        return obj

    elif isinstance(obj, dict):
        return {
            key: bind_dataframe(value, df)
            for key, value in obj.items()
        }

    elif isinstance(obj, list):
        return [
            bind_dataframe(item, df)
            for item in obj
        ]

    elif isinstance(obj, tuple):
        return tuple(
            bind_dataframe(item, df)
            for item in obj
        )

    else:
        # ints, floats, bools, None, etc.
        return obj


def column_values(series: pd.Series):
    """A bound column as Plotly should get it: a NumPy array (numbers, booleans, timestamps), or -
    for text - a list, which cannot be zero-copy anyway."""
    if isinstance(series.dtype, pd.DatetimeTZDtype):
        series = series.dt.tz_localize(None)            # wall time, as the old string binding showed
    if pd.api.types.is_datetime64_any_dtype(series):
        return coarsest_datetimes(series.to_numpy(dtype="datetime64[ns]"))
    if pd.api.types.is_bool_dtype(series) and not series.hasnans:
        return series.to_numpy(dtype=bool)
    if pd.api.types.is_numeric_dtype(series):
        if series.hasnans or not isinstance(series.dtype, np.dtype):   # nullable Int64 / Float64 with NA
            return series.to_numpy(dtype="float64", na_value=np.nan)
        return series.to_numpy()
    return series.tolist()


def coarsest_datetimes(values: np.ndarray) -> np.ndarray:
    """Timestamps at the coarsest unit that loses nothing (whole seconds -> seconds, ...). Plotly
    writes a datetime64 array at its own unit, so nanosecond timestamps would cost nine extra
    characters per point ("...:00.000000000") for nothing."""
    ns = values.astype("datetime64[ns]")
    ticks = ns.view(np.int64)[~np.isnat(ns)]
    for unit, step in (("s", 1_000_000_000), ("ms", 1_000_000), ("us", 1_000)):
        if not len(ticks) or not (ticks % step).any():
            return ns.astype(f"datetime64[{unit}]")
    return ns
