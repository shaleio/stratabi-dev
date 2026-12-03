# stratabi/core/projection.py
"""Which columns of a tile's result its block reads, so the loader can skip the rest.

A plotly / plotly_resampler figure reads exactly the columns it names as "@column"; a table
reads the fields of its column definitions. Reading only those from a parquet result skips the
bytes and the memory of every other column: the 5M-row stress result spent most of both on a
text column no chart drew.

None means "read every column". It is the answer whenever the block could reach a column it
does not name: a table without column definitions (it shows every column), a column definition
with anything that runs in the browser (value getters, renderers, groups), and every other block
type.
"""

from __future__ import annotations

import re
from typing import Any

_FIGURE_BLOCKS = ("plotly", "plotly_resampler")
# "@column[0]" names a column too (one of its values).
_INDEXED = re.compile(r"^(?P<col>.+)\[-?\d+\]$")

# Column definition keys that only lay out or sort the column named by "field". Any other key
# (valueGetter, cellRenderer, tooltipField, children, ...) may read other fields of the row.
_TABLE_COLUMN_KEYS = frozenset({
    "field", "headerName", "headerTooltip", "headerClass", "cellClass", "type", "cellDataType",
    "width", "minWidth", "maxWidth", "initialWidth", "flex", "initialFlex",
    "hide", "initialHide", "pinned", "initialPinned", "lockPinned", "lockPosition", "lockVisible",
    "sortable", "sort", "initialSort", "sortIndex", "initialSortIndex", "unSortIcon",
    "filter", "floatingFilter", "resizable", "suppressMovable", "suppressSizeToFit",
    "wrapText", "autoHeight", "wrapHeaderText", "autoHeaderHeight", "editable",
    "format",   # a named format (schema 1.12.0), turned into a fixed formatter of this column only
})

# Grid option names that are row callbacks (getRowId, isRowSelectable, processCellForClipboard, ...).
_GRID_CALLBACK_PREFIXES = ("get", "is", "process", "post")


def columns_for_block(block: Any) -> list[str] | None:
    """The result columns `block` reads, or None for all of them."""
    if not isinstance(block, dict):
        return None
    config = block.get("config") or {}
    if isinstance(config, dict) and isinstance(config.get("extension"), dict):
        # An external block draws whatever it was given - unless the tile downsamples its rows
        # (config.downsample, schema 1.16.0): then it is given x and the y columns only.
        spec = downsample_spec(block)
        return [spec["x"], *[c for c in spec["y"] if c != spec["x"]]] if spec else None
    if not isinstance(config, dict):
        return None
    btype = block.get("type")
    if btype in _FIGURE_BLOCKS:
        return _figure_columns(config)
    if btype == "table":
        return _table_columns(config)
    if btype == "markdown" and config.get("template"):
        from stratabi.blocks.markdown import template_fields
        return template_fields(config["template"]) or None
    return None


def _figure_columns(config: dict) -> list[str] | None:
    figure = config.get("figure")
    if not figure:
        return None
    names: set[str] = set()
    # The block binds the figure with its template applied (plotly_utils.apply_plotly_template).
    # A template given inline is scanned too; one named by ?source is not resolved here (that is a
    # lookup per call): templates style a figure and do not name result columns.
    for spec in (figure, config.get("template"), config.get("theme")):
        _collect_refs(spec, names)
    # No "@column" at all: the figure binds nothing, but an empty result still says "No rows
    # returned." - which needs the rows, so keep the plain read.
    return sorted(names) or None


def _collect_refs(obj: Any, names: set[str]) -> None:
    """Every column the binder may read (core/binder.py): "@column" strings (values, not keys),
    "@column[i]" (both spellings kept: a column may literally be named "x[0]"), and the columns a
    trace's split_by / transforms name with or without "@"."""
    if isinstance(obj, str):
        if obj.startswith("@"):
            names.add(obj[1:])
            m = _INDEXED.match(obj[1:])
            if m:
                names.add(m.group("col"))
    elif isinstance(obj, dict):
        if isinstance(obj.get("split_by"), str):
            names.add(obj["split_by"].lstrip("@"))
        for t in obj.get("transforms") or [] if isinstance(obj.get("transforms"), list) else []:
            if isinstance(t, dict):
                for key in ("target", "groups"):
                    if isinstance(t.get(key), str):
                        names.add(t[key].lstrip("@"))
                for a in t.get("aggregations") or []:
                    if isinstance(a, dict) and isinstance(a.get("target"), str):
                        names.add(a["target"].lstrip("@"))
        for value in obj.values():
            _collect_refs(value, names)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_refs(item, names)


