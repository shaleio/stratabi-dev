# stratabi/binder.py

import re
from decimal import Decimal
from copy import deepcopy

import numpy as np
import pandas as pd

from stratabi.core import exact


class BindError(Exception):
    pass


# "@column[0]" / "@column[-1]": one value of a column (the first row, the last row).
_INDEXED = re.compile(r"^(?P<col>.+)\[(?P<idx>-?\d+)\]$")
MAX_SPLIT_GROUPS = 60


def bind_dataframe(obj, df: pd.DataFrame, _memo: dict | None = None, _shown: bool = False):
    """
    Recursively bind @column references in a Plotly figure spec
    to values from a pandas DataFrame.

    Columns become NumPy arrays (numbers, booleans, timestamps), never per-value Python objects:
    Dash serializes arrays with orjson. Turning 5M values into Python objects and timestamps into
    strings was a 21 s / +1.4 GiB step at 5M points. Text columns
    stay lists.

    "@column[i]" binds one value (row i; -1 is the last row) as a plain number / string - what a
    KPI's indicator `value`, a delta `reference` or an annotation needs.

    Under an attribute that is read and not drawn (_SHOWN: labels, hover text, customdata), a whole number too long for
    a browser is text, so every digit shows (core/exact.py).

    _memo (bind_figure): columns already converted in this bind, so traces sharing a column (every
    series against one time column) share one array instead of converting it again each.
    """

    if isinstance(obj, str):
        if obj.startswith("@"):
            return _bind_shown(obj[1:], df, _memo) if _shown else _bind_ref(obj[1:], df, _memo)
        return obj

    elif isinstance(obj, dict):
        return {
            key: bind_dataframe(value, df, _memo, _shown or key in _SHOWN)
            for key, value in obj.items()
        }

    elif isinstance(obj, list):
        return [
            bind_dataframe(item, df, _memo, _shown)
            for item in obj
        ]

    elif isinstance(obj, tuple):
        return tuple(
            bind_dataframe(item, df, _memo, _shown)
            for item in obj
        )

    else:
        # ints, floats, bools, None, etc.
        return obj


# Figure attributes a person reads (or a click hands back), as opposed to those that place or size a mark.
_SHOWN = frozenset({"text", "hovertext", "texttemplate", "customdata", "meta", "label", "labels", "ids", "parents", "name",
                    "title", "ticktext", "header", "cells"})


def _bind_shown(name: str, df: pd.DataFrame, memo: dict | None = None):
    if name in df.columns:
        # One conversion per column and bind: a large chart may show the same ids in its text and its customdata.
        key = (id(df), name, "shown")
        hit = memo.get(key) if memo is not None else None
        if hit is None:
            hit = (df, exact.column_text(df[name]).tolist() if exact.is_long(df[name]) else None)
            if memo is not None:
                memo[key] = hit
        if hit[1] is not None:
            return hit[1]
    bound = _bind_ref(name, df, memo)
    return exact.text(bound) if isinstance(bound, (int, Decimal)) else bound


def _bind_ref(name: str, df: pd.DataFrame, memo: dict | None = None):
    if name in df.columns:
        if memo is None:
            return column_values(df[name])
        hit = memo.get((id(df), name))
        if hit is not None and hit[0] is df:
            return hit[1]
        values = column_values(df[name])
        memo[(id(df), name)] = (df, values)
        return values
    m = _INDEXED.match(name)
    if m and m.group("col") in df.columns:
        col, idx = m.group("col"), int(m.group("idx"))
        if not -len(df) <= idx < len(df):
            raise BindError(f"Row {idx} of column '{col}' does not exist (the result has {len(df)} rows)")
        return native(df[col].iloc[idx])
    raise BindError(f"Column '{name}' not found in DataFrame")


def native(value):
    """One cell as JSON-friendly Python: numbers, strings, ISO timestamps, None for missing."""
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, pd.Timestamp):
        return None if pd.isna(value) else value.isoformat()
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and value != value:   # NaN
        return None
    return value


