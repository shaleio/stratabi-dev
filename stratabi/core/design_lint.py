"""Design lint for StrataBI dashboards: what makes a generated dashboard look unfinished, found
from the JSON alone, with the fix spelled out - so a model can be told exactly what to change.

Deterministic, dependency-free (copied as-is into StrataChat, StrataMCP and StrataForge; the copies
are kept identical by scripts/sync_ai_context.py). Complements the schema: the schema says what is
valid, this says what looks broken or generated. Rules come from the design guide
(data/docs/design_guide.txt) and from what blank-agent evaluations actually got wrong.

    lint(dashboard) -> {"score": 0..100, "findings": [{severity, code, tile, message, fix}]}

severity: "error" (renders broken), "warning" (looks unfinished), "info" (polish).
"""

from __future__ import annotations

import re
from typing import Any

LINT_VERSION = "1.14.0"
_WEIGHTS = {"error": 15, "warning": 5, "info": 1}
_INPUTS = {"input_select", "input_range", "input_text"}
_NUMERIC_NAME = re.compile(r"(amount|revenue|cost|price|value|total|sum|count|qty|units|orders|margin|pct|percent|"
                           r"rate|ratio|_ms|ms$|bbl|mcf|psi|kwh|usd|eur|score|avg|mean|median|min$|max$|cum_|ytd)",
                           re.I)
_DATE_NAME = re.compile(r"(date|time|_at$|^at$|day|month|week|hour|timestamp|since|opened|resolved)", re.I)
_STATIC_KPI = re.compile(r"^\s*#{1,6}\s*[$€£]?\s*[-+]?\d[\d,.]*\s*(%|[kKmMbB]\b|bbl|mcf|ms|mpg)?", re.M)
_TRANSPARENT = {"rgba(0,0,0,0)", "rgba(0, 0, 0, 0)", "transparent", "", None}


def _pos(tile: dict) -> dict:
    p = tile.get("position")
    return p if isinstance(p, dict) else {}


def _block(tile: dict) -> tuple[str, dict]:
    b = tile.get("block") if isinstance(tile.get("block"), dict) else {}
    c = b.get("config") if isinstance(b.get("config"), dict) else {}
    return str(b.get("type") or ""), c


