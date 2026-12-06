"""Build the module's manifest and its local stand-in pages from one page definition.

  module.json                              multi_page_app: three Lambdas (one per page), three pages
  local-pages/clinical_labs_<page>.json    the same tiles over cache execs (what run_local.py --static serves)

Usage: python build.py [--version 1.9.8]
All data the module shows is synthetic.
"""
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE / "src" / "labs"))
import labdefs as L  # noqa: E402
import synth  # noqa: E402

MODULE_ID = "clinical_labs"
VERSION = "1.9.8"
FUNCTIONS = [  # lambda_index 0, 1, 2
    ("trend", "handler.trend_handler", "Page 1 tiles trend_kpi, trend_chart, trend_table: one patient, one test, harmonised, with the raw value next to the canonical one."),
    ("quality", "handler.quality_handler", "Page 2 tiles dq_kpi, dq_reasons, dq_time, dq_samples: what could not be read and why, across the whole feed."),
    ("cohort", "handler.cohort_handler", "Page 3 tiles coh_kpi, coh_heat, coh_table: share of patients out of range, with counts of 1 to 10 suppressed inside the function."),
]
IDX = {name: i for i, (name, _, _) in enumerate(FUNCTIONS)}
RUNTIME, MEMORY_MB, TIMEOUT_S = "python3.13", 1769, 20
DEFAULT_PATIENT = "P000306"
D_FROM, D_TO = synth.START.strftime("%Y-%m-%d"), synth.END.strftime("%Y-%m-%d")

SYNTHETIC = ("<span class=\"md-badge md-badge-warn\">Synthetic data</span> Every patient, result and site on this page "
             "is generated. There are no real people, names or addresses; patient ids such as P000306 are made up.")
FOOTER = ("**All data here is synthetic.** The generator injects known mess (censored values, text results, mixed "
          "units, decimal commas, corrections, duplicates, local codes, timestamps with no timezone) at known "
          "rates, and the harmoniser keeps every row: a value it cannot read safely becomes NULL with the reason on "
          "that row. Nothing on this page is medical advice.")


def src(name):
    return {"__source__": name}


def _tile(tid, title, row, order, width, fn, block, triggers, color="info", stack=None, **extra):
    pos = {"row": row, "order": order, "width": width}
    if stack:
        pos["stack"] = stack
    t = {"id": tid, "title": title, "position": pos, "card": {"color": color, "outline": True},
         "triggered_by": triggers, "load": {"mode": "input", "keep_previous": True}, "exec": src(fn), "block": block}
    t.update(extra)
    return t


def _intro(text):
    return {"id": "intro", "position": {"row": 0, "order": 0, "width": 12}, "card": {"show_header": False, "visible": False},
            "block": {"type": "markdown", "config": {"html": "basic", "content": text}}}


def _footer(row):
    return {"id": "footer", "position": {"row": row, "order": 0, "width": 12}, "card": {"show_header": False, "visible": False},
            "block": {"type": "markdown", "config": {"content": FOOTER, "style": {"fontSize": "0.85rem", "opacity": 0.8}}}}


def _select(tid, order, label, options, value, comp="dropdown", group=None, clearable=False, stack="rail", row=1):
    cfg = {"input_id": tid, "label": label, "component": comp, "label_position": "top", "options": options,
           "value": value, "clearable": clearable}
    t = {"id": tid, "position": {"row": row, "order": order, "width": 3, "stack": stack},
         "card": {"color": "secondary", "outline": True}, "block": {"type": "input_select", "config": cfg}}
    return _grouped(t, group) if group else t


def _date(tid, order, label, value, group=None, row=1):
    t = {"id": tid, "position": {"row": row, "order": order, "width": 3, "stack": "rail"},
         "card": {"color": "secondary", "outline": True},
         "block": {"type": "input_text", "config": {"input_id": tid, "label": label, "label_position": "left",
                                                    "label_width": "6rem", "multiline": False, "input_type": "date",
                                                    "value": value}}}
    return _grouped(t, group) if group else t


def _grouped(t, border):
    t["card"] = {"color": "secondary", "outline": True, "visible": False, "border": border}
    return t


TEST_OPTIONS = [{"label": f"{L.TESTS[k]['name']} (LOINC {L.TESTS[k]['loinc']})", "value": k} for k in L.ORDER]
UNIT_OPTIONS = [{"label": "US conventional", "value": "us"}, {"label": "SI", "value": "si"}]
FLAG_OPTIONS = [{"label": "Include flagged rows", "value": "include"}, {"label": "Hide flagged rows", "value": "hide"},
                {"label": "Only flagged rows", "value": "only"}]