# --------------------------------------------------------------------------------------------- #
# Figures: one trace per group, filters, aggregation - so a long-format query result (one row per
# entity per time) can feed a multi-series chart.
# --------------------------------------------------------------------------------------------- #
def bind_figure(spec, df: pd.DataFrame):
    """Bind a Plotly figure spec to a dataframe. Beyond bind_dataframe, a trace may carry:

      "split_by": "well_id"     one trace per distinct value of that column (named after it)
      "transforms": [...]       Plotly's filter / groupby / aggregate / sort transforms, applied here
                                (Plotly itself no longer runs them)

    and an indicator trace's `value` / `delta.reference` / `gauge.threshold.value` bound to a whole
    column takes that column's last value."""
    if not isinstance(spec, dict) or not isinstance(spec.get("data"), list):
        return bind_dataframe(spec, df)
    memo: dict = {}
    bound = bind_dataframe({k: v for k, v in spec.items() if k != "data"}, df, memo)
    traces = []
    for trace in spec["data"]:
        for trace_spec, trace_df in _expand_trace(trace, df):
            made = _scale_bubbles(_scalarize_indicator(bind_dataframe(trace_spec, trace_df, memo)))
            traces.append(_categories(made, trace_spec, trace_df, spec.get("layout"), memo))
    bound["data"] = traces
    return bound


def _categories(made, trace, df: pd.DataFrame, layout, memo: dict):
    """On an axis the figure declares as categories, a long id is a name and not a place: every digit counts."""
    if isinstance(trace, dict) and isinstance(layout, dict):
        for attr in ("x", "y"):
            ref, axis = trace.get(attr), str(trace.get(f"{attr}axis") or attr)
            declared = layout.get(f"{attr}axis{axis[1:]}")
            if isinstance(ref, str) and ref.startswith("@") and isinstance(declared, dict) \
                    and declared.get("type") in ("category", "multicategory"):
                made[attr] = _bind_shown(ref[1:], df, memo)
    return made


_BUBBLE_MAX_PX = 40


def _scale_bubbles(trace):
    """Marker sizes bound to a column are in the data's units, which the author cannot know when
    choosing marker.sizeref: units in the thousands with sizeref 0.02 make bubbles hundreds of
    pixels wide. When no sizeref is given, or the given one would make the largest bubble under 4
    or over 80 px, scale it so the largest is about 40 px (Plotly's own formula)."""
    marker = trace.get("marker") if isinstance(trace, dict) else None
    sizes = marker.get("size") if isinstance(marker, dict) else None
    if not isinstance(sizes, np.ndarray) or not sizes.size or not np.issubdtype(sizes.dtype, np.number):
        return trace
    biggest = float(np.nanmax(np.abs(sizes))) if np.isfinite(sizes).any() else 0.0
    if biggest <= 0:
        return trace
    area = marker.get("sizemode") == "area"
    ref = marker.get("sizeref")
    if isinstance(ref, (int, float)) and ref > 0:
        px = (biggest / ref) ** 0.5 if area else biggest / ref
        if 4 <= px <= 80:
            return trace
    marker["sizeref"] = (2.0 * biggest / _BUBBLE_MAX_PX ** 2) if area else biggest / _BUBBLE_MAX_PX
    marker.setdefault("sizemin", 4)
    return trace


def _column(ref, df: pd.DataFrame, trace: dict | None = None, what: str = "column") -> str:
    """A column named by "@col", "col", or a trace attribute whose value is "@col" ("x", "y")."""
    if not isinstance(ref, str) or not ref:
        raise BindError(f"{what} must name a column ('@column')")
    name = ref[1:] if ref.startswith("@") else ref
    if name in df.columns:
        return name
    if trace is not None and isinstance(trace.get(name), str) and trace[name].startswith("@"):
        attr = trace[name][1:]
        if attr in df.columns:
            return attr
    raise BindError(f"Column '{name}' not found in DataFrame")


def _coerce(value, series: pd.Series):
    """A filter's value as the column's kind: JSON often holds a number, or a date, as text."""
    if series.dtype == object:
        present = series.dropna()
        first = present.iloc[0] if len(present) else None
    else:
        first = None
    if isinstance(value, str):
        if pd.api.types.is_datetime64_any_dtype(series):
            return pd.Timestamp(value)
        if pd.api.types.is_bool_dtype(series) or isinstance(first, bool):
            return {"true": True, "false": False}.get(value.strip().lower(), value)
        if pd.api.types.is_numeric_dtype(series):
            try:
                return int(value)
            except ValueError:
                try:
                    return float(value)
                except ValueError:
                    return value
        if isinstance(first, Decimal):
            try:
                return Decimal(value)
            except ArithmeticError:
                return value
    elif isinstance(value, (int, float)) and not isinstance(value, bool) and isinstance(first, str):
        return str(value)
    return value


