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
    if not isinstance(config, dict) or isinstance(config.get("extension"), dict):
        return None  # an external block draws whatever it was given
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