FEATURED_PATIENTS = 40
CLICK_LIST = ("P000306", "P002421")   # the README's walkthrough opens these two


def patient_options():
    """The patient picker: the 40 patients whose records carry the most kinds of flag, plus the walkthrough's two.

    Not all 2,000: every option is two text values, and a deployment that screens page text through StrataIndex
    (RBAC on) screens at most 400 and withholds the rest, so a 2,000-option picker turned the page into
    "(withheld)". Any patient still opens with ?patient=<id>.
    """
    import harmonise
    scored = []
    for i, pid in enumerate(synth.PATIENT_IDS):
        rows, _ = synth.gen_patient(i)
        kinds = {f for r in harmonise.harmonise(rows) for f in r["flags"]} - set(L.HOUSEKEEPING)
        scored.append((len(kinds), pid, i))
    keep = {pid for _, pid, _ in sorted(scored, key=lambda s: (-s[0], s[1]))[:FEATURED_PATIENTS]} | set(CLICK_LIST)
    out = []
    for n, pid, i in sorted(scored, key=lambda s: s[1]):
        if pid in keep:
            p = synth.patient_profile(i)
            out.append({"label": f"{pid}  {p['age_band']} {p['sex']} · {n} kinds of flag", "value": pid})
    return out


def trend_layout():
    trig = ["patient", "test", "date_from", "date_to", "units", "flagged"]   # each tile is quick, so no Apply row
    return [
        _intro(SYNTHETIC + " Pick a patient and a test: the chart shows the harmonised result against its reference band, "
               "and the table keeps the raw value next to it. Flagged points are diamonds; censored results (a limit, "
               "not a measurement) are open triangles."),
        _select("patient", 0, "Patient", patient_options(), DEFAULT_PATIENT, group="top"),
        _select("test", 1, "Test", TEST_OPTIONS, "glucose", group="middle"),
        _date("date_from", 2, "From", D_FROM, group="middle"),
        _date("date_to", 3, "To", D_TO, group="middle"),
        _select("units", 4, "Units", UNIT_OPTIONS, "us", comp="radio", group="middle"),
        _select("flagged", 5, "Flagged rows", FLAG_OPTIONS, "include", comp="radio", group="bottom"),
        _tile("trend_kpi", "Latest result", 1, 6, 3, "trend",
              {"type": "markdown", "config": {"template": "### {latest} {unit}\n{test}, {latest_date}: {status}. Reference {ref}; "
                                                          "{trend}.\n\n{n_results} results in range: {n_flagged} flagged, {n_null} left "
                                                          "NULL, {n_hidden} superseded or duplicate, {n_nodate} without a date.\n\n"
                                                          "{patient}: {who}.", "content": "..."}},
              trig, "primary", stack="rail"),
        _tile("trend_chart", "Result against its reference band", 1, 7, 9, "trend",
              {"type": "plotly", "config": {"theme_colors": True, "height": "540px", "figure": {
                  "data": [
                      {"type": "scatter", "mode": "lines", "x": "@collected", "y": "@ref_hi", "line": {"width": 0},
                       "showlegend": False, "hoverinfo": "skip"},
                      {"type": "scatter", "mode": "lines", "name": "Reference range", "x": "@collected", "y": "@ref_lo",
                       "line": {"width": 0}, "fill": "tonexty", "fillcolor": "rgba(63,182,139,0.18)", "hoverinfo": "skip"},
                      {"type": "scatter", "mode": "lines", "x": "@collected", "y": "@measured", "connectgaps": True,
                       "showlegend": False, "line": {"color": "rgba(159,179,200,0.45)", "width": 1}, "hoverinfo": "skip"},
                      {"type": "scatter", "mode": "markers", "name": "Result", "x": "@collected", "y": "@value",
                       "text": "@what", "marker": {"size": 8, "color": "#4aa3ff"},
                       "hovertemplate": "%{x|%d %b %Y %H:%M}: %{y}<br>%{text}<extra></extra>",
                       "transforms": [{"type": "filter", "target": "@kind", "operation": "=", "value": "clean"}]},
                      {"type": "scatter", "mode": "markers", "name": "Flagged", "x": "@collected", "y": "@value",
                       "text": "@what", "marker": {"size": 11, "symbol": "diamond", "color": "#f2b84b"},
                       "hovertemplate": "%{x|%d %b %Y %H:%M}: %{y}<br>%{text}<extra></extra>",
                       "transforms": [{"type": "filter", "target": "@kind", "operation": "=", "value": "flagged"}]},
                      {"type": "scatter", "mode": "markers", "name": "Censored (limit)", "x": "@collected", "y": "@value",
                       "text": "@what", "marker": {"size": 12, "symbol": "triangle-up-open", "color": "#b48ef0",
                                                    "line": {"width": 2}},
                       "hovertemplate": "%{x|%d %b %Y %H:%M}: %{y}<br>%{text}<extra></extra>",
                       "transforms": [{"type": "filter", "target": "@kind", "operation": "=", "value": "censored"}]}],
                  "layout": {"margin": {"t": 10, "r": 14, "b": 44, "l": 62}, "xaxis": {"title": "collected (UTC)"},
                             "yaxis": {"title": "@axis[0]"}, "legend": {"orientation": "h", "y": 1.1}}}}},
              trig, "info", stack="main"),
        _tile("trend_table", "Results: raw next to canonical", 2, 0, 12, "trend",
              {"type": "table", "config": {"page_size": 10, "height": "420px", "column_defs": [
                  {"field": "collected_utc", "headerName": "Collected (UTC)", "pinned": "left", "width": 160},
                  {"field": "collected_raw", "headerName": "Collected (as sent)", "width": 170},
                  {"field": "value_raw", "headerName": "Raw value", "width": 130},
                  {"field": "unit_raw", "headerName": "Raw unit", "width": 110},
                  {"field": "canonical", "headerName": "Canonical", "width": 150,
                   "cellClassRules": {"text-danger fw-semibold": "params.value == 'NULL'"}},
                  {"field": "status", "headerName": "Status", "width": 90},
                  {"field": "current", "headerName": "Current", "width": 100,
                   "cellClassRules": {"text-warning": "params.value == 'no'"}},
                  {"field": "flags", "headerName": "What was done", "flex": 2, "minWidth": 320}]}},
              trig, "secondary", artifact={"download": True}),
        _footer(3),
    ]


