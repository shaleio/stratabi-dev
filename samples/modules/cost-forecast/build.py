"""Build the module's manifest from one page definition.

  module.json                      the module: html_app type, two Lambdas, the app operation, the page
  local-pages/cost_forecast.json   the same tiles over cache execs (what run_local.py --check renders without AWS)

Usage: python build.py [--version 1.9.0]
"""
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE / "src" / "costfc"))
import handler  # noqa: E402
import ledger  # noqa: E402
import sarima  # noqa: E402

MODULE_ID = "cost_forecast"
VERSION = "1.9.0"
APP_BLOCK = "scenario_app"
FUNCTIONS = [  # lambda_index 0, 1
    ("forecast", "handler.forecast_handler",
     "SARIMA forecast with its interval, seasonal decomposition and the holdout backtest: tiles forecast_chart, "
     "decomposition, backtest_chart, kpi_forecast, kpi_accuracy. Also a direct call for any series."),
    ("drivers", "handler.drivers_handler",
     "Log-log driver regression and scenarios: tiles elasticities, kpi_scenario, projection_table, and the app "
     "operation scenario."),
]
IDX = {name: i for i, (name, _, _) in enumerate(FUNCTIONS)}
RUNTIME, MEMORY_MB, TIMEOUT_S = "python3.13", 1769, 20
# Which controls each tile follows: a tile re-runs only when something it depends on changes.
LINE = ["ctl_center", "ctl_category"]                                   # the ledger line
MODEL = LINE + ["ctl_level", "ctl_seasonal", "ctl_order"]               # the SARIMA fit and its interval
FORECAST = MODEL + ["ctl_horizon"]
WITH_SCENARIO = FORECAST + ["scenario"]                                 # "scenario" is set by the app

BAND = "rgba(74,163,255,0.18)"
BLUE, AMBER, GREY, VIOLET = "#4aa3ff", "#f2b84b", "#9fb3c8", "#b48ef0"
RANGE_BUTTONS = {"buttons": [{"count": 3, "label": "3 yr", "step": "year", "stepmode": "backward"},
                             {"step": "all", "label": "All"}],
                 "bgcolor": "rgba(128,128,128,0.2)", "activecolor": "rgba(128,128,128,0.5)", "x": 0, "y": 1.02}


def tile(tid, title, row, order, width, fn, block, color="info", watch=FORECAST, stack=None, **extra):
    t = {"id": tid, "title": title, "position": {"row": row, "order": order, "width": width},
         "card": {"color": color, "outline": True}, "triggered_by": watch,
         "load": {"mode": "input", "keep_previous": True}, "controls": {"run_button": False},
         "exec": {"__source__": fn}, "block": block}
    if stack:
        t["position"]["stack"] = stack
    t.update(extra)
    return t


def kpi(tid, title, order, template, fn="forecast", watch=FORECAST):
    return tile(tid, title, 1, order, 3, fn, {"type": "markdown", "config": {"template": template, "content": "..."}},
                "primary", watch, stack="rail")


def control(tid, order, border, block):
    return {"id": tid, "position": {"row": 1, "order": order, "width": 3, "stack": "rail"},
            "card": {"color": "secondary", "outline": True, "visible": False, "border": border}, "block": block}


def select(iid, label, options, value, component="dropdown"):
    return {"type": "input_select", "config": {"input_id": iid, "label": label, "component": component,
                                               "options": options, "value": value, "clearable": False,
                                               "label_position": "left", "label_width": "6.5rem"}}


def opts(pairs):
    return [{"label": a, "value": b} for a, b in pairs]


CONTROLS = [
    control("ctl_center", 0, "top", select("center", "Cost center",
            opts([("All cost centers", "ALL")] + [(c, c) for c in ledger.CENTERS]), "ALL")),
    control("ctl_category", 1, "middle", select("category", "Category",
            opts([("All categories", "ALL")] + [(c, c) for c in ledger.CATEGORIES]), "ALL")),
    control("ctl_horizon", 2, "middle", select("horizon", "Horizon",
            opts([(f"{h} months", str(h)) for h in handler.HORIZONS]), "12")),
    control("ctl_level", 3, "middle", select("level", "Interval",
            opts([(f"{lv}%", str(lv)) for lv in handler.LEVELS]), "95")),
    control("ctl_seasonal", 4, "middle", select("seasonal", "Seasonality",
            opts([("On", "on"), ("Off", "off")]), "on", component="radio")),
    control("ctl_order", 5, "bottom", select("order", "ARIMA order",
            opts([("Auto (AICc)", "auto")] + [(f"({p},{d},{q})", f"{p},{d},{q}") for p, d, q in sarima.ORDERS]),
            "auto")),
]