def _filter(df: pd.DataFrame, t: dict, trace: dict) -> pd.DataFrame:
    col = _column(t.get("target", "x"), df, trace, "filter target")
    s, op, value = df[col], t.get("operation", "="), t.get("value")
    if op in ("{}", "}{"):
        values = [_coerce(v, s) for v in (value if isinstance(value, list) else [value])]
        mask = s.isin(values)
        return df[mask if op == "{}" else ~mask]
    if op in ("[]", "()", "[)", "(]"):
        if not (isinstance(value, list) and len(value) == 2):
            raise BindError(f"filter '{op}' needs a [low, high] value")
        lo, hi = (_coerce(v, s) for v in value)
        lower = s >= lo if op[0] == "[" else s > lo
        upper = s <= hi if op[1] == "]" else s < hi
        return df[lower & upper]
    if isinstance(value, list):
        raise BindError(f"filter '{op}' takes one value (use '{{}}' for a list of values)")
    value = _coerce(value, s)
    ops = {"=": s.__eq__, "!=": s.__ne__, "<": s.__lt__, "<=": s.__le__, ">": s.__gt__, ">=": s.__ge__}
    if op not in ops:
        raise BindError(f"filter operation '{op}' is not supported (=, !=, <, <=, >, >=, {{}}, }}{{, [], ())")
    return df[_mask(ops[op](value), op == "!=")]


def _mask(found: pd.Series, missing: bool) -> pd.Series:
    """Which rows a comparison keeps. On a nullable column it answers NA beside a missing value, which pandas takes
    for False; a missing value is unequal to anything, as on a float or text column."""
    return found.fillna(missing).astype(bool) if isinstance(found.dtype, pd.BooleanDtype) else found


_AGG = {"count": "count", "sum": "sum", "avg": "mean", "mean": "mean", "median": "median", "min": "min",
        "max": "max", "first": "first", "last": "last", "stddev": "std"}


def _aggregate(df: pd.DataFrame, t: dict, trace: dict) -> pd.DataFrame:
    group = _column(t.get("groups", "x"), df, trace, "aggregate groups")
    specs = {}
    for a in t.get("aggregations") or []:
        if a.get("enabled") is False:
            continue
        func = _AGG.get(str(a.get("func", "first")).lower())
        if func is None:
            raise BindError(f"aggregate func '{a.get('func')}' is not supported ({', '.join(sorted(_AGG))})")
        col = _column(a.get("target"), df, trace, "aggregate target")
        if col != group:
            specs[col] = func
    if not specs:
        raise BindError("aggregate needs aggregations: [{target, func}]")
    long = {c: "float64" for c, func in specs.items() if func == "sum" and pd.api.types.is_integer_dtype(df[c]) and exact.is_long(df[c])}
    if long:        # their sum can pass 64 bits, which wrap around to a wrong number; a chart needs no 19th digit
        df = df.astype(long)
    return df.groupby(group, sort=False, dropna=False).agg(specs).reset_index()


def _sort(df: pd.DataFrame, t: dict, trace: dict) -> pd.DataFrame:
    col = _column(t.get("target", "x"), df, trace, "sort target")
    return df.sort_values(col, ascending=str(t.get("order", "ascending")).lower() != "descending",
                          kind="stable")


