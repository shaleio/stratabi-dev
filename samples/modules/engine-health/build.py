"""Build the module's manifest from one page definition.

  module.json                      the module: html_app type, three Lambdas, the app operation, the page
  local-pages/engine_health.json   the same tiles over cache execs (what run_local.py serves without AWS)

Usage: python build.py [--version 1.9.0]
"""
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
MODULE_ID = "engine_health"
VERSION = "1.9.0"
APP_BLOCK = "engine_app"
FUNCTIONS = [  # lambda_index 0, 1, 2
    ("state", "handler.state_handler", "The app operation engine_state (per-component state for the 3D colours), the fleet comparison table and the sub-parts table."),
    ("analysis", "handler.analysis_handler", "The sensor trend tile: history, a fitted projection and its 95% band, flights to the threshold."),
    ("kpis", "handler.kpis_handler", "The three KPI cards: life used, remaining useful life with its range, sensor and metal temperature."),
]
IDX = {name: i for i, (name, _, _) in enumerate(FUNCTIONS)}
RUNTIME, MEMORY_MB, TIMEOUT_S = "python3.13", 1769, 20
WATCH = ["component", "engine"]


def src(name):
    return {"__source__": name}


def tile(tid, title, row, order, width, fn, block, color="info", **extra):
    t = {"id": tid, "title": title, "position": {"row": row, "order": order, "width": width},
         "card": {"color": color, "outline": True}, "triggered_by": WATCH, "load": {"mode": "input"},
         "exec": src(fn), "block": block}
    t.update(extra)
    return t


def kpi(tid, title, order, color, template):
    return tile(tid, title, 1, order, 4, "kpis", {"type": "markdown", "config": {"template": template, "content": "..."}}, color)


STATUS_RULES = {"text-danger fw-semibold": "params.value == 'Replace soon'",
                "text-warning fw-semibold": "params.value == 'Watch'",
                "text-success": "params.value == 'OK'"}

LAYOUT = [
    {"id": "engine_app", "position": {"row": 0, "order": 0, "width": 12},
     "block": {"type": "html_app", "config": {"params": WATCH, "height": "640px"}}, "card": {"show_header": False}},
    kpi("kpi_life", "Life used", 0, "warning",
        "### {life_used_pct:.0f}% used\n{name}, {status}. Creep {creep_pct:.0f}%, thermal fatigue {thermal_pct:.0f}%, "
        "LCF {lcf_pct:.0f}%."),
    kpi("kpi_rul", "Remaining useful life", 1, "primary",
        "### {rul_flights:,} flights\n{name}: 80% range {rul_p10:,} to {rul_p90:,}. Engine {engine} has flown {flights:,}."),
    kpi("kpi_sensor", "Sensor and metal temperature", 2, "info",
        "### {sensor_now:.1f} {sensor_unit}\n{sensor}: {sensor_to_threshold}. Metal {temp_c:.0f} °C, "
        "{temp_margin_c:.0f} °C under its limit."),
    tile("trend", "Sensor trend, fitted projection and 95% band", 2, 0, 6, "analysis",
         {"type": "plotly", "config": {"theme_colors": True, "height": "340px", "figure": {
             "data": [
                 {"type": "scatter", "mode": "lines", "x": "@flight", "y": "@hi", "line": {"width": 0},
                  "showlegend": False, "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "lines", "name": "95% band", "x": "@flight", "y": "@lo",
                  "line": {"width": 0}, "fill": "tonexty", "fillcolor": "rgba(74,163,255,0.20)", "hoverinfo": "skip"},
                 {"type": "scatter", "mode": "markers", "name": "Sensor", "x": "@flight", "y": "@value",
                  "marker": {"size": 3, "color": "#9fb3c8"}, "hovertemplate": "Flight %{x}: %{y:.1f}<extra></extra>"},
                 {"type": "scatter", "mode": "lines", "name": "Fit and projection", "x": "@flight", "y": "@fit",
                  "line": {"color": "#4aa3ff", "width": 2.5}, "hovertemplate": "Flight %{x}: %{y:.1f}<extra></extra>"},
                 {"type": "scatter", "mode": "lines", "name": "Threshold", "x": "@flight", "y": "@threshold",
                  "line": {"color": "#e5534b", "dash": "dash", "width": 1.5}, "hovertemplate": "Threshold %{y:.1f}<extra></extra>"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 44, "l": 52}, "xaxis": {"title": "flight number"},
                        "yaxis": {"title": "EGT margin (°C) or vibration (mm/s), by component"},
                        "legend": {"orientation": "h", "y": 1.14}}}}}),
    tile("fleet_table", "The same component across the fleet", 2, 1, 6, "state",
         {"type": "table", "config": {"page_size": 8, "height": "340px", "column_defs": [
             {"field": "engine", "headerName": "Engine", "pinned": "left", "width": 110},
             {"field": "life_used_pct", "headerName": "Life used", "format": "percent:0"},
             {"field": "rul_flights", "headerName": "Flights left", "format": "integer", "sort": "asc"},
             {"field": "temp_margin_c", "headerName": "Margin °C", "format": "integer"},
             {"field": "status", "headerName": "Status", "cellClassRules": STATUS_RULES},
             {"field": "selected", "headerName": ""}]}}, "secondary"),
    tile("parts_table", "Sub-parts of the selected component, or every component", 3, 0, 12, "state",
         {"type": "table", "config": {"page_size": 12, "height": "380px", "column_defs": [
             {"field": "part", "headerName": "Part", "pinned": "left", "width": 220},
             {"field": "temp_c", "headerName": "Metal °C", "format": "integer"},
             {"field": "temp_margin_c", "headerName": "Margin °C", "format": "integer"},
             {"field": "life_used_pct", "headerName": "Life used", "format": "percent:0", "sort": "desc"},
             {"field": "creep_pct", "headerName": "Creep", "format": "percent:0"},
             {"field": "thermal_pct", "headerName": "Thermal fatigue", "format": "percent:0"},
             {"field": "lcf_pct", "headerName": "LCF", "format": "percent:0"},
             {"field": "dominant", "headerName": "Dominant"},
             {"field": "rul_flights", "headerName": "Flights left", "format": "integer"},
             {"field": "status", "headerName": "Status", "cellClassRules": STATUS_RULES}]}},
         "secondary", artifact={"download": True}),
]