INTRO = (
    "<span class=\"md-badge md-badge-warn\">Synthetic ledger</span> **Cost Forecast.** A fictional manufacturer's "
    "monthly costs, January 2019 to November 2026, in four cost centers and six categories. Pick a ledger line and "
    "the model on the left; the tiles refit. Drag a driver's future path in the scenario designer, then Apply "
    "scenario: the forecast, the scenario card and the projection table follow. Pick Corporate, or the Labor or "
    "Maintenance category, and turn seasonality off: the holdout error grows two to four times. Every model is "
    "fitted live in the module's Lambda functions."
)

METHODS = (
    "**Methods.** SARIMA on log cost by exact Gaussian maximum likelihood, the order chosen by AICc in a stepwise "
    "search (Hyndman and Khandakar) or fixed by the ARIMA order control; the interval is the exact conditional "
    "forecast distribution, and the forecast is its median. Decomposition: classical multiplicative, a 2x12 moving "
    "average trend. Drivers: least squares of log cost on log headcount, production volume, CPI and energy price "
    "with month-of-year effects and Newey-West (HAC) intervals. A scenario multiplies the base forecast by "
    "exp(sum of b_k log(1 + d_k)), d_k being the driver's change against its own base path (an airline model). "
    "Backtest: refit on all but the last 12 months and score them against seasonal naive. numpy only, "
    "cross-checked against statsmodels in the module's tests. **Data.** Synthetic, generated with a fixed seed: "
    "the elasticities the generator used are drawn beside the fitted ones."
)

