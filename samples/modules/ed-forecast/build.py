"""Build the module's manifest from one page definition.

  module.json                    the module: type app, two Lambdas, the page (native controls, KPI cards, charts, table)
  local-pages/ed_forecast.json   the same tiles over cache execs (what run_local.py --check renders without AWS)

Usage: python build.py [--version 1.9.0]
"""
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE / "src" / "edfc"))
import handler  # noqa: E402
import hospital  # noqa: E402

MODULE_ID = "ed_forecast"
VERSION = "1.9.0"
FUNCTIONS = [  # lambda_index 0, 1
    ("forecast", "handler.forecast_handler",
     "Arrivals forecast, admissions and the bed census over the horizon with the scenario applied: tiles "
     "census_chart, arrivals_chart, kpi_peak, kpi_days, projection_table."),
    ("history", "handler.history_handler",
     "Backtest of arrivals and census, the seasonal pattern and the hour-by-weekday pattern: tiles kpi_accuracy, "
     "season_chart, pattern_heatmap. They load once."),
]
IDX = {name: i for i, (name, _, _) in enumerate(FUNCTIONS)}
RUNTIME, MEMORY_MB, TIMEOUT_S = "python3.13", 1769, 20

# Which controls each tile follows: a tile re-runs only when something it depends on changes.
ARRIVALS = ["ctl_horizon", "ctl_level", "ctl_surge"]
ALL = ARRIVALS + ["ctl_beds", "ctl_threshold", "ctl_los"]

BAND = "rgba(74,163,255,0.18)"
BLUE, AMBER, GREY, RED, VIOLET = "#4aa3ff", "#f2b84b", "#9fb3c8", "#e5534b", "#b48ef0"


def tile(tid, title, row, order, width, fn, block, color="info", watch=ALL, stack=None, **extra):
    t = {"id": tid, "title": title, "position": {"row": row, "order": order, "width": width},
         "card": {"color": color, "outline": True}, "exec": {"__source__": fn}, "block": block}
    if watch:
        t["triggered_by"] = watch
        t["load"] = {"mode": "input", "keep_previous": True}
        t["controls"] = {"run_button": False}
    if stack:
        t["position"]["stack"] = stack
    t.update(extra)
    return t


def kpi(tid, title, order, template, fn="forecast", watch=ALL):
    return tile(tid, title, 1, order, 3, fn, {"type": "markdown", "config": {"template": template, "content": "..."}},
                "primary", watch, stack="rail")


def control(tid, order, border, block):
    return {"id": tid, "position": {"row": 1, "order": order, "width": 3, "stack": "rail"},
            "card": {"color": "secondary", "outline": True, "visible": False, "border": border}, "block": block}


def select(iid, label, options, value):
    return {"type": "input_select", "config": {"input_id": iid, "label": label, "component": "dropdown",
                                               "options": options, "value": value, "clearable": False,
                                               "label_position": "left", "label_width": "6.5rem"}}


def slider(iid, label, lo, hi, step, value):
    return {"type": "input_range", "config": {"input_id": iid, "label": label, "min": lo, "max": hi, "step": step,
                                              "value": value, "label_position": "top"}}


CONTROLS = [
    control("ctl_horizon", 0, "top", select("horizon", "Horizon",
            [{"label": f"{h} days", "value": str(h)} for h in handler.HORIZONS], "14")),
    control("ctl_level", 1, "middle", select("level", "Interval",
            [{"label": f"{v}%", "value": str(v)} for v in handler.LEVELS], "90")),
    control("ctl_threshold", 2, "middle", select("threshold", "Alert at",
            [{"label": f"{v}% occupancy", "value": str(v)} for v in handler.THRESHOLDS], "95")),
    control("ctl_surge", 3, "middle", slider("surge", "Arrivals surge (%)", -20, 50, 5, 0)),
    control("ctl_beds", 4, "middle", slider("beds", "Staffed beds", 280, 400, 5, hospital.BEDS)),
    control("ctl_los", 5, "bottom", slider("los", "Length of stay change (%)", -20, 20, 5, 0)),
]

INTRO = (
    "<span class=\"md-badge md-badge-warn\">Synthetic hospital</span> **ED Forecast.** A fictional regional "
    "hospital's emergency department, January 2024 to November 2026: hourly arrivals with weekly and time-of-day "
    "patterns, a flu season every winter and holiday dips, admissions and a midnight bed census. The page forecasts "
    "arrivals with the same SARIMA engine as the cost-forecast example (weekly season instead of monthly), turns them "
    "into beds through the length-of-stay distribution, and counts the days over your alert level. Try a 15% surge, "
    "or open ten more beds."
)

