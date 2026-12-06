"""Build the module's manifest and its local pages from one definition.

  module.json                         multi_page_app: two Lambdas, two pages
  local-pages/seo_tracker_*.json      the same two pages as plain dashboards (what run_local.py serves)

Every number on the pages comes from the module's Lambdas; the event markers on the charts are written
from the same EVENTS list the data generator uses, so a marker and the dip it explains cannot drift apart.

Usage: python build.py [--version 1.9.0]
"""
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE / "src" / "seo"))
import model  # noqa: E402

MODULE_ID = "seo_tracker"
VERSION = "1.9.7"
FUNCTIONS = [  # lambda_index 0, 1
    ("overview", "handler.overview_handler", "The six KPI cards, the daily clicks trend and the weekly clicks by page group."),
    ("detail", "handler.detail_handler", "Keywords, landing pages, content decay, device and country split, Core Web Vitals, backlinks."),
]
IDX = {n: i for i, (n, _, _) in enumerate(FUNCTIONS)}
RUNTIME, MEMORY_MB, TIMEOUT_S = "python3.13", 1769, 20
TRIGGERS = ["f_period", "f_device", "f_country", "f_group", "f_brand"]

BLUE, AMBER, GREEN, RED, GREY = "#4aa3ff", "#f2a541", "#3fb68b", "#e5534b", "#9fb3c8"


def _exec(fn):
    return {"type": "lambda", "module_id": MODULE_ID, "lambda_index": IDX[fn], "sync": True, "timeout_seconds": 20,
            "result_kind": "dataframe", "result_format": "parquet", "result_name": "result.parquet"}


def data_tile(tid, title, fn, row, order, width, block, color="info", stack=None, **extra):
    pos = {"row": row, "order": order, "width": width}
    if stack:
        pos["stack"] = stack
    t = {"id": tid, "title": title, "position": pos, "card": {"color": color, "outline": True}, "triggered_by": TRIGGERS,
         "load": {"mode": "input", "keep_previous": True}, "controls": {"run_button": False}, "exec": _exec(fn), "block": block}
    card = extra.pop("card", None)
    if card:
        t["card"].update(card)
    t.update(extra)
    return t


def md(tid, row, order, width, content, title=None, color=None, stack=None, html=False, visible=True, **extra):
    pos = {"row": row, "order": order, "width": width}
    if stack:
        pos["stack"] = stack
    cfg = {"content": content}
    if html:
        cfg["html"] = "basic"
    t = {"id": tid, "position": pos, "block": {"type": "markdown", "config": cfg}}
    if title:
        t["title"] = title
    t["card"] = {"color": color, "outline": True} if color else {"show_header": False, "visible": False}
    if not visible:
        t["card"] = {"show_header": False, "visible": False}
    t.update(extra)
    return t


# ----------------------------------------------------------------------------------------- controls --
def _sel(tid, input_id, label, options, value, border, order, component="dropdown"):
    cfg = {"input_id": input_id, "label": label, "label_position": "left", "label_width": "6rem", "component": component,
           "clearable": False, "value": value, "options": [{"label": a, "value": b} for a, b in options]}
    if component != "dropdown":
        cfg.pop("clearable")
    return {"id": tid, "position": {"row": 1, "order": order, "width": 3, "stack": "rail"},
            "card": {"color": "secondary", "outline": True, "visible": False, "border": border},
            "block": {"type": "input_select", "config": cfg}}


def controls():
    return [
        _sel("f_period", "period", "Period", [("Last 28 days", "28"), ("Last 90 days", "90"), ("Last 180 days", "180")], "90", "top", 0),
        _sel("f_device", "device", "Device", [("All devices", "all"), ("Desktop", "desktop"), ("Mobile", "mobile"), ("Tablet", "tablet")],
             "all", "middle", 1),
        _sel("f_country", "country", "Country", [("All countries", "all")] + [(n, c) for c, n in model.COUNTRIES], "all", "middle", 2),
        _sel("f_group", "group", "Page group", [("All groups", "all")] + [(n, g) for g, n in model.GROUPS], "all", "middle", 3),
        _sel("f_brand", "brand", "Queries", [("All", "all"), ("Non-branded", "nonbranded"), ("Branded", "branded")], "all", "bottom", 4,
             component="radio"),
    ]


