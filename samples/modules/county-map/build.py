"""Build the module's manifest from one page definition.

  module.json                      the module: html_app type, one Lambda, the app operation, the page
  local-pages/county_map.json      the same tiles over cache execs (what run_local.py checks without AWS)

Usage: python build.py [--version 1.9.0]
"""
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
MODULE_ID = "county_map"
VERSION = "1.9.0"
APP_BLOCK = "county_app"
RUNTIME, MEMORY_MB, TIMEOUT_S = "python3.13", 1024, 20
FUNCTIONS = [("data", "handler.data_handler",
              "The app operation county_map (what the map paints) and the tiles that follow the clicked county: "
              "card, trend, age bands and rank. Small-count suppression is applied here; counts never leave.")]
WATCH = ["county", "metric", "year"]
APP_PARAMS = ["county"]
METRIC_OPTIONS = [
    {"label": "Diabetes under control (%)", "value": "diabetes_control"},
    {"label": "Colorectal screening up to date (%)", "value": "screening"},
    {"label": "ED visits per 1,000 patients", "value": "ed_visits"},
]
YEAR_OPTIONS = [{"label": str(y), "value": str(y)} for y in range(2019, 2025)]


def src(name):
    return {"__source__": name}


def tile(tid, title, row, order, width, block, color="info", **extra):
    t = {"id": tid, "title": title, "position": {"row": row, "order": order, "width": width},
         "card": {"color": color, "outline": True}, "triggered_by": WATCH, "load": {"mode": "input", "keep_previous": True},
         "exec": src("data"), "block": block}
    t.update(extra)
    return t


def select(tid, title, order, width, input_id, label, options, value):
    return {"id": tid, "title": title, "position": {"row": 0, "order": order, "width": width, "stack": "controls"},
            "card": {"color": "secondary", "outline": True, "show_header": False},
            "block": {"type": "input_select", "config": {"input_id": input_id, "component": "dropdown",
                                                         "value": value, "clearable": False, "options": options}}}


STATUS_RULES = {"text-primary fw-semibold": "params.value == 'selected'"}

