"""Table block — renders a tile's dataframe result as an AG Grid data table."""
import os

import dash_ag_grid as dag
from dash import html
from stratabi.core import exact
from stratabi.core import table_pages  # noqa: F401 - registers the paged table's row callback
from stratabi.core.base import Block


# App themes that are dark; mirrors plotly_utils._DARK_THEMES. Used to pick a
# sensible default AG Grid theme when className and STRATABI_AGGRID_THEME are unset.
_DARK_THEMES = {"guildmaster", "cyborg", "darkly", "slate", "solar", "superhero", "vapor"}


def _default_aggrid_theme() -> str:
    """Default AG Grid CSS theme for table blocks. STRATABI_AGGRID_THEME overrides;
    otherwise follows the app theme: ag-theme-alpine-dark on dark themes,
    ag-theme-alpine on light themes."""
    explicit = os.getenv("STRATABI_AGGRID_THEME", "").strip()
    if explicit:
        return explicit
    theme = os.getenv("STRATABI_THEME", "guildmaster").strip().lower()
    return "ag-theme-alpine-dark" if theme in _DARK_THEMES else "ag-theme-alpine"


# column_defs[].format (dashboard schema 1.12.0): a named number / date format, turned here into
# an AG Grid valueFormatter. Only these fixed expressions are ever produced (decimals are checked
# integers), so a dashboard can format a column without writing JavaScript.
_D3 = {
    "integer": ("',.0f'", 0), "number": ("',.{n}f'", 2), "currency": ("'$,.{n}f'", 0),
    "compact": ("'.3~s'", None), "ratio": ("'.{n}%'", 1),
}
_NUMERIC_FORMATS = {"integer", "number", "currency", "compact", "ratio", "percent"}
# Formats that show every digit. d3 works on a float, so a whole number beyond 2^53 goes to the function
# that writes its digits (assets/dashAgGridFunctions.js); it arrives as text (core/exact.py).
_PREFIX = {"integer": "", "number": "", "currency": "$"}


def _value_formatter(fmt):
    """(AG Grid valueFormatter, numeric?) for a format name like "currency" or "number:1"; None
    for an unknown name."""
    if not isinstance(fmt, str):
        return None
    name, _, digits = fmt.strip().lower().partition(":")
    n = None
    if digits:
        if not digits.isdigit() or int(digits) > 6:
            return None
        n = int(digits)
    guard = "params.value == null || params.value === '' ? '' : "
    if name == "percent":     # the value is already in percent units: 36.2 -> 36.2%
        expr = f"d3.format(',.{1 if n is None else n}f')(params.value) + '%'"
    elif name in _D3:
        spec, default = _D3[name]
        n = default if n is None else n
        expr = f"d3.format({spec.format(n=n)})(params.value)"
        if name in _PREFIX:
            digits = 0 if name == "integer" else n
            # >= and <=: JavaScript compares the text 9007199254740993 as ...992, the limit itself.
            guard += (f"params.value >= {exact.LIMIT} || params.value <= -{exact.LIMIT} ? "
                      f"sbiLongNumber(params.value, '{_PREFIX[name]}', {digits}) : ")
    elif name in _DATE_FORMATS:
        return {}, False      # dates are written as text on the server (date_formats / render)
    else:
        return None
    return {"function": guard + expr}, name in _NUMERIC_FORMATS


_DATE_FORMATS = {"date": "%Y-%m-%d", "datetime": "%Y-%m-%d %H:%M"}


def date_formats(column_defs) -> dict:
    """{field: strftime pattern} for the columns formatted as date / datetime."""
    out = {}
    for d in column_defs or []:
        if isinstance(d, dict) and isinstance(d.get("format"), str) and isinstance(d.get("field"), str):
            pattern = _DATE_FORMATS.get(d["format"].strip().lower())
            if pattern:
                out[d["field"]] = pattern
    return out