# ---------------------------------------------------------------------------------- event markers --
def event_shapes():
    out = []
    for e in model.EVENTS:
        out.append({"type": "line", "xref": "x", "yref": "paper", "x0": e["date"], "x1": e["date"], "y0": 0, "y1": 1,
                    "line": {"color": AMBER if e["kind"] == "update" else GREEN, "width": 1.2, "dash": "dot"}})
    return out


def event_labels():
    out = []
    for e in model.EVENTS:
        out.append({"x": e["date"], "xref": "x", "y": 1, "yref": "paper", "yanchor": "bottom", "xanchor": "left", "showarrow": False,
                    "text": e["label"], "hovertext": e["detail"], "font": {"size": 11, "color": AMBER if e["kind"] == "update" else GREEN}})
    return out


M = {"t": 56, "r": 12, "b": 42, "l": 60}
LEGEND = {"orientation": "h", "y": 1.14, "x": 0}


def fig(data, layout, height):
    return {"type": "plotly", "config": {"theme_colors": True, "height": height, "figure": {"data": data, "layout": layout}}}


# ------------------------------------------------------------------------------------------ KPIs --
def kpi(tid, title, key, order, stack, badge, detail, row=1):
    tpl = ("### {" + key + "_txt}\n<span class=\"{" + key + "_cls}\">{" + key + "_delta}</span> "
           "<span class=\"md-muted\">vs prior {days} days</span>")
    return data_tile("kpi_" + key, title, "overview", row, order, 3,
                     {"type": "markdown", "config": {"html": "basic", "template": tpl, "content": "..."}},
                     color="primary", stack=stack, card={"badge": {"text": badge, "level": "info", "detail": detail}})