def quality_layout():
    t = ["q_test", "q_reason"]
    reasons = [{"label": "All reasons", "value": "ALL"}] + [
        {"label": f"{k.replace('_', ' ')}: {v[1]}", "value": k} for k, v in L.FLAGS.items()]
    tests = [{"label": "All tests", "value": "ALL"}] + TEST_OPTIONS
    return [
        _intro(SYNTHETIC + " What we couldn't read, and why. Every row the feed delivered is kept; the ones the harmoniser "
               "could not read safely have a NULL value and the reason on the row. Counts of 1 to 10 show as <11."),
        _select("q_test", 0, "Test", tests, "ALL"),
        _select("q_reason", 1, "Sample rows with this reason", reasons, "ALL"),
        _tile("dq_kpi", "Nothing dropped", 1, 2, 3, "quality",
              {"type": "markdown", "config": {"template": "### {dropped:,} rows dropped\n{rows_in_label} rows in, {rows_out_label} out.\n\n"
                                                          "In this selection ({selected} rows): {unreadable} values left NULL with a reason, "
                                                          "{converted} unit conversions, {censored} censored, {superseded} superseded, "
                                                          "{duplicates} duplicates, {clean} with no flag.", "content": "..."}},
              t, "primary", stack="rail"),
        _tile("dq_reasons", "Rows by reason and site", 1, 3, 9, "quality",
              {"type": "plotly", "config": {"theme_colors": True, "height": "520px", "figure": {
                  "data": [{"type": "bar", "orientation": "h", "x": "@count", "y": "@reason_label", "split_by": "site",
                            "text": "@count_label", "textposition": "outside",
                            "hovertemplate": "%{y} at %{fullData.name}: %{x:,}<extra></extra>"}],
                  "layout": {"colorway": ["#4aa3ff", "#f2b84b"], "barmode": "group", "margin": {"t": 10, "r": 30, "b": 44, "l": 150},
                             "xaxis": {"title": "rows (log scale; reasons with 1 to 10 rows are not drawn)", "type": "log"},
                             "yaxis": {"categoryorder": "total ascending"}, "legend": {"orientation": "h", "y": 1.06}}}}},
              t, "info", stack="main"),
        _tile("dq_time", "Share of each month's rows by reason group", 2, 0, 12, "quality",
              {"type": "plotly", "config": {"theme_colors": True, "height": "340px", "figure": {
                  "data": [{"type": "scatter", "mode": "lines+markers", "x": "@month", "y": "@share_pct", "split_by": "group",
                            "marker": {"size": 4}, "hovertemplate": "%{fullData.name}, %{x|%b %Y}: %{y:.1f}%<extra></extra>"}],
                  "layout": {"colorway": ["#4aa3ff", "#3fb68b", "#b48ef0", "#e5534b", "#f2b84b", "#9fb3c8"],
                             "margin": {"t": 10, "r": 14, "b": 44, "l": 56}, "xaxis": {"title": "month collected"},
                             "yaxis": {"title": "% of the month's rows", "rangemode": "tozero"},
                             "legend": {"orientation": "h", "y": 1.14}}}}},
              t, "success"),
        _tile("dq_samples", "Sample rows: raw to canonical", 3, 0, 12, "quality",
              {"type": "table", "config": {"page_size": 10, "height": "420px", "column_defs": [
                  {"field": "row_id", "headerName": "Row", "pinned": "left", "width": 120},
                  {"field": "patient_id", "headerName": "Patient", "width": 110},
                  {"field": "site", "headerName": "Site", "width": 90},
                  {"field": "test", "headerName": "Test", "width": 130},
                  {"field": "value_raw", "headerName": "Raw value", "width": 130},
                  {"field": "unit_raw", "headerName": "Raw unit", "width": 100},
                  {"field": "canonical", "headerName": "Canonical", "width": 110,
                   "cellClassRules": {"text-danger fw-semibold": "params.value == 'NULL'"}},
                  {"field": "unit", "headerName": "Unit", "width": 110},
                  {"field": "collected_raw", "headerName": "Collected (as sent)", "width": 160},
                  {"field": "collected_utc", "headerName": "Collected (UTC)", "width": 150},
                  {"field": "flags", "headerName": "What was done", "flex": 2, "minWidth": 320}]}},
              t, "secondary", artifact={"download": True}),
        _footer(4),
    ]


