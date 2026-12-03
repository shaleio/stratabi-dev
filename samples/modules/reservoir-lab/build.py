"""Build the module's manifest from one page definition.

  module.json   the module: type app, three Lambdas, the page (native inputs, KPI cards, charts, table)

Usage: python build.py [--version 1.9.0]
"""
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE / "src" / "reservoir"))
import model  # noqa: E402

MODULE_ID = "reservoir_lab"
VERSION = "1.9.0"
FUNCTIONS = [  # lambda_index 0, 1, 2
    ("scenarios", "handler.scenarios_handler", "Tiles rate_profiles, npv_curve and scenario_table: six extraction-rate scenarios and the NPV-versus-rate curve."),
    ("selected", "handler.selected_handler", "Tiles dca_fit and cashflow: decline curve analysis and cash flow at the selected rate."),
    ("kpis", "handler.kpis_handler", "The four KPI cards: best rate, NPV, EUR and recovery factor."),
]
IDX = {name: i for i, (name, _, _) in enumerate(FUNCTIONS)}
RUNTIME, MEMORY_MB, TIMEOUT_S = "python3.13", 1769, 20
WATCH = ["price", "discount", "opex_var", "opex_fixed", "rate"]
F = model.FIELD
D = model.DEFAULT


def tile(tid, title, row, order, width, fn, block, color="info", **extra):
    t = {"id": tid, "title": title, "position": {"row": row, "order": order, "width": width},
         "card": {"color": color, "outline": True}, "triggered_by": WATCH,
         "load": {"mode": "input", "keep_previous": True}, "exec": {"__source__": fn}, "block": block}
    t.update(extra)
    return t


def kpi(tid, title, order, template):
    return tile(tid, title, 1, order, 3, "kpis", {"type": "markdown", "config": {"template": template, "content": "..."}}, "primary")


def control(tid, order, block):
    return {"id": tid, "position": {"row": 2, "order": order, "width": 3, "stack": "rail"},
            "card": {"color": "secondary", "outline": True}, "block": block}


def slider(iid, label, lo, hi, step, value):
    return {"type": "input_range", "config": {"input_id": iid, "label": label, "min": lo, "max": hi,
                                              "step": step, "value": value, "label_position": "top"}}


ASSUMPTIONS = (
    "**Model.** One undersaturated oil reservoir as a tank (material balance), {ooip:.0f} MMSTB OOIP, "
    "{pi:,.0f} psi initial pressure, {pb:,.0f} psi bubble point, field units, Bo = 1, no water. Deliverability "
    "q = J (p - p_wf) with J = {j} STB/d/psi; the well holds the target rate while it can (plateau), then declines "
    "at {pwf:.0f} psi flowing pressure. Below the bubble point gas drive adds compressibility and J falls with "
    "pressure. Monthly steps, {yrs} years, production stops at the economic limit. **Economics.** {roy:.0f}% "
    "royalty and taxes on revenue; capex = ${well:.0f} M well + ${base:.0f} M facility + a facility part that grows "
    "faster than the rate; monthly discounting. **Decline curves** are fitted to 5 years of the decline segment with "
    "4% noise on the model rate, so the fit is judged against the model beyond it."
).format(ooip=F["ooip"] / 1e6, pi=F["p_init"], pb=F["p_bubble"], j=F["j"], pwf=F["pwf_min"],
         yrs=model.HORIZON // 12, roy=100 * model.ROYALTY, well=model.CAPEX_WELL / 1e6,
         base=model.CAPEX_FAC_BASE / 1e6)

STATUS_NOTE = {"text-success fw-semibold": "params.value == 'selected'",
               "text-warning fw-semibold": "params.value == 'best rate' || params.value == 'selected, best rate'"}