METHODS = (
    "**Methods.** Daily arrivals are adjusted for the flu season (an annual index: each day of the year against a "
    "365-day moving average, smoothed) and holidays, and the last 182 days get a SARIMA with a weekly season, the "
    "order chosen by AICc. 1,000 seeded paths are drawn from the forecast's joint distribution and put back on the "
    "calendar with the surge applied. Admissions use the last 56 days' admission rate, drawn per path with the spread "
    "by which that rate has missed the next fortnight over the past year; elective admissions their weekday pattern. "
    "Each admission stays in a bed with the probability given by a lognormal length of stay fitted to the last year's "
    "stays, shifted by the length-of-stay control; patients already in beds stay with the conditional probability "
    "given the time they have spent. A day is over when the census tops alert x beds; the card adds up the "
    "probabilities. Backtest: twelve blind 14-day runs of the whole projection, four weeks apart. numpy only; the "
    "forecaster is cross-checked against statsmodels in the module's tests. **Data.** Synthetic, generated with a "
    "fixed seed; no real patients."
)

LAYOUT = [
    {"id": "intro", "position": {"row": 0, "order": 0, "width": 12}, "card": {"show_header": False, "visible": False},
     "block": {"type": "markdown", "config": {"html": "basic", "content": INTRO}}},
    *CONTROLS,
    kpi("kpi_peak", "Peak bed census", 6,
        "### {peak_occ:.0f}% on {peak_day}\n{peak_census:.0f} of {beds} staffed beds in the next {horizon} days "
        "(median): {room}. Last midnight census: {now} ({now_occ:.0f}%)."),
    kpi("kpi_days", "Days over the alert level", 7,
        "### {expected_days:.1f} days expected\nAbove {threshold_pct:.0f}% occupancy in the next {horizon} days; "
        "{likely_days} more likely than not. {first} Over capacity: {full_days:.1f} days expected."),
    kpi("kpi_accuracy", "Backtest: the past year, run blind", 8,
        "### {mape_census:.1f}% census error\n{runs} blind {horizon}-day runs: census MAPE {mape_census:.1f}% "
        "(keeping the last census: {mape_census_naive:.1f}%), arrivals {mape_arrivals:.1f}% (same weekday last week: "
        "{mape_arrivals_naive:.1f}%). The 90% band held {inside} of {days} days ({inside_pct:.0f}%).",
        fn="history", watch=None),
    tile("census_chart", "Midnight bed census: the last 8 weeks and the forecast", 1, 9, 9, "forecast",
         {"type": "plotly", "config": {"theme_colors": True, "height": "470px", "figure": {
             "data": [
                 {"type": "scatter", "mode": "lines", "x": "@day", "y": "@hi", "line": {"width": 0},
                  "showlegend": False, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "lines", "name": "@band_label[0]", "x": "@day", "y": "@lo",
                  "line": {"width": 0}, "fill": "tonexty", "fillcolor": BAND, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "lines+markers", "name": "Census", "x": "@day", "y": "@census",
                  "line": {"color": GREY, "width": 2}, "marker": {"size": 4},
                  "hovertemplate": "%{x|%a %d %b}: %{y:.0f} beds<extra>Census</extra>"},
                 {"type": "scatter", "mode": "lines", "name": "Forecast (median)", "x": "@day", "y": "@median",
                  "line": {"color": BLUE, "width": 2.5, "dash": "dash"},
                  "hovertemplate": "%{x|%a %d %b}: %{y:.0f} beds<extra>Forecast</extra>"},
                 {"type": "scatter", "mode": "markers", "name": "More likely than not over the alert",
                  "x": "@day", "y": "@likely_over", "marker": {"size": 11, "color": RED, "symbol": "circle-open",
                                                               "line": {"width": 2}},
                  "hovertemplate": "%{x|%a %d %b}: likely over<extra></extra>"},
                 {"type": "scatter", "mode": "lines", "name": "@threshold_label[0]", "x": "@day", "y": "@threshold_beds",
                  "line": {"color": AMBER, "width": 1.5, "dash": "dot"}, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "lines", "name": "@beds_label[0]", "x": "@day", "y": "@beds",
                  "line": {"color": RED, "width": 1.5}, "hoverinfo": "skip"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 40, "l": 56},
                        "xaxis": {"type": "date"},
                        "yaxis": {"title": "patients in a bed at midnight", "tickformat": ",.0f"},
                        "legend": {"orientation": "h", "y": -0.14}}}}}, stack="main"),
    tile("arrivals_chart", "ED arrivals per day: the last 8 weeks and the forecast", 1, 10, 9, "forecast",
         {"type": "plotly", "config": {"theme_colors": True, "height": "380px", "figure": {
             "data": [
                 {"type": "scatter", "mode": "lines", "x": "@day", "y": "@hi", "line": {"width": 0},
                  "showlegend": False, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "lines", "name": "@band_label[0]", "x": "@day", "y": "@lo",
                  "line": {"width": 0}, "fill": "tonexty", "fillcolor": BAND, "hoverinfo": "skip"},
                 {"type": "bar", "name": "Arrivals", "x": "@day", "y": "@arrivals", "marker": {"color": GREY},
                  "hovertemplate": "%{x|%a %d %b}: %{y:.0f}<extra>Arrivals</extra>"},
                 {"type": "scatter", "mode": "lines+markers", "name": "@forecast_label[0]", "x": "@day", "y": "@median",
                  "line": {"color": BLUE, "width": 2.5}, "marker": {"size": 5},
                  "hovertemplate": "%{x|%a %d %b}: %{y:.0f}<extra>Forecast</extra>"},
                 {"type": "scatter", "mode": "lines", "name": "Without the surge", "x": "@day", "y": "@base",
                  "line": {"color": AMBER, "width": 1.5, "dash": "dot"},
                  "hovertemplate": "%{x|%a %d %b}: %{y:.0f}<extra>Without surge</extra>"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 40, "l": 56}, "bargap": 0.25,
                        "xaxis": {"type": "date"}, "yaxis": {"title": "arrivals per day", "tickformat": ",.0f"},
                        "legend": {"orientation": "h", "y": -0.18}}}}}, watch=ARRIVALS, stack="main"),
    tile("season_chart", "Three years of arrivals: weekly noise, winter flu, holiday dips", 2, 0, 7, "history",
         {"type": "plotly", "config": {"theme_colors": True, "height": "400px", "figure": {
             "data": [
                 {"type": "scatter", "mode": "lines", "name": "Arrivals per day", "x": "@day", "y": "@arrivals",
                  "line": {"color": "rgba(159,179,200,0.45)", "width": 1},
                  "hovertemplate": "%{x|%a %d %b %Y}: %{y:.0f}<extra></extra>"},
                 {"type": "scatter", "mode": "lines", "name": "28-day mean", "x": "@day", "y": "@mean28",
                  "line": {"color": BLUE, "width": 2.5}, "hovertemplate": "%{x|%d %b %Y}: %{y:.0f}<extra>28-day mean</extra>"},
                 {"type": "scatter", "mode": "markers", "name": "Public holiday", "x": "@day", "y": "@holiday",
                  "marker": {"color": AMBER, "size": 7, "symbol": "triangle-down"},
                  "hovertemplate": "%{x|%a %d %b %Y}: %{y:.0f}<extra>Holiday</extra>"},
                 {"type": "scatter", "mode": "lines", "name": "Seasonal index", "x": "@day", "y": "@season_pct",
                  "yaxis": "y2", "line": {"color": VIOLET, "width": 2},
                  "hovertemplate": "%{x|%d %b}: %{y:+.1f}%<extra>Season</extra>"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 36, "l": 56},
                        "xaxis": {"type": "date", "anchor": "y2"},
                        "yaxis": {"title": "arrivals per day", "domain": [0.36, 1.0]},
                        "yaxis2": {"title": "season %", "domain": [0.0, 0.26], "ticksuffix": "%", "anchor": "x"},
                        "legend": {"orientation": "h", "y": -0.12}}}}}, watch=None),
    tile("pattern_heatmap", "Arrivals by hour and weekday, last 13 weeks", 2, 1, 5, "history",
         {"type": "plotly", "config": {"theme_colors": True, "height": "400px", "figure": {
             "data": [{"type": "heatmap", "x": "@hour", "y": "@weekday", "z": "@arrivals", "colorscale": "Blues",
                       "colorbar": {"title": {"text": "per hour"}, "thickness": 12},
                       "hovertemplate": "%{y} %{x}:00: %{z:.1f} arrivals<extra></extra>"}],
             "layout": {"margin": {"t": 10, "r": 10, "b": 40, "l": 48},
                        "xaxis": {"title": "hour of day", "dtick": 3},
                        "yaxis": {"autorange": "reversed",
                                  "categoryorder": "array", "categoryarray": handler.WEEKDAYS}}}}}, watch=None),
    tile("projection_table", "Daily plan: arrivals, admissions, beds and the odds of going over", 3, 0, 12, "forecast",
         {"type": "table", "config": {"page_size": 14, "height": "420px", "column_defs": [
             {"field": "date", "headerName": "Day", "format": "date", "pinned": "left", "width": 120, "filter": False},
             {"field": "dow", "headerName": "Weekday", "width": 100, "filter": False},
             {"field": "arrivals", "headerName": "Arrivals", "format": "integer", "width": 104, "filter": False},
             {"field": "ed_admissions", "headerName": "ED admits", "format": "integer", "width": 110, "filter": False},
             {"field": "electives", "headerName": "Electives", "format": "number:0", "width": 108, "filter": False},
             {"field": "census", "headerName": "Census", "format": "integer", "width": 100, "filter": False},
             {"field": "census_lo", "headerName": "Low", "format": "integer", "width": 86, "filter": False},
             {"field": "census_hi", "headerName": "High", "format": "integer", "width": 86, "filter": False},
             {"field": "occupancy_pct", "headerName": "Occupancy", "format": "percent:1", "width": 116, "filter": False},
             {"field": "p_over_pct", "headerName": "Chance over", "format": "percent:0", "width": 124, "filter": False},
             {"field": "status", "headerName": "Status", "width": 100, "filter": False,
              "cellClassRules": {"text-danger fw-semibold": "params.value == 'Over'",
                                 "text-warning fw-semibold": "params.value == 'Watch'",
                                 "text-success": "params.value == 'OK'"}}]}},
         "secondary", artifact={"download": True}),
    {"id": "methods", "position": {"row": 4, "order": 0, "width": 12}, "card": {"show_header": False, "visible": False},
     "block": {"type": "markdown", "config": {"content": METHODS, "style": {"fontSize": "0.85rem", "opacity": 0.8}}}},
]