def cohort_layout():
    t = ["c_test", "date_from", "date_to"]
    return [
        _intro(SYNTHETIC + " Share of patients whose latest result in the window is outside its reference range, by "
               "department and age band. Following the CMS cell-size rule, any count from 1 to 10 shows as <11 and "
               "the share is withheld; suppression happens inside the function, so a small count never reaches the page."),
        _select("c_test", 0, "Test", TEST_OPTIONS, "glucose"),
        _date("date_from", 1, "From", D_FROM),
        _date("date_to", 2, "To", D_TO),
        _tile("coh_kpi", "Out of range", 1, 3, 3, "cohort",
              {"type": "markdown", "config": {"template": "### {share} out of range\n{test} ({unit}, reference {ref}): {out_of_range} of "
                                                          "{patients} patients, latest result {date_from} to {date_to}.\n\n"
                                                          "Highest department: {top_dept} ({top_share}).", "content": "..."}},
              t, "primary", stack="rail"),
        _tile("coh_heat", "Share out of range by department and age band", 1, 4, 9, "cohort",
              {"type": "plotly", "config": {"theme_colors": True, "height": "430px", "figure": {
                  "data": [
                      {"type": "scatter", "mode": "markers+text", "name": "Share out of range", "x": "@age_band", "y": "@department",
                       "text": "@share_text", "textfont": {"size": 12},
                       "marker": {"symbol": "square", "size": 48, "color": "@share_pct", "colorscale": [[0, "#2c5f8a"], [0.5, "#b9770e"], [1, "#c0392b"]], "cmin": 0,
                                  "colorbar": {"title": {"text": "% out of range"}, "thickness": 12}},
                       "customdata": "@patients",
                       "hovertemplate": "%{y}, %{x}: %{text} out of range<extra></extra>",
                       "transforms": [{"type": "filter", "target": "@suppressed", "operation": "=", "value": 0}]},
                      {"type": "scatter", "mode": "markers+text", "name": "Suppressed (<11)", "x": "@age_band", "y": "@department",
                       "text": "@share_text", "textfont": {"size": 12},
                       "marker": {"symbol": "square", "size": 48, "color": "rgba(159,179,200,0.25)"},
                       "hovertemplate": "%{y}, %{x}: count suppressed<extra></extra>",
                       "transforms": [{"type": "filter", "target": "@suppressed", "operation": "=", "value": 1}]}],
                  "layout": {"margin": {"t": 10, "r": 14, "b": 44, "l": 110}, "xaxis": {"title": "age band", "categoryorder": "array", "categoryarray": synth.AGE_BANDS},
                             "yaxis": {"autorange": "reversed", "categoryorder": "array", "categoryarray": synth.DEPARTMENTS}, "legend": {"orientation": "h", "y": 1.1}}}}},
              t, "info", stack="main"),
        _tile("coh_table", "Counts and shares, with the cell-size rule applied", 2, 0, 12, "cohort",
              {"type": "table", "config": {"page_size": 15, "height": "480px", "column_defs": [
                  {"field": "dimension", "headerName": "Group by", "pinned": "left", "width": 140},
                  {"field": "name", "headerName": "Group", "width": 160},
                  {"field": "patients", "headerName": "Patients", "width": 120, "type": "rightAligned"},
                  {"field": "out_of_range", "headerName": "Out of range", "width": 140, "type": "rightAligned"},
                  {"field": "share_text", "headerName": "Share", "width": 110, "type": "rightAligned",
                   "cellClassRules": {"text-warning": "params.value == '<11'"}}]}},
              t, "secondary", artifact={"download": True}),
        _footer(3),
    ]