LAYOUT = [
    {"id": "intro", "position": {"row": 0, "order": 0, "width": 12}, "card": {"show_header": False, "visible": False},
     "block": {"type": "markdown", "config": {"html": "basic", "content": [
         "<span class=\"md-badge md-badge-warn\">Synthetic field</span> How fast should one well produce? Set the price and costs, pick an extraction rate, and the page runs a "
         "reservoir model at six target rates, fits Arps decline curves to its noisy history and finds the rate "
         "that maximises NPV. The fastest rate is not the best one."]}}},
    kpi("kpi_best", "Best extraction rate", 0,
        "### {best_rate:,.0f} STB/d\nNPV peaks here at {discount:.1f}%. {max_rate:,.0f} STB/d earns "
        "${npv_at_max:,.0f} M, ${gap_to_max:,.0f} M less."),
    kpi("kpi_npv", "NPV at the best rate", 1,
        "### ${best_npv:,.0f} M\nIRR {best_irr:,.0f}%, payback {best_payback:.1f} yr, capex ${best_capex:,.0f} M."),
    kpi("kpi_eur", "EUR at the selected rate", 2,
        "### {eur_mmstb:.2f} MMSTB\n{rate:,.0f} STB/d: plateau {plateau_years:.1f} yr, economic limit at year "
        "{life_years:.1f}. Decline-curve EUR {eur_dca:.2f} MMSTB."),
    kpi("kpi_rf", "Recovery factor at the selected rate", 3,
        "### {rf_pct:.1f}%\nOf {ooip_mmstb:.0f} MMSTB OOIP. NPV at this rate ${npv_sel:,.0f} M, "
        "IRR {irr_sel:,.0f}%."),
    control("rate", 0, {"type": "input_select", "config": {
        "input_id": "rate", "label": "Target extraction rate (STB/d)", "component": "dropdown", "label_position": "top",
        "value": str(D["rate"]), "options": [{"label": f"{r:,} STB/d", "value": str(r)} for r in model.RATES]}}),
    control("price", 1, slider("price", "Oil price ($/bbl)", 20, 150, 1, D["price"])),
    control("discount", 2, slider("discount", "Discount rate (% per year)", 0, 25, 0.5, D["discount"])),
    control("opex_var", 3, slider("opex_var", "Variable opex ($/bbl)", 0, 40, 1, D["opex_var"])),
    control("opex_fixed", 4, slider("opex_fixed", "Fixed opex ($k per month)", 20, 300, 10, D["opex_fixed"])),
    tile("rate_profiles", "Production rate by extraction rate", 2, 1, 9, "scenarios",
         {"type": "plotly", "config": {"theme_colors": True, "height": "500px", "figure": {
             "data": [
                 {"type": "scatter", "mode": "lines", "name": "Selected rate", "x": "@year", "y": "@q",
                  "line": {"color": "rgba(255,255,255,0.30)", "width": 9}, "hoverinfo": "skip",
                  "transforms": [{"type": "filter", "target": "@selected", "operation": "=", "value": 1}]},
                 {"type": "scatter", "mode": "lines", "x": "@year", "y": "@q", "split_by": "scenario",
                  "line": {"width": 2.5},
                  "hovertemplate": "%{fullData.name}, year %{x:.1f}: %{y:,.0f} STB/d<extra></extra>"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 46, "l": 64}, "xaxis": {"title": "years from first oil", "range": [0, 30]},
                        "yaxis": {"title": "oil rate (STB/d)", "tickformat": ",.0f", "rangemode": "tozero"},
                        "legend": {"orientation": "h", "y": 1.08}}}}}),
    tile("npv_curve", "NPV against extraction rate", 3, 0, 6, "scenarios",
         {"type": "plotly", "config": {"theme_colors": True, "height": "400px", "figure": {
             "data": [
                 {"type": "scatter", "mode": "lines", "name": "NPV", "x": "@rate", "y": "@npv_musd",
                  "line": {"color": "#4aa3ff", "width": 2.5}, "hovertemplate": "%{x:,.0f} STB/d: $%{y:,.1f} M<extra></extra>"},
                 {"type": "scatter", "mode": "markers", "name": "Scenarios", "x": "@rate", "y": "@npv_scn",
                  "marker": {"size": 8, "color": "#9fb3c8"}, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "markers", "name": "Selected", "x": "@rate", "y": "@npv_sel",
                  "marker": {"size": 17, "color": "rgba(0,0,0,0)", "line": {"color": "#ffffff", "width": 2}}, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "markers", "name": "Best rate", "x": "@rate", "y": "@npv_best",
                  "marker": {"size": 16, "symbol": "star", "color": "#f2b84b"},
                  "hovertemplate": "Best: %{x:,.0f} STB/d, $%{y:,.1f} M<extra></extra>"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 46, "l": 64}, "xaxis": {"title": "target extraction rate (STB/d)", "tickformat": ",.0f"},
                        "yaxis": {"title": "NPV ($M)", "tickformat": ",.0f"}, "legend": {"orientation": "h", "y": 1.12}}}}}),
    tile("dca_fit", "Decline curve fit and forecast, selected rate", 3, 1, 6, "selected",
         {"type": "plotly", "config": {"theme_colors": True, "height": "400px", "figure": {
             "data": [
                 {"type": "scatter", "mode": "markers", "name": "Observed (noisy)", "x": "@year", "y": "@observed",
                  "marker": {"size": 4, "color": "#9fb3c8"}, "hovertemplate": "Year %{x:.1f}: %{y:,.0f} STB/d<extra></extra>"},
                 {"type": "scatter", "mode": "lines", "name": "Model", "x": "@year", "y": "@model",
                  "line": {"color": "rgba(159,179,200,0.55)", "width": 1.5, "dash": "dot"}, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "lines", "name": "@lab_exp[0]", "x": "@year", "y": "@fit_exp",
                  "line": {"color": "#e5534b", "width": 1.5, "dash": "dash"}, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "lines", "name": "@lab_har[0]", "x": "@year", "y": "@fit_har",
                  "line": {"color": "#b48ef0", "width": 1.5, "dash": "dash"}, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "lines", "name": "@lab_hyp[0]", "x": "@year", "y": "@fit_hyp",
                  "line": {"color": "#3fb68b", "width": 2.8}, "hovertemplate": "Year %{x:.1f}: %{y:,.0f} STB/d<extra></extra>"},
                 {"type": "scatter", "mode": "lines", "name": "Economic limit", "x": "@year", "y": "@limit_stbd",
                  "line": {"color": "#f2b84b", "width": 1.2, "dash": "longdash"}, "hoverinfo": "skip"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 46, "l": 64}, "xaxis": {"title": "years from first oil", "range": [0, 30]},
                        "yaxis": {"title": "oil rate (STB/d), log scale", "type": "log", "tickformat": ",.0f", "tickvals": [50, 100, 200, 500, 1000, 2000, 3000]},
                        "legend": {"x": 0.99, "y": 0.99, "xanchor": "right", "yanchor": "top", "bgcolor": "rgba(0,0,0,0)",
                                   "font": {"size": 11}}}}}}),
    tile("cashflow", "Cash flow at the selected rate", 4, 0, 4, "selected",
         {"type": "plotly", "config": {"theme_colors": True, "height": "380px", "figure": {
             "data": [
                 {"type": "bar", "name": "Net cash flow", "x": "@year", "y": "@net_musd", "marker": {"color": "#4aa3ff"},
                  "hovertemplate": "Year %{x:.1f}: $%{y:,.2f} M per month<extra></extra>"},
                 {"type": "scatter", "mode": "lines", "name": "Cumulative", "x": "@year", "y": "@cum_musd", "yaxis": "y2",
                  "line": {"color": "#9fb3c8", "width": 2}, "hovertemplate": "Cumulative $%{y:,.0f} M<extra></extra>"},
                 {"type": "scatter", "mode": "lines", "name": "Cumulative, discounted", "x": "@year", "y": "@cum_disc_musd",
                  "yaxis": "y2", "line": {"color": "#3fb68b", "width": 2.5},
                  "hovertemplate": "NPV to date $%{y:,.0f} M<extra></extra>"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 44, "l": 64}, "xaxis": {"title": "years from first oil", "range": [0, 30], "anchor": "y2"},
                        "yaxis": {"title": "$M per month", "domain": [0.60, 1.0], "tickformat": ",.1f"},
                        "yaxis2": {"title": "cumulative $M", "domain": [0.0, 0.50], "anchor": "x", "tickformat": ",.0f"},
                        "legend": {"orientation": "h", "y": 1.14}}}}}),
    tile("scenario_table", "Scenarios", 4, 1, 8, "scenarios",
         {"type": "table", "config": {"page_size": 6, "height": "360px", "column_defs": [
             {"field": "rate", "headerName": "Rate STB/d", "format": "integer", "pinned": "left", "width": 124},
             {"field": "plateau_years", "headerName": "Plateau yr", "format": "number:1", "width": 124},
             {"field": "eur_mmstb", "headerName": "EUR MMSTB", "format": "number:2", "width": 124},
             {"field": "rf_pct", "headerName": "Recov.", "format": "percent:1", "width": 124},
             {"field": "life_years", "headerName": "Limit yr", "format": "number:1", "width": 124},
             {"field": "capex_musd", "headerName": "Capex $M", "format": "number:1", "width": 124},
             {"field": "npv_musd", "headerName": "NPV $M", "format": "number:1", "width": 124},
             {"field": "irr_pct", "headerName": "IRR", "format": "percent:0", "width": 124},
             {"field": "payback_years", "headerName": "Payback yr", "format": "number:1", "width": 124}]}},
         "secondary", artifact={"download": True}),
    {"id": "assumptions", "position": {"row": 5, "order": 0, "width": 12}, "card": {"show_header": False, "visible": False},
     "block": {"type": "markdown", "config": {"content": ASSUMPTIONS, "style": {"fontSize": "0.85rem", "opacity": 0.8}}}},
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
        "label": "Reservoir Lab",
        "description": "A synthetic oil reservoir (tank model) produced at six target rates: production profiles, "
                       "Arps decline curve fits and EUR, and economics (NPV, IRR, payback). The rate that maximises "
                       "NPV is not the highest rate.",
        "version": version,
        "service_dependencies": [
            {"service_type": "lambda", "name": "reservoir_lab.scenarios, .selected and .kpis", "required": True},
            {"service_type": "s3", "name": "stratabi system bucket (tile results)", "required": True},
        ],
        "lambdas": [{"function_id": n, "handler": h, "runtime": RUNTIME, "memory_mb": MEMORY_MB,
                     "timeout_seconds": TIMEOUT_S, "trigger": "dashboard_event", "description": d}
                    for n, h, d in FUNCTIONS],
        "layout": resolve(LAYOUT, lambda n: {"type": "lambda", "module_id": MODULE_ID, "lambda_index": IDX[n],
                                             "sync": True, "timeout_seconds": 20, "result_kind": "dataframe",
                                             "result_format": "parquet", "result_name": "result.parquet"}),
        "metadata": {"author": "Shaleio", "tags": ["petroleum", "reservoir", "decline-curve", "economics", "demo", "synthetic"]},
    }
    (HERE / "module.json").write_text(json.dumps(module, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    # the same page over cache execs: what run_local.py renders and serves without AWS
    page = {"name": MODULE_ID, "description": module["description"],
            "layout": resolve(LAYOUT, lambda n: {"type": "cache", "cache_s3_uri": f"s3://stratabi-mock/modules/{MODULE_ID}/@@.parquet"})}
    for t in page["layout"]:
        t.pop("triggered_by", None)
        t.pop("load", None)
        if "exec" in t:
            t["exec"]["cache_s3_uri"] = t["exec"]["cache_s3_uri"].replace("@@", t["id"])
    (HERE / "local-pages").mkdir(exist_ok=True)
    (HERE / "local-pages" / f"{MODULE_ID}.json").write_text(json.dumps(page, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return module


if __name__ == "__main__":
    v = sys.argv[sys.argv.index("--version") + 1] if "--version" in sys.argv else VERSION
    build(v)
    print("wrote module.json and local-pages/reservoir_lab.json", v)