# --------------------------------------------------------------------------------------- page 1 ----
def overview_page():
    t = [md("intro", 0, 0, 12, [
        "## Organic search: Fennimar Workspace",
        "<div class=\"md-callout-info\"><strong>Synthetic data.</strong> Fennimar Workspace (www.fennimar.example) is a fictional "
        "online furniture company. Every number, keyword and event here is generated, and the three \"synthetic updates\" are "
        "invented markers, not real search engine updates. Period drives the cards; the charts always show all 18 months "
        "of daily data. Filters re-run the tiles as you change them.</div>"], html=True)]
    t += controls()
    t += [
        kpi("kpi_sessions", "Organic sessions", "sessions", 10, "k1", "Visits from search", "Sessions that began on an organic search result.", ),
        kpi("kpi_clicks", "Clicks", "clicks", 11, "k1", "Result clicks", "Clicks on your pages in the search results."),
        kpi("kpi_impressions", "Impressions", "impressions", 20, "k2", "Times shown", "How often a page appeared in a search result."),
        kpi("kpi_ctr", "Click-through rate", "ctr", 21, "k2", "Clicks / impressions", "Change shown in percentage points."),
        kpi("kpi_position", "Average position", "position", 30, "k3", "Lower is better", "Impression-weighted. A falling number is an improvement."),
        kpi("kpi_conversions", "Conversions from organic", "conversions", 31, "k3", "Orders and sign-ups",
            "Conversions on sessions that arrived from organic search."),
    ]
    trend_fig = fig([
        {"type": "scatter", "mode": "lines", "name": "Daily clicks", "x": "@date", "y": "@clicks",
         "line": {"width": 1, "color": "rgba(159,179,200,0.45)"}, "hovertemplate": "%{x|%d %b %Y}: %{y:,.0f} clicks<extra></extra>"},
        {"type": "scatter", "mode": "lines", "name": "7-day average", "x": "@date", "y": "@clicks_7d",
         "line": {"width": 2.6, "color": BLUE}, "hovertemplate": "%{x|%d %b %Y}: %{y:,.0f} (7-day average)<extra></extra>"}],
        {"margin": M, "legend": LEGEND, "shapes": event_shapes(), "annotations": event_labels(),
         "yaxis": {"title": "Organic clicks per day", "tickformat": ",.0f"},
         "xaxis": {"type": "date", "rangeslider": {"visible": True, "autorange": False, "range": ["@date[0]", "@date[-1]"], "thickness": 0.08},
                   "rangeselector": {"bgcolor": "rgba(128,128,128,0.2)", "activecolor": "rgba(128,128,128,0.5)", "buttons": [
                       {"count": 3, "label": "3m", "step": "month", "stepmode": "backward"},
                       {"count": 6, "label": "6m", "step": "month", "stepmode": "backward"},
                       {"step": "all", "label": "All"}]}}}, "400px")
    t.append(data_tile("trend", "Organic clicks per day", "overview", 2, 0, 12, trend_fig,
                       card={"badge": {"text": "Synthetic events", "level": "info",
                                       "detail": "Dotted lines mark invented updates and site releases. They are not real search engine updates."}}))
    gcol = {"desks": BLUE, "chairs": "#9b8cff", "accessories": GREEN, "guides": AMBER, "learn": RED, "brand": GREY}
    grp = fig([{"type": "scatter", "mode": "lines", "name": label, "x": "@week_end", "y": "@clicks", "line": {"width": 2.2, "color": gcol[g]},
                "transforms": [{"type": "filter", "target": "@group", "operation": "=", "value": label}],
                "hovertemplate": label + ", %{x|%d %b %Y}: %{y:,.0f} clicks<extra></extra>"} for g, label in model.GROUPS],
              {"margin": {"t": 40, "r": 12, "b": 42, "l": 60}, "legend": {"orientation": "h", "y": 1.16, "x": 0}, "shapes": event_shapes(),
               "yaxis": {"title": "Clicks per week", "tickformat": ",.0f"}, "xaxis": {"type": "date"}}, "340px")
    t.append(data_tile("groups", "Weekly clicks by page group", "overview", 3, 0, 12, grp))
    notes = ("<div class=\"md-cols-3\">"
             "<div class=\"md-callout-warn\"><strong>A dip and a recovery.</strong> After Synthetic update 1 the How-to pages slide for about a "
             "month, then climb back. Filter Page group to How-to to isolate it.</div>"
             "<div class=\"md-callout-ok\"><strong>One group surges.</strong> After Synthetic update 2 the Buying guides keep climbing and "
             "become a large share of clicks. The backlinks page shows the link campaign behind it.</div>"
             "<div class=\"md-callout-bad\"><strong>A mobile regression.</strong> The May release slows mobile pages; category rankings on "
             "mobile slip a few weeks later and return after the fix. Set Device to Mobile.</div></div>")
    t.append(md("story", 4, 0, 12, notes, title="What to look for", color="secondary", html=True))
    return t


# --------------------------------------------------------------------------------------- page 2 ----
STATUS = {"text-danger fw-semibold": "params.value == 'Decaying'", "text-warning fw-semibold": "params.value == 'Watch'"}
UPDOWN = {"text-success": "params.value > 0", "text-danger": "params.value < 0"}