PAGES = [("trend", "Patient lab trend", trend_layout), ("quality", "Data quality", quality_layout),
         ("cohort", "Cohort summary", cohort_layout)]


def resolve(layout, make):
    out = copy.deepcopy(layout)
    for t in out:
        if isinstance(t.get("exec"), dict) and "__source__" in t["exec"]:
            t["exec"] = make(t["exec"]["__source__"])
    return out


def lambda_exec(name):
    return {"type": "lambda", "module_id": MODULE_ID, "lambda_index": IDX[name], "sync": True, "timeout_seconds": 20,
            "result_kind": "dataframe", "result_format": "parquet", "result_name": "result.parquet"}


def build(version=VERSION):
    module = {
        "schema_version": "1.0",
        "module_id": MODULE_ID,
        "module_type": "multi_page_app",
        "navigation_type": "tabs",
        "ui": {"card_style": "match"},
        "label": "Clinical Labs",
        "description": "Messy healthcare lab results, all synthetic: about 2,000 generated patients and ten tests over five years, "
                       "with censored values, text results, mixed units, decimal commas, corrections, duplicates, local codes and "
                       "timestamps with no timezone. Three pages: a patient lab trend, what could not be read and why, and a "
                       "cohort summary with small-cell suppression.",
        "version": version,
        "service_dependencies": [
            {"service_type": "lambda", "name": "clinical_labs.trend, .quality and .cohort", "required": True},
            {"service_type": "s3", "name": "stratabi system bucket (tile results)", "required": True},
        ],
        "lambdas": [{"function_id": n, "handler": h, "runtime": RUNTIME, "memory_mb": MEMORY_MB,
                     "timeout_seconds": TIMEOUT_S, "trigger": "dashboard_event", "description": d}
                    for n, h, d in FUNCTIONS],
        "pages": [{"page_id": pid, "label": label, "layout": resolve(fn(), lambda n: lambda_exec(n))} for pid, label, fn in PAGES],
        "metadata": {"author": "Shaleio", "tags": ["healthcare", "laboratory", "data-quality", "demo", "synthetic"]},
    }
    (HERE / "module.json").write_text(json.dumps(module, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (HERE / "local-pages").mkdir(exist_ok=True)
    for pid, label, fn in PAGES:
        page = {"name": f"{MODULE_ID}_{pid}", "description": f"{label}. Synthetic data.",
                "layout": resolve(fn(), lambda n: {"type": "cache", "cache_s3_uri": f"s3://stratabi-mock/modules/{MODULE_ID}/@@.parquet"})}
        for t in page["layout"]:
            if "exec" in t:
                t["exec"]["cache_s3_uri"] = t["exec"]["cache_s3_uri"].replace("@@", f"{pid}_{t['id']}")
        (HERE / "local-pages" / f"{MODULE_ID}_{pid}.json").write_text(
            json.dumps(page, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return module


if __name__ == "__main__":
    v = sys.argv[sys.argv.index("--version") + 1] if "--version" in sys.argv else VERSION
    build(v)
    print("wrote module.json and local-pages/clinical_labs_{trend,quality,cohort}.json", v)