def resolve(layout, make):
    out = copy.deepcopy(layout)
    for t in out:
        if isinstance(t.get("exec"), dict) and "__source__" in t["exec"]:
            t["exec"] = make(t["exec"]["__source__"])
    return out


def engine_arg():
    return {"type": "string", "pattern": "^TF-[0-9]{6}$"}


def build(version=VERSION):
    module = {
        "schema_version": "1.0",
        "module_id": MODULE_ID,
        "module_type": "html_app",
        "ui": {"card_style": "match"},
        "label": "Engine Health",
        "description": "A fictional turbofan fleet with synthetic data: a WebGL 3D engine coloured by temperature, "
                       "life used or health, and tiles that follow the part you click. Creep, thermal fatigue and "
                       "LCF damage, EGT and vibration trends with fitted projections, remaining useful life with a range.",
        "version": version,
        "service_dependencies": [
            {"service_type": "lambda", "name": "engine_health.state, .analysis and .kpis", "required": True},
            {"service_type": "s3", "name": "stratabi system bucket (tile results)", "required": True},
        ],
        "lambdas": [{"function_id": n, "handler": h, "runtime": RUNTIME, "memory_mb": MEMORY_MB,
                     "timeout_seconds": TIMEOUT_S, "trigger": "dashboard_event", "description": d}
                    for n, h, d in FUNCTIONS],
        "app": {
            "entry": f"{APP_BLOCK}/index.html",
            "operations": [{"op": "engine_state", "function_id": "state", "mode": "sync",
                            "input_schema": {"type": "object", "additionalProperties": False,
                                             "properties": {"engine": {"anyOf": [engine_arg(), {"type": "null"}]}}}}],
            "layout": resolve(LAYOUT, lambda n: {"type": "lambda", "module_id": MODULE_ID, "lambda_index": IDX[n],
                                                 "sync": True, "timeout_seconds": 20, "result_kind": "dataframe",
                                                 "result_format": "parquet", "result_name": "result.parquet"}),
        },
        "metadata": {"author": "Shaleio", "tags": ["engineering", "3d", "reliability", "demo", "synthetic"]},
    }
    (HERE / "module.json").write_text(json.dumps(module, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    local = [t for t in LAYOUT if t["id"] != "engine_app"]
    local.insert(0, {"id": "intro", "position": {"row": 0, "order": 0, "width": 12}, "card": {"show_header": False},
                     "block": {"type": "markdown", "config": {"content": [
                         "## Engine Health (local check)",
                         "The 3D app needs StrataBI's host bridge; this page shows the tiles over the default selection."]}}})
    page = {"name": "engine_health", "description": module["description"],
            "layout": resolve(local, lambda n: {"type": "cache", "cache_s3_uri": f"s3://stratabi-mock/modules/{MODULE_ID}/@@.parquet"})}
    for t in page["layout"]:
        t.pop("triggered_by", None)
        t.pop("load", None)
        if "exec" in t:
            t["exec"]["cache_s3_uri"] = t["exec"]["cache_s3_uri"].replace("@@", t["id"])
    (HERE / "local-pages").mkdir(exist_ok=True)
    (HERE / "local-pages" / "engine_health.json").write_text(json.dumps(page, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return module


if __name__ == "__main__":
    v = sys.argv[sys.argv.index("--version") + 1] if "--version" in sys.argv else VERSION
    build(v)
    print("wrote module.json and local-pages/engine_health.json", v)