LAYOUT = [
    {"id": "intro", "position": {"row": 0, "order": 0, "width": 12}, "card": {"show_header": False, "visible": False},
     "block": {"type": "markdown", "config": {"html": "basic", "content": INTRO}}},
    *CONTROLS,
    kpi("kpi_forecast", "Forecast total", 7,
        "### ${total_m:,.1f} M\nNext {horizon} months, {what}. {level_pct}% range ${lo_m:,.1f} M to "
        "${hi_m:,.1f} M, {change_pct:+.1f}% on the last {horizon} months."),
    kpi("kpi_scenario", "Scenario effect, final month", 8, "### {impact_pct:+.1f}%\n{note}", "drivers", WITH_SCENARIO),
    kpi("kpi_accuracy", "Holdout accuracy", 9,
        "### {mape:.1f}% MAPE\nLast {holdout} months held out: {model} {verdict} seasonal naive "
        "({mape_naive:.1f}%). {inside} of {holdout} months inside the {level_pct}% band.", watch=MODEL),
    tile("forecast_chart", "Monthly cost: actual, base forecast and scenario", 1, 10, 9, "forecast",
         {"type": "plotly", "config": {"theme_colors": True, "height": "430px", "figure": {
             "data": [
                 {"type": "scatter", "mode": "lines", "x": "@month", "y": "@hi", "line": {"width": 0},
                  "showlegend": False, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "lines", "name": "@band_label[0]", "x": "@month", "y": "@lo",
                  "line": {"width": 0}, "fill": "tonexty", "fillcolor": BAND, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "lines", "name": "Actual", "x": "@month", "y": "@actual",
                  "line": {"color": GREY, "width": 2},
                  "hovertemplate": "%{x|%b %Y}: $%{y:,.2f} M<extra>Actual</extra>"},
                 {"type": "scatter", "mode": "lines", "name": "@base_label[0]", "x": "@month", "y": "@base",
                  "line": {"color": BLUE, "width": 2.5, "dash": "dash"},
                  "hovertemplate": "%{x|%b %Y}: $%{y:,.2f} M<extra>Base</extra>"},
                 {"type": "scatter", "mode": "lines", "name": "@scenario_label[0]", "x": "@month", "y": "@scenario",
                  "line": {"color": AMBER, "width": 3},
                  "hovertemplate": "%{x|%b %Y}: $%{y:,.2f} M<extra>Scenario</extra>"}],
             "layout": {"margin": {"t": 30, "r": 14, "b": 40, "l": 60},
                        "xaxis": {"type": "date", "rangeselector": RANGE_BUTTONS},
                        "yaxis": {"title": "USD millions per month", "tickformat": ",.1f"},
                        "legend": {"orientation": "h", "y": -0.12}}}}},
         stack="main", watch=WITH_SCENARIO),
    {"id": "scenario_app", "title": "Scenario designer: drag each driver's path, then Apply scenario",
     "position": {"row": 1, "order": 11, "width": 9, "stack": "main"},
     "card": {"color": "info", "outline": True},
     "block": {"type": "html_app", "config": {"params": ["scenario"], "height": "440px"}}},
    tile("decomposition", "Seasonal decomposition: trend, seasonal and residual", 2, 0, 6, "forecast",
         {"type": "plotly", "config": {"theme_colors": True, "height": "420px", "figure": {
             "data": [
                 {"type": "scatter", "mode": "lines", "name": "Observed", "x": "@month", "y": "@observed",
                  "line": {"color": GREY, "width": 1.5}, "hovertemplate": "%{x|%b %Y}: $%{y:,.2f} M<extra>Observed</extra>"},
                 {"type": "scatter", "mode": "lines", "name": "Trend", "x": "@month", "y": "@trend",
                  "line": {"color": BLUE, "width": 2.5}, "hovertemplate": "%{x|%b %Y}: $%{y:,.2f} M<extra>Trend</extra>"},
                 {"type": "scatter", "mode": "lines", "name": "Seasonal", "x": "@month", "y": "@seasonal_pct",
                  "yaxis": "y2", "line": {"color": AMBER, "width": 1.8},
                  "hovertemplate": "%{x|%b %Y}: %{y:+.1f}%<extra>Seasonal</extra>"},
                 {"type": "bar", "name": "Residual", "x": "@month", "y": "@residual_pct", "yaxis": "y3",
                  "marker": {"color": VIOLET}, "hovertemplate": "%{x|%b %Y}: %{y:+.1f}%<extra>Residual</extra>"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 36, "l": 60}, "showlegend": False,
                        "xaxis": {"type": "date", "anchor": "y3"},
                        "yaxis": {"title": "$M / month", "domain": [0.52, 1.0], "tickformat": ",.1f"},
                        "yaxis2": {"title": "seasonal %", "domain": [0.27, 0.47], "anchor": "x", "ticksuffix": "%"},
                        "yaxis3": {"title": "residual %", "domain": [0.0, 0.22], "anchor": "x", "ticksuffix": "%"}}}}},
         watch=LINE),
    tile("backtest_chart", "Holdout backtest: the last 12 months, forecast blind", 2, 1, 6, "forecast",
         {"type": "plotly", "config": {"theme_colors": True, "height": "420px", "figure": {
             "data": [
                 {"type": "scatter", "mode": "lines", "x": "@month", "y": "@hi", "line": {"width": 0},
                  "showlegend": False, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "lines", "name": "Interval", "x": "@month", "y": "@lo",
                  "line": {"width": 0}, "fill": "tonexty", "fillcolor": BAND, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "lines+markers", "name": "Actual", "x": "@month", "y": "@actual",
                  "line": {"color": GREY, "width": 2}, "marker": {"size": 4},
                  "hovertemplate": "%{x|%b %Y}: $%{y:,.2f} M<extra>Actual</extra>"},
                 {"type": "scatter", "mode": "lines", "name": "@lab_model[0]", "x": "@month", "y": "@holdout_fc",
                  "line": {"color": BLUE, "width": 2.5, "dash": "dash"},
                  "hovertemplate": "%{x|%b %Y}: $%{y:,.2f} M<extra>Model</extra>"},
                 {"type": "scatter", "mode": "lines", "name": "@lab_naive[0]", "x": "@month", "y": "@naive",
                  "line": {"color": VIOLET, "width": 1.6, "dash": "dot"},
                  "hovertemplate": "%{x|%b %Y}: $%{y:,.2f} M<extra>Seasonal naive</extra>"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 40, "l": 60},
                        "xaxis": {"type": "date"},
                        "yaxis": {"title": "USD millions per month", "tickformat": ",.1f"},
                        "shapes": [{"type": "line", "x0": "@month[24]", "x1": "@month[24]", "y0": 0, "y1": 1,
                                    "yref": "paper", "line": {"color": "rgba(128,128,128,0.6)", "dash": "dot", "width": 1}}],
                        "annotations": [{"x": "@month[24]", "y": 1, "yref": "paper", "text": "holdout starts",
                                         "showarrow": False, "xanchor": "left", "yanchor": "top",
                                         "font": {"size": 11, "color": "rgba(128,128,128,0.9)"}}],
                        "legend": {"orientation": "h", "y": -0.14}}}}}, watch=MODEL),
    tile("elasticities", "Driver elasticities: % cost change per 1% driver change", 3, 0, 4, "drivers",
         {"type": "plotly", "config": {"theme_colors": True, "height": "400px", "figure": {
             "data": [
                 {"type": "scatter", "mode": "markers", "name": "@band_label[0]", "x": "@elasticity", "y": "@label",
                  "marker": {"size": 11, "color": BLUE},
                  "error_x": {"type": "data", "symmetric": False, "array": "@err_hi", "arrayminus": "@err_lo",
                              "color": BLUE, "thickness": 2, "width": 6},
                  "hovertemplate": "%{y}: %{x:.2f}<extra></extra>"},
                 {"type": "scatter", "mode": "markers", "name": "@gen_label[0]",
                  "x": "@generator", "y": "@label",
                  "marker": {"size": 12, "symbol": "diamond-open", "color": AMBER, "line": {"width": 2}},
                  "hovertemplate": "Generator: %{x:.2f}<extra></extra>"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 44, "l": 120},
                        "xaxis": {"title": "elasticity", "zeroline": True},
                        "yaxis": {"automargin": True},
                        "legend": {"orientation": "h", "y": -0.2}}}}}, watch=LINE + ["ctl_level"]),
    tile("projection_table", "Monthly projection: base and scenario (the download adds the interval)", 3, 1, 8, "drivers",
         {"type": "table", "config": {"page_size": 12, "height": "400px", "column_defs": [
             {"field": "period", "headerName": "Month", "pinned": "left", "width": 96, "filter": False},
             {"field": "base", "headerName": "Base $M", "format": "number:2", "width": 112, "filter": False},
             {"field": "scenario", "headerName": "Scenario $M", "format": "number:2", "width": 128, "filter": False},
             {"field": "change_pct", "headerName": "Change", "format": "percent:1", "width": 100, "filter": False,
              "cellClassRules": {"text-warning fw-semibold": "params.value > 0.05",
                                 "text-success fw-semibold": "params.value < -0.05"}},
             {"field": "headcount_pct", "headerName": "Headcount", "format": "percent:1", "width": 112, "filter": False},
             {"field": "volume_pct", "headerName": "Volume", "format": "percent:1", "width": 100, "filter": False},
             {"field": "cpi_pct", "headerName": "CPI", "format": "percent:1", "width": 88, "filter": False},
             {"field": "energy_pct", "headerName": "Energy", "format": "percent:1", "width": 100, "filter": False}]}},
         "secondary", WITH_SCENARIO, artifact={"download": True}),
    {"id": "methods", "position": {"row": 4, "order": 0, "width": 12}, "card": {"show_header": False, "visible": False},
     "block": {"type": "markdown", "config": {"content": METHODS, "style": {"fontSize": "0.85rem", "opacity": 0.8}}}},
]