def _merge(base: dict, extra: dict) -> dict:
    out = deepcopy(base)
    for k, v in (extra or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _expand_trace(trace, df: pd.DataFrame) -> list:
    """(trace spec, the rows it binds to) pairs: one, or one per group."""
    if not isinstance(trace, dict):
        return [(trace, df)]
    trace = dict(trace)
    transforms = trace.pop("transforms", None) or []
    split = trace.pop("split_by", None)
    if not isinstance(transforms, list):
        raise BindError("transforms must be a list")
    styles = {}
    for t in transforms:
        if not isinstance(t, dict) or t.get("enabled") is False:
            continue
        kind = t.get("type")
        if kind == "filter":
            df = _filter(df, t, trace)
        elif kind == "sort":
            df = _sort(df, t, trace)
        elif kind == "aggregate":
            df = _aggregate(df, t, trace)
        elif kind == "groupby":
            if split is not None:
                raise BindError("a trace takes one groupby (or split_by)")
            split = t.get("groups")
            styles = {str(s.get("target")): s.get("value") or {} for s in t.get("styles") or [] if isinstance(s, dict)}
        else:
            raise BindError(f"transform type '{kind}' is not supported (filter, groupby, aggregate, sort; "
                            "or split_by on the trace)")
    if split is None:
        return [(trace, df)]
    col = _column(split, df, trace, "split_by")
    groups = list(dict.fromkeys(df[col].tolist()))
    if len(groups) > MAX_SPLIT_GROUPS:
        raise BindError(f"split_by '{col}' makes {len(groups)} series (at most {MAX_SPLIT_GROUPS}); "
                        "filter the rows or aggregate first")
    out, base_name = [], trace.get("name")
    for g in groups:
        blank = g is None or g is pd.NA or g is pd.NaT or (isinstance(g, float) and g != g)
        rows = df[df[col].isna()] if blank else df[df[col] == g]
        label = "(blank)" if blank else str(native(g))
        style = styles.get(label) or (styles.get(label.lower()) if isinstance(g, bool) else None) or {}
        spec = _merge(trace, style)
        if "name" not in style:
            spec["name"] = f"{label} · {base_name}" if base_name else label
        spec.setdefault("legendgroup", label)
        out.append((spec, rows))
    return out


_INDICATOR_SCALARS = (("value",), ("delta", "reference"), ("gauge", "threshold", "value"))


def _scalarize_indicator(trace):
    """An indicator shows one number. Bound to a whole column it shows that column's last value."""
    if not (isinstance(trace, dict) and trace.get("type") == "indicator"):
        return trace
    for path in _INDICATOR_SCALARS:
        holder = trace
        for key in path[:-1]:
            holder = holder.get(key) if isinstance(holder, dict) else None
        if isinstance(holder, dict) and isinstance(holder.get(path[-1]), (np.ndarray, list, tuple)):
            values = holder[path[-1]]
            holder[path[-1]] = native(values[-1]) if len(values) else None
    return trace


def column_values(series: pd.Series):
    """A bound column as Plotly should get it: a NumPy array (numbers, booleans, timestamps), or -
    for text - a list, which cannot be zero-copy anyway."""
    if isinstance(series.dtype, pd.DatetimeTZDtype):
        series = series.dt.tz_localize(None)            # wall time, as the old string binding showed
    if pd.api.types.is_datetime64_any_dtype(series):
        # At the unit the column has (pandas keeps Arrow's datetime64[us]): no copy before the
        # coarsening, which makes the one copy a long time column needs.
        values = series.to_numpy()
        if not (isinstance(values, np.ndarray) and values.dtype.kind == "M"):
            values = series.to_numpy(dtype="datetime64[ns]")
        return coarsest_datetimes(values)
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
    unit = np.datetime_data(values.dtype)[0]
    if unit not in _UNITS:
        values, unit = values.astype("datetime64[ns]"), "ns"
    ticks = values.view(np.int64)
    missing = np.isnat(values)
    if missing.any():
        ticks = ticks[~missing]
    have = _UNITS.index(unit)
    for i, coarser in enumerate(_UNITS[:have]):
        if not _any_remainder(ticks, 1000 ** (have - i)):
            return values.astype(f"datetime64[{coarser}]")
    return values


_UNITS = ("s", "ms", "us", "ns")      # coarse to fine, each 1,000 times the next


def _any_remainder(ticks: np.ndarray, step: int, chunk: int = 1 << 20) -> bool:
    """Whether any tick is not a multiple of `step`; a million at a time, so a long column needs no
    full-length temporary and a fine-grained one stops at its first chunk."""
    for lo in range(0, len(ticks), chunk):
        if (ticks[lo:lo + chunk] % step).any():
            return True
    return False