def detail_page():
    t = [md("intro", 0, 0, 12, [
        "## Keywords, pages and technical health: Fennimar Workspace",
        "<div class=\"md-callout-info\"><strong>Synthetic data.</strong> A fictional company, generated keywords and rankings. "
        "Filters apply to every tile here, except where a tile says otherwise.</div>"], html=True)]
    t += controls()
    t.append(md("kw_note", 1, 6, 3, [
        "Rank is the average position, weighted by impressions. Now is the last 7 days; then is the 7 days ending one period ago. "
        "Positive movement is an improvement. Volume is monthly searches in the primary market."], title="Rank now and then",
        color="secondary", stack="rail"))
    kw = {"type": "table", "config": {"page_size": 10, "height": "500px", "column_defs": [
        {"field": "keyword", "headerName": "Keyword", "pinned": "left", "width": 220},
        {"field": "intent", "headerName": "Intent", "width": 120},
        {"field": "type", "headerName": "Type", "width": 120, "cellClassRules": {"text-info fw-semibold": "params.value == 'Branded'"}},
        {"field": "page", "headerName": "Landing page", "flex": 1, "minWidth": 200},
        {"field": "volume", "headerName": "Volume", "format": "integer", "width": 110},
        {"field": "clicks", "headerName": "Clicks", "format": "integer", "sort": "desc", "width": 110},
        {"field": "rank_then", "headerName": "Rank then", "format": "number:1", "width": 125},
        {"field": "rank_now", "headerName": "Rank now", "format": "number:1", "width": 120},
        {"field": "movement", "headerName": "Move", "width": 100, "cellClassRules": {
            "text-success fw-semibold": "params.data.rank_change >= 0.5", "text-danger fw-semibold": "params.data.rank_change <= -0.5"}}]}}
    t.append(data_tile("keywords", "Tracked keywords", "detail", 2, 0, 12, kw, artifact={"download": True}))
    pg = {"type": "table", "config": {"page_size": 10, "height": "420px", "column_defs": [
        {"field": "page", "headerName": "Landing page", "pinned": "left", "flex": 1, "minWidth": 200},
        {"field": "clicks", "headerName": "Clicks", "format": "integer", "sort": "desc", "width": 95},
        {"field": "change_pct", "headerName": "vs prior", "format": "percent:1", "width": 100, "cellClassRules": UPDOWN},
        {"field": "ctr_pct", "headerName": "CTR", "format": "percent:2", "width": 90},
        {"field": "position", "headerName": "Position", "format": "number:1", "width": 100},
        {"field": "conversions", "headerName": "Conv.", "format": "integer", "width": 90}]}}
    t.append(data_tile("pages", "Top landing pages", "detail", 3, 0, 6, pg, artifact={"download": True}))
    dc = {"type": "table", "config": {"page_size": 10, "height": "420px", "column_defs": [
        {"field": "page", "headerName": "Page", "pinned": "left", "flex": 1, "minWidth": 190},
        {"field": "change_pct", "headerName": "Change", "format": "percent:1", "width": 95, "cellClassRules": UPDOWN},
        {"field": "lost_clicks", "headerName": "Clicks lost", "format": "integer", "sort": "desc", "width": 105},
        {"field": "last_updated", "headerName": "Last updated", "format": "date", "width": 120},
        {"field": "status", "headerName": "Status", "width": 100, "cellClassRules": STATUS}]}}
    t.append(data_tile("decay", "Content decay", "detail", 3, 1, 6, dc, color="warning",
                       card={"badge": {"text": "90 days vs prior 90", "level": "warning",
                                       "detail": "Pages that lost at least 8% of their clicks. The Period filter does not apply here."}}))
    aud = fig([
        {"type": "bar", "orientation": "h", "x": "@share_pct", "y": "@label", "customdata": "@change_pct", "name": "Device",
         "transforms": [{"type": "filter", "target": "@dimension", "operation": "=", "value": "device"}],
         "texttemplate": "%{x:.1f}%", "textposition": "outside", "cliponaxis": False, "xaxis": "x", "yaxis": "y",
         "hovertemplate": "%{y}: %{x:.1f}% of clicks (%{customdata:+.1f}% vs prior)<extra></extra>"},
        {"type": "bar", "orientation": "h", "x": "@share_pct", "y": "@label", "customdata": "@change_pct", "name": "Country",
         "transforms": [{"type": "filter", "target": "@dimension", "operation": "=", "value": "country"}],
         "texttemplate": "%{x:.1f}%", "textposition": "outside", "cliponaxis": False, "xaxis": "x2", "yaxis": "y2",
         "hovertemplate": "%{y}: %{x:.1f}% of clicks (%{customdata:+.1f}% vs prior)<extra></extra>"}],
        {"margin": {"t": 30, "r": 40, "b": 42, "l": 110}, "showlegend": False, "bargap": 0.35,
         "xaxis": {"domain": [0, 0.42], "title": "Share of clicks (%)", "range": [0, 100]},
         "yaxis": {"anchor": "x", "categoryorder": "total ascending"},
         "xaxis2": {"domain": [0.62, 1], "title": "Share of clicks (%)", "range": [0, 70]},
         "yaxis2": {"anchor": "x2", "categoryorder": "total ascending"},
         "annotations": [{"text": "By device", "x": 0, "xref": "paper", "y": 1.0, "yref": "paper", "xanchor": "left", "yanchor": "bottom",
                          "showarrow": False, "font": {"size": 12}},
                         {"text": "By country", "x": 0.62, "xref": "paper", "y": 1.0, "yref": "paper", "xanchor": "left",
                          "yanchor": "bottom", "showarrow": False, "font": {"size": 12}}]}, "340px")
    t.append(data_tile("audience", "Device and country split", "detail", 1, 1, 9, aud))
    bl_fig = fig([
        {"type": "bar", "name": "New links", "x": "@week_end", "y": "@new_links", "marker": {"color": GREEN}, "xaxis": "x", "yaxis": "y",
         "hovertemplate": "%{x|%d %b %Y}: %{y} new<extra></extra>"},
        {"type": "bar", "name": "Lost links", "x": "@week_end", "y": "@lost_links", "marker": {"color": RED}, "xaxis": "x", "yaxis": "y",
         "hovertemplate": "%{x|%d %b %Y}: %{y} lost<extra></extra>"},
        {"type": "scatter", "mode": "lines", "name": "Referring domains", "x": "@week_end", "y": "@referring_domains",
         "line": {"color": BLUE, "width": 2.4}, "xaxis": "x2", "yaxis": "y2", "hovertemplate": "%{x|%d %b %Y}: %{y:,} domains<extra></extra>"}],
        {"margin": {"t": 40, "r": 12, "b": 42, "l": 64}, "barmode": "relative", "bargap": 0.2,
         "legend": {"orientation": "h", "y": 1.12, "x": 0},
         "xaxis": {"type": "date", "anchor": "y", "showticklabels": False}, "yaxis": {"domain": [0.42, 1], "title": "Links per week"},
         "xaxis2": {"type": "date", "anchor": "y2", "matches": "x"},
         "yaxis2": {"domain": [0, 0.32], "title": "Domains", "tickformat": ",.0f"}}, "340px")
    t.append(data_tile("backlinks", "Backlinks by week and referring domains", "detail", 5, 0, 12, bl_fig,
                       card={"badge": {"text": "Page group only", "level": "info",
                                       "detail": "Backlinks respond to the Page group filter. Device, country and query type do not apply."}}))
    thr = [("Desktop", BLUE), ("Mobile", AMBER), ("Tablet", GREY)]
    cwv = fig([{"type": "bar", "name": d, "x": "@metric", "y": "@pass_pct", "marker": {"color": c},
                "transforms": [{"type": "filter", "target": "@device", "operation": "=", "value": d}],
                "hovertemplate": d + ", %{x}: %{y:.1f}% of visits<extra></extra>"} for d, c in thr],
              {"margin": {"t": 40, "r": 12, "b": 48, "l": 56}, "barmode": "group", "legend": {"orientation": "h", "y": 1.14, "x": 0},
               "yaxis": {"title": "Visits on passing pages (%)", "range": [0, 100]},
               "shapes": [{"type": "line", "xref": "paper", "x0": 0, "x1": 1, "yref": "y", "y0": model.CWV_PASS_SHARE * 100,
                           "y1": model.CWV_PASS_SHARE * 100, "line": {"color": RED, "dash": "dash", "width": 1.2}}],
               "annotations": [{"x": 1, "xref": "paper", "xanchor": "right", "y": model.CWV_PASS_SHARE * 100, "yref": "y", "yanchor": "bottom",
                                "text": "75% of loads good = pass", "showarrow": False, "font": {"size": 11, "color": RED}}]}, "380px")
    t.append(data_tile("cwv_now", "Core Web Vitals pass rate", "detail", 4, 0, 5, cwv,
                       card={"badge": {"text": "LCP 2.5 s · INP 200 ms · CLS 0.1", "level": "info",
                                       "detail": "The good thresholds. A page passes a vital when 75% of its loads are good. Responds to Device, Page group and Period."}}))
    lines = [("LCP good", "@lcp_pass", BLUE), ("INP good", "@inp_pass", GREEN), ("CLS good", "@cls_pass", GREY)]
    cr = fig([{"type": "scatter", "mode": "lines", "name": n, "x": "@week_end", "y": y, "line": {"color": c, "width": 2},
               "xaxis": "x", "yaxis": "y", "hovertemplate": "%{x|%d %b %Y}: %{y:.1f}% (mobile)<extra>" + n + "</extra>"} for n, y, c in lines]
             + [{"type": "scatter", "mode": "lines", "name": "Mobile position", "x": "@week_end", "y": "@pos_mobile",
                 "line": {"color": AMBER, "width": 2.4}, "xaxis": "x2", "yaxis": "y2",
                 "hovertemplate": "%{x|%d %b %Y}: position %{y:.2f}<extra>Mobile</extra>"},
                {"type": "scatter", "mode": "lines", "name": "Desktop position", "x": "@week_end", "y": "@pos_desktop",
                 "line": {"color": BLUE, "width": 2.4, "dash": "dot"}, "xaxis": "x2", "yaxis": "y2",
                 "hovertemplate": "%{x|%d %b %Y}: position %{y:.2f}<extra>Desktop</extra>"}],
             {"margin": {"t": 40, "r": 12, "b": 42, "l": 60}, "legend": {"orientation": "h", "y": 1.12, "x": 0}, "shapes": event_shapes(),
              "xaxis": {"type": "date", "anchor": "y", "showticklabels": False},
              "yaxis": {"domain": [0.5, 1], "title": "Mobile visits good (%)", "range": [40, 100]},
              "xaxis2": {"type": "date", "anchor": "y2", "matches": "x"},
              "yaxis2": {"domain": [0, 0.4], "title": "Avg position", "autorange": "reversed"}}, "380px")
    t.append(data_tile("cwv_rank", "Mobile Core Web Vitals and average position", "detail", 4, 1, 7, cr, color="info"))
    return t