def _format_dates(df, formats: dict):
    """The rows a table sends, with date columns as text in their pattern (missing -> "")."""
    import pandas as pd

    present = {f: p for f, p in formats.items() if f in df.columns}
    if not present:
        return df
    df = df.copy()
    for field, pattern in present.items():
        values = df[field]
        if not pd.api.types.is_datetime64_any_dtype(values):
            values = pd.to_datetime(values, errors="coerce")
        df[field] = values.dt.strftime(pattern).fillna("")
    return df


def apply_formats(column_defs):
    """column_defs with each `format` replaced by its valueFormatter (numbers right-aligned).
    An unknown format name is an error, so a typo does not silently show raw values."""
    out = []
    for d in column_defs:
        if not (isinstance(d, dict) and "format" in d):
            out.append(d)
            continue
        d = dict(d)
        fmt = d.pop("format")
        made = _value_formatter(fmt)
        if made is None:
            raise ValueError(f"Unknown column format '{fmt}' for '{d.get('field')}' "
                             "(integer, number[:n], currency[:n], percent[:n], ratio[:n], compact, date, datetime)")
        formatter, numeric = made
        if formatter:
            d.setdefault("valueFormatter", formatter)
        if numeric:
            d.setdefault("type", "numericColumn")
        out.append(d)
    return out


def _sort_long(column_defs, fields: set):
    """Columns sent as text because a browser would round their numbers still sort as numbers, in column groups too, and
    still work where the definition asks for a number filter or a number column."""
    out = []
    for d in column_defs if fields else ():
        if isinstance(d, dict) and isinstance(d.get("children"), list):
            d = {**d, "children": _sort_long(d["children"], fields)}
        elif isinstance(d, dict) and str(d.get("field")) in fields:
            d = {"comparator": {"function": "sbiCompareLong"}, **d}
            if d.get("cellDataType") == "number":
                d["cellDataType"] = "text"
            if d.get("filter") == "agNumberColumnFilter":
                d.setdefault("filterValueGetter", {"function": "sbiFilterNumber(params)"})
        out.append(d)
    return out if fields else column_defs


def _max_rows(configured) -> int:
    """Rows a table sends to the browser at most; 0 = no limit."""
    raw = configured if configured is not None else os.getenv("STRATABI_TABLE_MAX_ROWS", "100000")
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 100_000