def resolve(layout, make):
    out = copy.deepcopy(layout)
    for t in out:
        if isinstance(t.get("exec"), dict) and "__source__" in t["exec"]:
            t["exec"] = make(t["exec"]["__source__"])
    return out


def build(version=VERSION):
    module = {
        "schema_version": "1.0",
        "module_id": MODULE_ID,
        "module_type": "app",
        "ui": {"card_style": "match"},
        "label": "ED Forecast",
        "description": "A fictional hospital's emergency department with synthetic data: SARIMA forecasts of daily "
                       "arrivals (the same engine as the cost-forecast example), admissions turned into a midnight "
                       "bed census through the length-of-stay distribution, and the days over an alert level under "
                       "a surge, bed or length-of-stay scenario. Every model runs in the module's Lambda functions.",
        "version": version,
        "service_dependencies": [
            {"service_type": "lambda", "name": "ed_forecast.forecast and .history", "required": True},
            {"service_type": "s3", "name": "stratabi system bucket (tile results)", "required": True},
        ],
        "lambdas": [{"function_id": n, "handler": h, "runtime": RUNTIME, "memory_mb": MEMORY_MB,
                     "timeout_seconds": TIMEOUT_S, "trigger": "dashboard_event", "description": d}
                    for n, h, d in FUNCTIONS],
        "layout": resolve(LAYOUT, lambda n: {"type": "lambda", "module_id": MODULE_ID, "lambda_index": IDX[n],
                                             "sync": True, "timeout_seconds": 20, "result_kind": "dataframe",
                                             "result_format": "parquet", "result_name": "result.parquet"}),
        "metadata": {"author": "Shaleio", "tags": ["healthcare", "forecasting", "sarima", "capacity", "scenario",
                                                   "demo", "synthetic"]},
    }
    (HERE / "module.json").write_text(json.dumps(module, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                                      newline="\n")
    # the same tiles over cache execs: what run_local.py --check renders without AWS
    page = {"name": MODULE_ID, "description": module["description"],
            "layout": resolve(LAYOUT, lambda n: {"type": "cache", "cache_s3_uri": f"s3://stratabi-mock/modules/{MODULE_ID}/@@.parquet"})}
    for t in page["layout"]:
        if "exec" in t:
            t["exec"]["cache_s3_uri"] = t["exec"]["cache_s3_uri"].replace("@@", t["id"])
    (HERE / "local-pages").mkdir(exist_ok=True)
    (HERE / "local-pages" / f"{MODULE_ID}.json").write_text(json.dumps(page, indent=2, ensure_ascii=False) + "\n",
                                                            encoding="utf-8", newline="\n")
    return module


if __name__ == "__main__":
    v = sys.argv[sys.argv.index("--version") + 1] if "--version" in sys.argv else VERSION
    build(v)
    print(f"wrote module.json and local-pages/{MODULE_ID}.json", v)