def _clean(layout):
    return json.loads(json.dumps(layout, ensure_ascii=False))


PAGES = [
    ("overview", "Search performance", "KPIs with period-over-period change, the daily clicks trend with event markers, and clicks by page group.",
     overview_page),
    ("keywords", "Keywords and pages", "Keyword rankings, landing pages, content decay, audience, Core Web Vitals and backlinks.", detail_page),
]


def build(version=VERSION):
    module = {
        "schema_version": "1.0",
        "module_id": MODULE_ID,
        "module_type": "multi_page_app",
        "navigation_type": "tabs",
        "label": "SEO Tracker",
        "description": "A marketing SEO dashboard for a fictional company, with synthetic data: 18 months of daily organic search "
                       "performance, keyword rankings, landing pages and content decay, Core Web Vitals and backlinks, with invented "
                       "search updates and a mobile regression in the story.",
        "version": version,
        "service_dependencies": [
            {"service_type": "lambda", "name": "seo_tracker.overview and .detail", "required": True},
            {"service_type": "s3", "name": "stratabi system bucket (tile results)", "required": True},
        ],
        "lambdas": [{"function_id": n, "handler": h, "runtime": RUNTIME, "memory_mb": MEMORY_MB, "timeout_seconds": TIMEOUT_S,
                     "trigger": "dashboard_event", "description": d} for n, h, d in FUNCTIONS],
        "pages": [{"page_id": pid, "label": label, "description": desc, "layout": _clean(fn())} for pid, label, desc, fn in PAGES],
        "metadata": {"author": "Shaleio", "tags": ["marketing", "seo", "dashboard", "demo", "synthetic"]},
    }
    (HERE / "module.json").write_text(json.dumps(module, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (HERE / "local-pages").mkdir(exist_ok=True)
    for p in module["pages"]:
        name = f"seo_tracker_{p['page_id']}"
        page = {"name": f"SEO Tracker: {p['label']} (synthetic data)", "description": p["description"], "layout": copy.deepcopy(p["layout"])}
        (HERE / "local-pages" / f"{name}.json").write_text(json.dumps(page, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return module


if __name__ == "__main__":
    v = sys.argv[sys.argv.index("--version") + 1] if "--version" in sys.argv else VERSION
    build(v)
    print("wrote module.json and local-pages/seo_tracker_*.json", v)