STAND_IN = {
    "id": "scenario_app", "title": "Scenario designer (an html_app: run_local.py --app shows it)",
    "position": {"row": 1, "order": 11, "width": 9, "stack": "main"}, "card": {"color": "info", "outline": True},
    "block": {"type": "markdown", "config": {"content": (
        "### Drag the drivers, watch the cost\n"
        "In the module's page this tile is the scenario designer, an embedded app. It draws four lanes: "
        "headcount, production volume, CPI and energy price, each with its last two years, its base path over the "
        "horizon (dashed) and a scenario path with four knots you drag up or down.\n\n"
        "- Presets: Base, Expansion, Recession, Energy shock, Hiring freeze.\n"
        "- Each lane shows the driver's elasticity for the selected ledger line and its effect on cost.\n"
        "- The effect is computed by the module's `drivers` Lambda (the app operation `scenario`), not in the browser.\n"
        "- Apply scenario sets the page input `scenario`: the forecast chart, the scenario card and the projection "
        "table re-run.\n\n"
        "Here (`run_local.py --check` or the plain serve) the tiles show the default inputs and no scenario. "
        "`python run_local.py --app` registers the module against the mock and serves the real page, app included.")}}}


def resolve(layout, make):
    out = copy.deepcopy(layout)
    for t in out:
        if isinstance(t.get("exec"), dict) and "__source__" in t["exec"]:
            t["exec"] = make(t["exec"]["__source__"])
    return out