class TableBlock(Block):
    block_type = "table"

    def render(self):
        df = self.result

        if df is None:
            return html.Div("Table block has no result.", className="text-muted")

        from stratabi.core.big_results import PagedResult
        if isinstance(df, PagedResult):
            return self._render_paged(df)

        if not hasattr(df, "to_dict"):
            raise ValueError(f"Table block expected a dataframe result.")

        column_defs = self.config.get("column_defs")
        dates = date_formats(column_defs)
        if column_defs:
            column_defs = apply_formats(column_defs)

        if not column_defs:
            column_defs = [
                {
                    "field": col,
                    "filter": True,
                    "sortable": True,
                    "resizable": True,
                }
                for col in df.columns
            ]

        default_col_def = {
            "sortable": True,
            "filter": True,
            "resizable": True,
            **self.config.get("default_col_def", {}),
        }

        # dag.AgGrid requires a string/dict id — id=None (grid_id omitted) raises
        # "id prop must be a string or dict". Default to a stable id derived from the
        # tile so a table block works with no config.
        grid_id = self.config.get("grid_id") or f"grid-{self.tile_id or id(self)}"

        # AG Grid pages in the browser, so every row is sent. Past `max_rows` (default 100,000;
        # STRATABI_TABLE_MAX_ROWS) the first rows are shown with a note: a 1M-row result was 97 MB
        # to the browser and +0.8 GiB on the server, enough to kill workers on a 1 GiB task.
        total = len(df)
        max_rows = _max_rows(self.config.get("max_rows"))
        capped = bool(max_rows) and total > max_rows
        shown = _format_dates(df.head(max_rows) if capped else df, dates)
        shown, long = exact.for_browser(shown)
        column_defs = _sort_long(column_defs, {str(shown.columns[i]) for i in long})

        grid = dag.AgGrid(
            id=grid_id,
            rowData=shown.to_dict("records"),
            columnDefs=column_defs,
            defaultColDef=default_col_def,
            dashGridOptions={
                # AG Grid 33+ (35.3 here, pinned: dash-ag-grid 35.3.0) defaults to the Theming
                # API and ignores the ag-theme-* className unless the grid opts back into the
                # legacy CSS themes, which StrataBI serves itself (app.py, themes/ag-grid/).
                "theme": "legacy",
                "pagination": self.config.get("pagination", True),
                "paginationPageSize": self.config.get("page_size", 25),
                "animateRows": False,
                **self.config.get("dash_grid_options", {}),
            },
            className=self.config.get("className", _default_aggrid_theme()),
            style={
                "height": self.config.get("height", "500px"),
                "width": "100%",
                **self.config.get("style", {}),
            },
        )
        if not capped:
            return grid
        return html.Div([
            html.Div(f"Showing the first {len(shown):,} of {total:,} rows - download the result for all of them.",
                     className="text-muted small mb-1 sbi-table-cap"),
            grid,
        ])

    def _render_paged(self, paged):
        """A result with more rows than max_rows, kept in S3: AG Grid's infinite row model asks for the
        rows it shows as the viewer pages, and core/table_pages.py reads only those from the result.
        Sorting and filtering would need every row, so they are off; the note says so."""
        column_defs = self.config.get("column_defs")
        if column_defs:
            column_defs = apply_formats(column_defs)
        else:
            column_defs = [{"field": col, "resizable": True} for col in paged.names]
        # Not sortable or filterable: either would need every row.
        column_defs = [{**d, "sortable": False, "filter": False, "floatingFilter": False}
                       if isinstance(d, dict) else d for d in column_defs]
        page_size = int(self.config.get("page_size", 25) or 25)
        note = html.Div(f"{paged.rows:,} rows, read from the result as you page. Sorting and filtering are off "
                        "for a table this long: sort and filter in the query.",
                        className="text-muted small mb-1 sbi-table-paged")
        if not self.tile_id:       # nothing to address the pages to: the first rows, as a capped table
            first = table_pages.rows_for_grid(paged.read_rows(0, _max_rows(self.config.get("max_rows")) or 1000),
                                              self.config.get("column_defs"))
            return html.Div([note, dag.AgGrid(id=f"grid-{id(self)}", rowData=first, columnDefs=column_defs,
                                              dashGridOptions={"theme": "legacy", "pagination": True,
                                                               "paginationPageSize": page_size},
                                              className=self.config.get("className", _default_aggrid_theme()),
                                              style={"height": self.config.get("height", "500px"), "width": "100%",
                                                     **self.config.get("style", {})})])
        # The first page now: a result the task cannot read ("Result unreadable: ... compressed with LZO") fails
        # here with its message instead of an empty grid, and the grid's first request finds the rows cached.
        paged.read_rows(0, min(page_size, paged.rows))
        options = {k: v for k, v in (self.config.get("dash_grid_options") or {}).items()
                   if k not in ("rowModelType", "rowData")}
        grid = dag.AgGrid(
            id=table_pages.grid_id(self.tile_id, paged.source.run_id),
            rowModelType="infinite",
            columnDefs=column_defs,
            defaultColDef={"resizable": True, **self.config.get("default_col_def", {}),
                           "sortable": False, "filter": False},
            dashGridOptions={
                "theme": "legacy",
                "pagination": self.config.get("pagination", True),
                "paginationPageSize": page_size,
                "cacheBlockSize": min(1000, max(100, page_size)),
                "maxBlocksInCache": 20,
                "infiniteInitialRowCount": 1,
                "rowBuffer": 0,
                "animateRows": False,
                **options,
            },
            className=self.config.get("className", _default_aggrid_theme()),
            style={
                "height": self.config.get("height", "500px"),
                "width": "100%",
                **self.config.get("style", {}),
            },
        )
        return html.Div([note, grid])