LAYOUT = [
    select("metric_input", "Metric", 0, 3, "metric", "Metric", METRIC_OPTIONS, "diabetes_control"),
    select("year_input", "Year", 1, 3, "year", "Year", YEAR_OPTIONS, "2024"),
    {"id": "synthetic_note", "title": "Synthetic data", "position": {"row": 0, "order": 2, "width": 3, "stack": "controls"},
     "card": {"color": "warning", "outline": True},
     "block": {"type": "markdown", "config": {"content": [
         "Every number here is synthetic. The shapes are real Census boundaries; the rates are generated.",
         "A hatched county has too few patients behind its number, so none is shown."]}}},
    {"id": "county_app", "position": {"row": 0, "order": 3, "width": 9},
     "block": {"type": "html_app", "config": {"params": APP_PARAMS, "height": "620px"}}, "card": {"show_header": False}},
    tile("county_card", "Selected county", 1, 0, 4,
         {"type": "markdown", "config": {"template": "### {title}\n## {value_text}\n{metric}, {year}. {vs_text}\n\n"
                                                     "State {state_text}. Nation {nation_text}.\n\n"
                                                     "{rank_text} {patients_text}",
                                         "content": "..."}}, "primary"),
    tile("county_trend", "County against its state and the nation", 1, 1, 8,
         {"type": "plotly", "config": {"theme_colors": True, "height": "300px", "figure": {
             "data": [
                 {"type": "scatter", "mode": "lines+markers", "name": "County", "x": "@year", "y": "@county",
                  "connectgaps": False, "line": {"width": 3},
                  "hovertemplate": "%{x}: %{y:.1f}<extra>County</extra>"},
                 {"type": "scatter", "mode": "lines", "name": "State", "x": "@year", "y": "@state",
                  "line": {"dash": "dash"}, "hovertemplate": "%{x}: %{y:.1f}<extra>State</extra>"},
                 {"type": "scatter", "mode": "lines", "name": "Nation", "x": "@year", "y": "@nation",
                  "line": {"dash": "dot"}, "hovertemplate": "%{x}: %{y:.1f}<extra>Nation</extra>"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 40, "l": 52},
                        "xaxis": {"title": "year", "dtick": 1, "tickformat": "d"},
                        "yaxis": {"title": "rate (% or per 1,000)"}, "legend": {"orientation": "h", "y": 1.15}}}}}),
    tile("county_bands", "By age band (a small band is suppressed)", 2, 0, 5,
         {"type": "plotly", "config": {"theme_colors": True, "height": "320px", "figure": {
             "data": [
                 {"type": "bar", "name": "County", "x": "@label", "y": "@county",
                  "hovertemplate": "%{x}: %{y:.1f}<extra>County</extra>"},
                 {"type": "bar", "name": "State", "x": "@label", "y": "@state",
                  "hovertemplate": "%{x}: %{y:.1f}<extra>State</extra>"}],
             "layout": {"barmode": "group", "margin": {"t": 10, "r": 14, "b": 60, "l": 52},
                        "xaxis": {"title": "age band"}, "yaxis": {"title": "rate (% or per 1,000)"},
                        "legend": {"orientation": "h", "y": 1.15}}}}}, "secondary"),
    tile("county_rank", "Rank within the state, around the selected county", 2, 1, 7,
         {"type": "table", "config": {"page_size": 11, "height": "500px", "column_defs": [
             {"field": "rank_text", "headerName": "Rank", "width": 90},
             {"field": "county", "headerName": "County", "pinned": "left", "width": 190},
             {"field": "value_text", "headerName": "Rate"},
             {"field": "vs_state", "headerName": "vs state", "format": "number:1"},
             {"field": "here", "headerName": "Selected", "cellClassRules": STATUS_RULES}]}}, "secondary"),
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
        "module_type": "html_app",
        "ui": {"card_style": "match"},
        "label": "County Map",
        "description": "A US county choropleth drawn with no basemap and no network, over synthetic public-health rates "
                       "(diabetes control, screening, ED visits). Click a county and the tiles follow: its trend against "
                       "state and nation, age bands, and its rank in the state. Small counts are suppressed in the Lambda.",
        "version": version,
        "service_dependencies": [
            {"service_type": "lambda", "name": "county_map.data", "required": True},
            {"service_type": "s3", "name": "stratabi system bucket (tile results)", "required": True},
        ],
        "lambdas": [{"function_id": n, "handler": h, "runtime": RUNTIME, "memory_mb": MEMORY_MB,
                     "timeout_seconds": TIMEOUT_S, "trigger": "dashboard_event", "description": d}
                    for n, h, d in FUNCTIONS],
        "app": {
            "entry": f"{APP_BLOCK}/index.html",
            "operations": [{"op": "county_map", "function_id": "data", "mode": "sync",
                            "input_schema": {"type": "object", "additionalProperties": False,
                                             "properties": {
                                                 "metric": {"type": "string", "enum": [o["value"] for o in METRIC_OPTIONS]},
                                                 "year": {"type": "integer", "minimum": 2019, "maximum": 2024}}}}],
        },
        "metadata": {"author": "Shaleio", "tags": ["gis", "map", "public-health", "demo", "synthetic"]},
    }
    make = lambda n: {"type": "lambda", "module_id": MODULE_ID, "lambda_index": 0, "sync": True,  # noqa: E731
                      "timeout_seconds": 20, "result_kind": "dataframe", "result_format": "parquet", "result_name": "result.parquet"}
    module["app"]["layout"] = resolve(LAYOUT, make)
    (HERE / "module.json").write_text(json.dumps(module, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    local = [t for t in LAYOUT if t["id"] not in ("county_app", "metric_input", "year_input", "synthetic_note")]
    local.insert(0, {"id": "intro", "position": {"row": 0, "order": 0, "width": 12}, "card": {"show_header": False},
                     "block": {"type": "markdown", "config": {"content": [
                         "## County Map (local check)",
                         "The map needs StrataBI's host bridge; this page shows the tiles over the default county, "
                         "metric and year. Synthetic data."]}}})
    page = {"name": "county_map", "description": module["description"],
            "layout": resolve(local, lambda n: {"type": "cache", "cache_s3_uri": f"s3://stratabi-mock/modules/{MODULE_ID}/@@.parquet"})}
    for t in page["layout"]:
        t.pop("triggered_by", None)
        t.pop("load", None)
        t["position"]["row"] = t["position"]["row"] if t["id"] != "intro" else 0
        if "exec" in t:
            t["exec"]["cache_s3_uri"] = t["exec"]["cache_s3_uri"].replace("@@", t["id"])
    (HERE / "local-pages").mkdir(exist_ok=True)
    (HERE / "local-pages" / "county_map.json").write_text(json.dumps(page, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return module


if __name__ == "__main__":
    v = sys.argv[sys.argv.index("--version") + 1] if "--version" in sys.argv else VERSION
    build(v)
    print("wrote module.json and local-pages/county_map.json", v)