def _refs_in(obj: Any, out: set) -> set:
    if isinstance(obj, str):
        out.add(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _refs_in(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _refs_in(v, out)
    return out


_TABULAR = ("parquet", "csv", "arrow", "feather", "jsonl")
_SQL_STRING = re.compile(r"'(?:[^']|'')*'")
_SQL_PARAM = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")
_SQL_STAR = re.compile(r"\bselect\s+(distinct\s+)?\*", re.I)


def _sql_text(tile: dict) -> str:
    q = tile.get("query") if isinstance(tile.get("query"), dict) else {}
    sql = q.get("sql")
    return "\n".join(str(x) for x in sql) if isinstance(sql, list) else str(sql or "")


def _returns_rows(ex) -> bool:
    """Whether an exec yields rows (which a markdown tile shows only through a template). A Lambda or
    artifact returning Markdown/text is rendered as the tile's content and is fine as it is."""
    if not isinstance(ex, dict):
        return False
    if ex.get("type") == "athena":
        return True
    fmt = str(ex.get("result_format") or "").lower()
    if fmt:
        return fmt in _TABULAR
    if ex.get("type") == "cache":
        return True
    uri = str(ex.get("cache_s3_uri") or ex.get("s3_uri") or "").lower()
    return uri.endswith((".parquet", ".csv"))


_GAP_PX = 16

# AG Grid 35.3 Community (dash-ag-grid 35.3.0 registers AllCommunityModule only): options that need an
# Enterprise module, from AG Grid 35.3.1's own validation tables. In a StrataBI table they do nothing on the
# page (at most a console message). data/docs/table_guide.txt names the native alternative for each.
_ENTERPRISE_GRID_OPTIONS = {
    "cellSelection": "cell / range selection", "enableRangeSelection": "cell / range selection",
    "enableRangeHandle": "cell / range selection", "enableFillHandle": "cell / range selection",
    "enableCharts": "integrated charts", "enableAdvancedFilter": "the advanced filter",
    "findSearchValue": "find", "getContextMenuItems": "the context menu",
    "allowContextMenuWithControlKey": "the context menu", "getMainMenuItems": "the column menu",
    "sideBar": "the side bar / tool panels", "statusBar": "the status bar", "pivotMode": "pivoting",
    "pivotPanelShow": "pivoting", "rowGroupPanelShow": "row grouping", "groupTotalRow": "row grouping",
    "grandTotalRow": "row grouping", "groupDisplayType": "row grouping", "autoGroupColumnDef": "row grouping",
    "groupDefaultExpanded": "row grouping", "masterDetail": "master / detail",
    "detailCellRendererParams": "master / detail", "detailCellRenderer": "master / detail",
    "treeData": "tree data", "rowNumbers": "row numbers", "excelStyles": "Excel export",
    "defaultExcelExportParams": "Excel export", "serverSideDatasource": "the server-side row model",
    "viewportDatasource": "the viewport row model", "toolbar": "the toolbar",
}
_ENTERPRISE_COLUMN_OPTIONS = {
    "rowGroup": "row grouping", "rowGroupIndex": "row grouping", "enableRowGroup": "row grouping",
    "aggFunc": "aggregation", "enableValue": "aggregation", "allowedAggFuncs": "aggregation",
    "pivot": "pivoting", "pivotIndex": "pivoting", "enablePivot": "pivoting",
    "chartDataType": "integrated charts", "contextMenuItems": "the context menu",
    "mainMenuItems": "the column menu", "columnChooserParams": "the column menu",
}
_ENTERPRISE_COMPONENTS = {
    "agSetColumnFilter": "the set filter", "agSetColumnFloatingFilter": "the set filter",
    "agMultiColumnFilter": "the multi filter", "agMultiColumnFloatingFilter": "the multi filter",
    "agGroupColumnFilter": "row grouping", "agGroupCellRenderer": "row grouping / master-detail",
    "agRichSelectCellEditor": "the rich select editor", "agRichSelect": "the rich select editor",
    "agSparklineCellRenderer": "sparklines", "agDetailCellRenderer": "master / detail",
}
_ENTERPRISE_ROW_MODELS = {"serverSide": "the server-side row model", "viewport": "the viewport row model"}


def _enterprise_grid_options(cfg: dict) -> list[tuple[str, str]]:
    """(where, what) for every Enterprise-only AG Grid option a table config sets."""
    found: list[tuple[str, str]] = []
    opts = cfg.get("dash_grid_options") if isinstance(cfg.get("dash_grid_options"), dict) else {}
    for key, what in _ENTERPRISE_GRID_OPTIONS.items():
        if key in opts and opts[key] not in (None, False):
            found.append((f"dash_grid_options.{key}", what))
    if opts.get("rowModelType") in _ENTERPRISE_ROW_MODELS:
        found.append(("dash_grid_options.rowModelType", _ENTERPRISE_ROW_MODELS[opts["rowModelType"]]))
    columns = [("default_col_def", cfg.get("default_col_def"))]
    columns += [(f"column_defs[{i}]", c) for i, c in enumerate(cfg.get("column_defs") or [])]
    while columns:
        where, col = columns.pop(0)
        if not isinstance(col, dict):
            continue
        for key, what in _ENTERPRISE_COLUMN_OPTIONS.items():
            if key in col and col[key] not in (None, False):
                found.append((f"{where}.{key}", what))
        for key in ("filter", "floatingFilterComponent", "cellRenderer", "cellEditor"):
            if isinstance(col.get(key), str) and col[key] in _ENTERPRISE_COMPONENTS:
                found.append((f"{where}.{key}", _ENTERPRISE_COMPONENTS[col[key]]))
        if isinstance(col.get("menuTabs"), list) and {"columnsMenuTab", "generalMenuTab"} & set(map(str, col["menuTabs"])):
            found.append((f"{where}.menuTabs", "the column menu"))
        for j, child in enumerate(col.get("children") or [] if isinstance(col.get("children"), list) else []):
            columns.append((f"{where}.children[{j}]", child))
    return found


_HTML_TABLE = re.compile(r"<table\b", re.I)
_HTML_ROW = re.compile(r"<tr\b", re.I)
_HTML_CELL = re.compile(r"<t[dh]\b", re.I)


def _html_table_size(html: str) -> tuple[int, int]:
    """(rows, cells) of the HTML tables in an inline raw_html block."""
    if not _HTML_TABLE.search(html):
        return 0, 0
    return len(_HTML_ROW.findall(html)), len(_HTML_CELL.findall(html))


def _height_px(tile: dict) -> int:
    """About how tall a tile's card renders (measured in the browser: header + padding + content).
    Used only to compare the columns of a row, so a rough figure is enough."""
    btype, cfg = _block(tile)
    plain = isinstance(tile.get("card"), dict) and tile["card"].get("visible") is False
    if btype in _INPUTS:
        if plain:   # a row of a compact group: no header, label beside the control
            return 85 if btype == "input_range" or cfg.get("label_position") == "top" else 52
        return 110
    h, px = cfg.get("height"), None
    if isinstance(h, (int, float)):
        px = int(h)
    elif isinstance(h, str) and h.strip().endswith("px"):
        try:
            px = int(float(h.strip()[:-2]))
        except ValueError:
            px = None
    if btype == "markdown":
        if cfg.get("template"):
            return 195
        content = cfg.get("content")
        text = "\n".join(content) if isinstance(content, list) else str(content or "")
        width = _pos(tile).get("width", 12) if isinstance(_pos(tile).get("width"), int) else 12
        per_line = max(20, width * 13)
        lines = sum(max(1, -(-len(p) // per_line)) for p in text.split("\n") if p.strip())
        if plain:
            return 20 + 26 * max(1, lines)
        return min(700, 90 + 26 * lines) if px is None else px + 60
    if btype in ("plotly", "plotly_resampler", "table", "raw_html"):
        return (px or (500 if btype in ("table", "raw_html") else 450)) + 120
    return (px or 300) + 60


def _plain_runs(tiles: list) -> dict:
    """Stacked tiles without a card of their own (compact groups), by (row, stack), in order."""
    runs: dict = {}
    for t in tiles:
        p = _pos(t)
        if p.get("stack") and isinstance(t.get("card"), dict) and t["card"].get("visible") is False:
            runs.setdefault((p.get("row", 0), p["stack"]), []).append(t)
    for members in runs.values():
        members.sort(key=lambda t: _pos(t).get("order", 0) if isinstance(_pos(t).get("order"), (int, float)) else 0)
    return runs


def lint(dashboard: Any) -> dict:
    findings: list[dict] = []

    def add(severity, code, tile, message, fix):
        findings.append({"severity": severity, "code": code, "tile": tile, "message": message, "fix": fix})

    if not isinstance(dashboard, dict) or not isinstance(dashboard.get("layout"), list):
        return {"score": 0, "findings": [{"severity": "error", "code": "not_a_dashboard", "tile": None,
                                          "message": "No layout list.", "fix": "Return {name, layout: [tiles]}."}],
                "version": LINT_VERSION}
    tiles = [t for t in dashboard["layout"] if isinstance(t, dict)]
    by_id = {str(t.get("id")): t for t in tiles}
    input_ids = {}
    for t in tiles:
        btype, cfg = _block(t)
        if btype in _INPUTS and cfg.get("input_id"):
            input_ids[str(cfg["input_id"])] = str(t.get("id"))
    # An embedded app's params (html_app config.params) are inputs of the page too (dashboard schema 1.14.0).
    app_params = {str(n) for t in tiles if _block(t)[0] == "html_app"
                  for n in (_block(t)[1].get("params") or []) if isinstance(_block(t)[1].get("params"), list)}

    # ---- layout: rows, widths, stacks ------------------------------------------------------------
    rows: dict[Any, list[dict]] = {}
    for t in tiles:
        rows.setdefault(_pos(t).get("row", 0), []).append(t)
    for row, row_tiles in sorted(rows.items(), key=lambda kv: (str(type(kv[0])), kv[0])):
        columns: dict[str, int] = {}
        for t in row_tiles:
            p = _pos(t)
            key = f"stack:{p['stack']}" if p.get("stack") else f"tile:{t.get('id')}"
            width = p.get("width", 12) if isinstance(p.get("width"), int) else 12
            columns[key] = max(columns.get(key, 0), width)
        total = sum(columns.values())
        if total != 12 and not (len(row_tiles) == 1 and total >= 12):
            add("warning", "layout.row_width", None,
                f"Row {row} fills {total} of 12 columns{' and wraps' if total > 12 else ''}.",
                "Make the row's column widths (a stack counts once, as its widest tile) add up to 12.")
        if len(columns) > 4:
            add("warning", "layout.crowded_row", None, f"Row {row} has {len(columns)} columns side by side.",
                "At most 4 columns per row; stack small tiles (position.stack) or move some to the next row.")
        # A stacked row whose columns end far apart leaves an empty hole under the short one.
        if len(columns) > 1 and any(k.startswith("stack:") for k in columns):
            heights: dict[str, int] = {}
            for t in row_tiles:
                p = _pos(t)
                key = f"stack:{p['stack']}" if p.get("stack") else f"tile:{t.get('id')}"
                heights[key] = heights.get(key, -_GAP_PX) + _GAP_PX + _height_px(t)
            short, tall = min(heights, key=heights.get), max(heights, key=heights.get)
            gap = heights[tall] - heights[short]
            if gap > 280:
                add("warning", "layout.unbalanced_stacks", None,
                    f"Row {row}: the {short.split(':', 1)[1]} column ends about {gap}px above the "
                    f"{tall.split(':', 1)[1]} column, leaving an empty hole.",
                    "Balance the row's columns: put the KPI cards under the controls (one left rail: "
                    "controls, then the numbers they drive), give the short column another tile (a note, a "
                    "small chart), or make the tall column's charts shorter / the short one's taller.")

    inputs = [t for t in tiles if _block(t)[0] in _INPUTS]
    if len(inputs) >= 2:
        stacks = {(_pos(t).get("row", 0), _pos(t).get("stack")) for t in inputs}
        if len(stacks) > 1 or None in {s for _, s in stacks}:
            add("warning", "layout.controls_not_stacked", None,
                f"{len(inputs)} input controls are spread over the page instead of one column.",
                'Stack the controls vertically: same row, "position": {"stack": "controls", "width": 3}, '
                "on the left of the content they drive (compact group for 4+ inputs).")

    if len(inputs) >= 4 and not all(isinstance(t.get("card"), dict) and t["card"].get("visible") is False for t in inputs):
        add("warning", "controls.not_compact", None,
            f"{len(inputs)} controls each in a card of their own.",
            'Make them ONE compact group: same row and stack, "card": {"color": "secondary", "outline": true, '
            '"visible": false, "border": "top" | "middle" | "bottom"}, labels in config with "label_position": "left", '
            'and an Apply row (markdown, "controls": {"run_button": true, "run_position": "left"}) the data tiles '
            "list in triggered_by.")
    for key, members in _plain_runs(tiles).items():
        borders = [str((t.get("card") or {}).get("border") or "") for t in members]
        if len(members) > 1 and (borders[0] not in ("top", "all") or borders[-1] not in ("bottom", "all")
                                 or any(b not in ("middle", "") for b in borders[1:-1])):
            add("info", "controls.group_border", str(members[0].get("id")),
                f"The compact group in stack '{key[1]}' is not closed as one box (borders {', '.join(borders)}).",
                'Border "top" on the first tile, "middle" between, "bottom" on the last.')

    has_intro = any(_block(t)[0] == "markdown" and not t.get("exec") and _pos(t).get("row", 0) == min(rows)
                    for t in tiles) if rows else False
    if tiles and not has_intro:
        add("info", "page.no_intro", None, "No intro line at the top.",
            'Start with a markdown tile: "## Title" + one sentence, "card": {"show_header": false}.')

    # ---- tiles ----------------------------------------------------------------------------------------
    colors = {}
    alarm = 0
    for t in tiles:
        tid = str(t.get("id"))
        btype, cfg = _block(t)
        p = _pos(t)
        width = p.get("width", 12) if isinstance(p.get("width"), int) else 12
        card = t.get("card") if isinstance(t.get("card"), dict) else {}
        is_data = bool(t.get("exec")) or btype in ("plotly", "plotly_resampler", "table")
        if card.get("color"):
            colors[card["color"]] = colors.get(card["color"], 0) + 1
            if card["color"] in ("warning", "danger"):
                alarm += 1
        if is_data and not t.get("title") and card.get("visible") is not False:
            add("warning", "tile.no_title", tid, "A data tile without a title.",
                "Give it a short title naming what it shows (it becomes the card header).")

        if btype in ("plotly", "plotly_resampler"):
            fig = cfg.get("figure") if isinstance(cfg.get("figure"), dict) else {}
            layout = fig.get("layout") if isinstance(fig.get("layout"), dict) else {}
            traces = [tr for tr in fig.get("data") or [] if isinstance(tr, dict)]
            kpi_only = bool(traces) and all(tr.get("type") == "indicator" for tr in traces)
            if width < 4 and not kpi_only:
                add("warning", "chart.too_narrow", tid, f"A chart {width} columns wide.",
                    "Charts need width 4+ (6+ for time series); put KPIs, not charts, in 3-wide slots.")
            if not cfg.get("height"):
                add("info", "chart.no_height", tid, "No height; charts in a row will not line up.",
                    'Set config.height ("300px"-"380px", the same across a row).')
            for key in ("paper_bgcolor", "plot_bgcolor"):
                if layout.get(key) not in _TRANSPARENT:
                    add("warning", "chart.opaque_background", tid, f"layout.{key} is {layout.get(key)!r}.",
                        "Leave backgrounds unset (transparent) so the chart blends with the card and theme.")
            title = layout.get("title")
            if t.get("title") and (isinstance(title, str) and title or isinstance(title, dict) and title.get("text")):
                add("info", "chart.double_title", tid, "Both the card and the figure have a title.",
                    "Drop layout.title; the card header is the chart's title.")
            if not cfg.get("theme_colors") and not any("color" in str(tr.get("marker", "")) for tr in traces):
                add("info", "chart.theme_colors", tid, "Chart does not use the theme's colors.",
                    'Add "theme_colors": true to the block config.')
            for tr in traces:
                marker = tr.get("marker") if isinstance(tr.get("marker"), dict) else {}
                if isinstance(marker.get("size"), str) and marker["size"].startswith("@") and "sizeref" not in marker:
                    add("warning", "chart.bubble_unscaled", tid, "Bubble sizes bound to a column with no sizeref.",
                        'Scale bubbles: "marker": {"size": "@col", "sizemode": "area", '
                        '"sizeref": <max value / 1600>, "sizemin": 4} - or drop the size binding.')
                if tr.get("type") == "pie":
                    add("info", "chart.pie", tid, "A pie chart.",
                        "Prefer a sorted horizontal bar; a pie only for 2-5 parts of one whole.")
                if tr.get("type") == "bar" and isinstance(tr.get("text"), str) and tr["text"].startswith("@") \
                        and tr.get("textposition", "auto") in ("inside", "auto"):
                    add("info", "chart.text_in_bars", tid, "Text labels inside bars.",
                        'Use "textposition": "outside" with a short texttemplate, or hovertemplate only.')
                if tr.get("type") == "indicator" and isinstance(tr.get("value"), str) and \
                        tr["value"].startswith("@") and not t.get("exec"):
                    add("error", "kpi.no_data", tid, "An indicator bound to a column on a tile with no exec.",
                        "Give the tile an exec that returns the KPI row.")

        if btype == "table":
            defs = cfg.get("column_defs")
            label = f"{tid} {t.get('title') or ''}".lower()
            small_page = isinstance(cfg.get("page_size"), int) and cfg["page_size"] <= 2
            if re.search(r"kpi|headline|at a glance|key (numbers|metrics)|summary numbers", label) or small_page:
                add("warning", "kpi.as_table", tid, "Headline numbers shown as a one-row table.",
                    "Make each number a KPI card: width 3, a markdown template "
                    '("### {revenue_ytd:,.0f}\\n{yoy_pct:+.1f}% vs last year") or a plotly indicator, '
                    "on the same one-row exec; stack them (position.stack) or put 4 in a row.")
            if not defs:
                add("warning", "table.no_column_defs", tid,
                    "No column_defs: raw column names as headers and unformatted numbers.",
                    'Add column_defs: [{"field": "amount", "headerName": "Amount", "format": "currency"}, ...] '
                    "(formats: integer, number[:n], currency[:n], percent[:n], ratio[:n], compact, date, datetime).")
            elif isinstance(defs, list):
                for d in defs:
                    if not isinstance(d, dict) or not isinstance(d.get("field"), str):
                        continue
                    f = d["field"]
                    if not d.get("headerName") and ("_" in f or f.islower()):
                        add("info", "table.raw_header", tid, f"Column '{f}' shows its raw name.",
                            f'Add "headerName" (e.g. "{f.replace("_", " ").title()}").')
                    if not d.get("format") and not d.get("valueFormatter"):
                        if _DATE_NAME.search(f):
                            add("info", "table.unformatted_date", tid, f"Date column '{f}' is unformatted.",
                                'Add "format": "date" (or "datetime").')
                        elif _NUMERIC_NAME.search(f):
                            add("info", "table.unformatted_number", tid, f"Number column '{f}' is unformatted.",
                                'Add "format": "integer" / "number:1" / "currency" / "percent".')
            if width < 6:
                add("warning", "table.too_narrow", tid, f"A table {width} columns wide.",
                    "Tables need width 6+ (12 for 5+ columns).")

        if btype == "markdown":
            content = cfg.get("content")
            text = "\n".join(content) if isinstance(content, list) else (content if isinstance(content, str) else "")
            if _returns_rows(t.get("exec")) and not cfg.get("template"):
                add("error", "markdown.data_ignored", tid, "A markdown tile whose exec returns rows, with no template, ignores its data.",
                    'Show the row with "template": "### {column:,.0f}\\n..." (fields are the result\'s columns).')
            elif not t.get("exec") and _STATIC_KPI.search(text or ""):
                add("info", "kpi.static_number", tid, "A KPI with a hard-coded number.",
                    "If the data has it, give the tile an exec returning one row and a template instead.")

        if btype == "raw_html" and width == 12 and len(str(cfg.get("html", ""))) > 2000:
            add("warning", "raw_html.page", tid, "A whole page in one raw_html tile.",
                "Build it from native tiles (markdown, plotly, table); raw_html only for a genuinely novel view.")

        if btype == "raw_html" and not isinstance(cfg.get("extension"), dict):
            html = cfg.get("html")
            html = "\n".join(map(str, html)) if isinstance(html, list) else (html if isinstance(html, str) else "")
            rows_n, cells = _html_table_size(html)
            if rows_n >= 8 or cells >= 40:
                add("warning", "raw_html.table", tid,
                    f"Inline raw_html rebuilds a table ({rows_n} rows, {cells} cells) that the table block covers.",
                    "Use a table block (AG Grid: sorting, filters, formats, cellClassRules for status colours, "
                    "pagination, download) fed by the tile's query; HTML only for a view a table cannot give. "
                    "See the table guide.")

        if btype == "table":
            for where, what in _enterprise_grid_options(cfg)[:6]:
                add("warning", "table.enterprise_option", tid,
                    f"{where} turns on {what}, an AG Grid Enterprise feature: StrataBI's grid is AG Grid "
                    "Community, so it does nothing.",
                    "Remove it. Aggregate or group in the SQL, chart with plotly, filter with the column "
                    "filters (agTextColumnFilter / agNumberColumnFilter / agDateColumnFilter) or page inputs "
                    "- the table guide lists the native alternative for each.")

        if btype in _INPUTS and not t.get("title") and not cfg.get("label"):
            add("warning", "input.no_label", tid, "An input with no title or label.",
                'Give it a "title" (card header) or config.label with "label_position": "left".')

        for name in t.get("triggered_by") or []:
            if str(name) not in by_id and str(name) not in input_ids and str(name) not in app_params:
                add("error", "trigger.unknown", tid, f"triggered_by names '{name}', which is neither a tile nor an input.",
                    "Name the input tile's id (or its input_id).")

    # ---- descriptor notes take their chart's card color ------------------------------------------
    stacks: dict[tuple, list[dict]] = {}
    for t in tiles:
        p = _pos(t)
        if p.get("stack"):
            stacks.setdefault((p.get("row", 0), p["stack"]), []).append(t)
    explained: dict = {}   # row -> {chart color: [chart ids]} for charts stacked with a note
    for (row, _), members in stacks.items():
        visuals = [t for t in members if _block(t)[0] in ("plotly", "plotly_resampler", "table")]
        notes = [t for t in members if _block(t)[0] == "markdown" and t.get("exec") is None or
                 (_block(t)[0] == "markdown" and _block(t)[1].get("template") and t not in visuals)]
        if len(visuals) != 1 or not notes:
            continue
        chart_color = ((visuals[0].get("card") or {}) if isinstance(visuals[0].get("card"), dict) else {}).get("color")
        explained.setdefault(row, {}).setdefault(chart_color, []).append(str(visuals[0].get("id")))
        for n in notes:
            note_color = ((n.get("card") or {}) if isinstance(n.get("card"), dict) else {}).get("color")
            if chart_color and note_color != chart_color:
                add("warning", "note.color", str(n.get("id")),
                    f"A note stacked with chart '{visuals[0].get('id')}' does not share its card color.",
                    f'Give the note the chart\'s card: "card": {{"color": "{chart_color}", "outline": true}}.')
    for row, by_color in explained.items():
        for color, charts in by_color.items():
            if len(charts) > 1:
                add("warning", "note.pairs_same_color", charts[1],
                    f"Explained charts side by side in row {row} ({', '.join(charts)}) share the card color "
                    f"'{color}', so color does not show which note belongs to which chart.",
                    "Give each chart+note pair in a row its own card color (info, success, primary, "
                    "secondary; warning/danger only for exceptions); each note keeps its chart's color.")

    # ---- SQL wired to the controls ----------------------------------------------------------------
    for t in tiles:
        sql = _sql_text(t)
        if not sql.strip():
            continue
        tid = str(t.get("id"))
        q = t.get("query") if isinstance(t.get("query"), dict) else {}
        params = q.get("params") if isinstance(q.get("params"), dict) else {}
        used = set(_SQL_PARAM.findall(_SQL_STRING.sub("''", sql)))
        for name in sorted(used - set(params)):
            add("error", "sql.param_missing", tid, f"The SQL uses :{name} but query.params has no '{name}'.",
                f'Add "params": {{"{name}": "<input_id>"}} naming the control that sets it.')
        for name, path in params.items():
            root = str(path).split(".", 1)[0]
            if root not in input_ids and root not in app_params:
                add("error", "sql.param_unbound", tid, f"query.params '{name}' reads '{path}', which no input sets.",
                    "Use a control's config.input_id (inputs: " + (", ".join(sorted(input_ids)) or "none") + ").")
        if params and not t.get("triggered_by"):
            add("warning", "sql.not_triggered", tid, "A tile whose SQL reads inputs is not re-run when they change.",
                'List the input tiles (or the Apply tile) in "triggered_by" and use "load": {"mode": "input"}.')
        if _SQL_STAR.search(sql):
            add("info", "sql.select_star", tid, "SELECT * reads every column (Athena bills by data scanned).",
                "Select only the columns the block binds, aliased to the names it uses.")

    # ---- inputs that drive nothing -------------------------------------------------------------
    used = set()
    for t in tiles:
        q = t.get("query") if isinstance(t.get("query"), dict) else {}
        used |= {str(v) for v in (q.get("params") or {}).values()} if isinstance(q.get("params"), dict) else set()
        used |= {str(n) for n in t.get("triggered_by") or []}
    for input_id, tile_id in input_ids.items():
        if input_id not in used and tile_id not in used:
            add("warning", "input.unused", tile_id, f"Input '{input_id}' drives no tile.",
                "Use it in a tile's query.params and triggered_by, or remove it.")

    # ---- color story ---------------------------------------------------------------------------
    # Color-coded chart+note pairs may use one more color than an unexplained page.
    pairs = sum(len(c) for by_color in explained.values() for c in by_color.values())
    if len(colors) > (5 if pairs >= 2 else 4):
        add("warning", "color.too_many", None, f"{len(colors)} card colors on one page.",
            "Use 3-4: secondary for controls, primary for headline numbers, info for supporting charts, "
            "warning/danger only for exceptions (one more when charts carry color-coded notes).")
    if tiles and alarm > max(1, len(tiles) // 3):
        add("info", "color.alarm_overuse", None, f"{alarm} tiles colored warning/danger.",
            "Reserve warning/danger for exceptions (down wells, open incidents, breaches).")

    score = max(0, 100 - sum(_WEIGHTS[f["severity"]] for f in findings))
    order = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: order[f["severity"]])
    return {"score": score, "findings": findings, "version": LINT_VERSION}


def summary(result: dict, limit: int = 12) -> str:
    """The findings as short lines a model can act on."""
    lines = [f"Design review: score {result['score']}/100."]
    for f in result["findings"][:limit]:
        where = f" [{f['tile']}]" if f.get("tile") else ""
        lines.append(f"- {f['severity'].upper()} {f['code']}{where}: {f['message']} Fix: {f['fix']}")
    if len(result["findings"]) > limit:
        lines.append(f"- … {len(result['findings']) - limit} more")
    return "\n".join(lines)