def figure_filters(block: Any) -> list[list[dict]] | None:
    """What a chart's filters let the loader skip (core/big_results.filter_expression): per trace,
    the filter transforms it applies before anything else changes its rows (a sort or a split does
    not change which rows pass a filter; an aggregate does), each with the trace's own "@column"
    attributes so a target like "x" resolves as the binder resolves it. None when nothing may be
    skipped: not a chart, a trace without such a filter (it draws every row), or a column bound
    outside the traces (a layout "@col[0]" reads the unfiltered rows)."""
    if not isinstance(block, dict) or block.get("type") not in _FIGURE_BLOCKS:
        return None
    config = block.get("config") or {}
    figure = config.get("figure") if isinstance(config, dict) else None
    if not isinstance(figure, dict) or not isinstance(figure.get("data"), list) or not figure["data"]:
        return None
    outside: set[str] = set()
    for spec in ({k: v for k, v in figure.items() if k != "data"}, config.get("template"), config.get("theme")):
        _collect_refs(spec, outside)
    if outside:
        return None
    out = []
    for trace in figure["data"]:
        if not isinstance(trace, dict) or not isinstance(trace.get("transforms") or [], list):
            return None
        attrs = {k: v[1:] for k, v in trace.items() if isinstance(v, str) and v.startswith("@")}
        filters = []
        for t in trace.get("transforms") or []:
            if not isinstance(t, dict) or t.get("enabled") is False:
                continue
            if t.get("type") == "filter":
                filters.append({"target": t.get("target", "x"), "operation": t.get("operation", "="),
                                "value": t.get("value"), "attrs": attrs})
            elif t.get("type") not in ("sort", "groupby"):
                break
        if not filters:
            return None
        out.append(filters)
    return out


def downsample_spec(block: Any) -> dict | None:
    """An external block tile's `config.downsample` (dashboard schema 1.16.0), checked: {x, y,
    max_points}; None without one."""
    config = (block or {}).get("config") if isinstance(block, dict) else None
    spec = config.get("downsample") if isinstance(config, dict) else None
    if not isinstance(spec, dict) or not isinstance(spec.get("x"), str) or not spec["x"]:
        return None
    ys = spec.get("y")
    ys = [ys] if isinstance(ys, str) else ys
    if not isinstance(ys, list) or not ys or not all(isinstance(c, str) and c for c in ys):
        return None
    try:
        max_points = int(spec.get("max_points") or DEFAULT_EXTERNAL_MAX_POINTS)
    except (TypeError, ValueError):
        max_points = DEFAULT_EXTERNAL_MAX_POINTS
    return {"x": spec["x"], "y": list(dict.fromkeys(ys)), "max_points": max(100, max_points)}


DEFAULT_EXTERNAL_MAX_POINTS = 20_000


def table_page_rows(block: Any) -> int | None:
    """A table's row limit (config.max_rows, else STRATABI_TABLE_MAX_ROWS, 100,000): a result with
    more rows is paged from S3 instead of loaded. None for other blocks and for "no limit" (0)."""
    import os

    if not isinstance(block, dict) or block.get("type") != "table":
        return None
    config = block.get("config") or {}
    raw = config.get("max_rows") if isinstance(config, dict) else None
    if raw is None:
        raw = os.getenv("STRATABI_TABLE_MAX_ROWS", "100000")
    try:
        rows = max(0, int(raw))
    except (TypeError, ValueError):
        rows = 100_000
    return rows or None


def load_options(block: Any) -> dict:
    """How to load a result for `block`: the columns it reads, the rows a table takes at once
    (beyond that it pages), and the filters a chart applies to every trace."""
    return {"columns": columns_for_block(block), "page_rows": table_page_rows(block),
            "trace_filters": figure_filters(block)}


def _plain(value: Any) -> bool:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return True
    return isinstance(value, list) and all(isinstance(v, (str, int, float, bool)) for v in value)


def _plain_column_def(definition: Any) -> bool:
    return (isinstance(definition, dict)
            and all(key in _TABLE_COLUMN_KEYS and _plain(value) for key, value in definition.items()))


def _table_columns(config: dict) -> list[str] | None:
    defs = config.get("column_defs")
    if not isinstance(defs, list) or not defs:
        return None  # no definitions: the table shows every column
    if not all(_plain_column_def(d) and isinstance(d.get("field"), str) and d["field"] for d in defs):
        return None
    default = config.get("default_col_def") or {}
    if not (isinstance(default, dict) and all(k in _TABLE_COLUMN_KEYS and _plain(v)
                                              for k, v in default.items())):
        return None
    options = config.get("dash_grid_options") or {}
    if not isinstance(options, dict):
        return None
    for key, value in options.items():
        if not _plain(value) or str(key).startswith(_GRID_CALLBACK_PREFIXES):
            return None
    fields: list[str] = []
    for d in defs:
        # AG Grid reads "a.b" as row.a.b (a struct column "a") unless dot notation is off, and
        # the result may instead hold a column literally named "a.b": keep both.
        for name in (d["field"], d["field"].split(".", 1)[0]):
            if name not in fields:
                fields.append(name)
    return fields