def _nullable(schema):
    return {"anyOf": [schema, {"type": "null"}]}


def operation_schema():
    n = handler.KNOTS * len(ledger.DRIVERS)
    lim = handler.SCENARIO_LIMIT
    return {"type": "object", "additionalProperties": False, "properties": {
        "center": _nullable({"type": "string", "enum": ["ALL", *ledger.CENTERS]}),
        "category": _nullable({"type": "string", "enum": ["ALL", *ledger.CATEGORIES]}),
        "horizon": _nullable({"type": "string", "enum": [str(h) for h in handler.HORIZONS]}),
        "level": _nullable({"type": "string", "enum": [str(v) for v in handler.LEVELS]}),
        "path": _nullable({"type": "array", "minItems": n, "maxItems": n,
                           "items": {"type": "number", "minimum": -lim, "maximum": lim}}),
    }}


def build(version=VERSION):
    module = {
        "schema_version": "1.0",
        "module_id": MODULE_ID,
        "module_type": "html_app",
        "ui": {"card_style": "match"},
        "label": "Cost Forecast",
        "description": "A fictional manufacturer's monthly cost ledger with synthetic data: SARIMA forecasts with "
                       "prediction intervals, seasonal decomposition, a log-log regression of cost on headcount, "
                       "production volume, CPI and energy price, driver scenarios you draw in an embedded app, and "
                       "a holdout backtest. Every model runs in the module's Lambda functions.",
        "version": version,
        "service_dependencies": [
            {"service_type": "lambda", "name": "cost_forecast.forecast and .drivers", "required": True},
            {"service_type": "s3", "name": "stratabi system bucket (tile results)", "required": True},
        ],
        "lambdas": [{"function_id": n, "handler": h, "runtime": RUNTIME, "memory_mb": MEMORY_MB,
                     "timeout_seconds": TIMEOUT_S, "trigger": "dashboard_event", "description": d}
                    for n, h, d in FUNCTIONS],
        "app": {
            "entry": f"{APP_BLOCK}/index.html",
            "operations": [{"op": "scenario", "function_id": "drivers", "mode": "sync",
                            "input_schema": operation_schema()}],
            "layout": resolve(LAYOUT, lambda n: {"type": "lambda", "module_id": MODULE_ID, "lambda_index": IDX[n],
                                                 "sync": True, "timeout_seconds": 20, "result_kind": "dataframe",
                                                 "result_format": "parquet", "result_name": "result.parquet"}),
        },
        "metadata": {"author": "Shaleio", "tags": ["finance", "forecasting", "sarima", "regression", "scenario",
                                                   "demo", "synthetic"]},
    }
    (HERE / "module.json").write_text(json.dumps(module, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                                      newline="\n")

    # The same tiles over cache execs: what run_local.py --check renders without AWS. The app needs an
    # installed module and the host bridge (run_local.py --app), so a note of about its size stands in for it.
    local = [STAND_IN if t["id"] == "scenario_app" else t for t in LAYOUT]
    page = {"name": MODULE_ID, "description": module["description"],
            "layout": resolve(local, lambda n: {"type": "cache", "cache_s3_uri": f"s3://stratabi-mock/modules/{MODULE_ID}/@@.parquet"})}
    for t in page["layout"]:
        if "triggered_by" in t:
            t["triggered_by"] = [n for n in t["triggered_by"] if n != "scenario"]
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
