"""Build the module's manifest from one page definition.

  module.json                         the module: an app (one page), one Lambda function, the page
  local-pages/vibration_lab.json      the same tiles over cache execs (what run_local.py renders without AWS)

Usage: python build.py [--version 1.9.0]
"""
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
MODULE_ID = "vibration_lab"
VERSION = "1.9.0"
UPLOT = {"module_id": "uplot_blocks", "block": "timeseries", "version": "1.0.0"}
RUNTIME, MEMORY_MB, TIMEOUT_S = "python3.13", 3008, 900
WATCH = ["condition", "speed"]
LAMBDA_EXEC = {"type": "lambda", "module_id": MODULE_ID, "lambda_index": 0,
               "result_kind": "dataframe", "result_format": "parquet", "result_name": "result.parquet"}

CONDITIONS = [("Healthy", "healthy"), ("Outer-race bearing fault", "outer"), ("Inner-race bearing fault", "inner"),
              ("Imbalance", "imbalance"), ("Misalignment", "misalignment")]
SPEEDS = [("1,200 rpm", "1200"), ("1,800 rpm", "1800"), ("2,400 rpm", "2400"), ("3,000 rpm", "3000")]


def tile(tid, title, row, order, width, block, color="info", exec_extra=None, **extra):
    t = {"id": tid, "title": title, "position": {"row": row, "order": order, "width": width},
         "card": {"color": color, "outline": True}, "triggered_by": WATCH, "load": {"mode": "input"},
         "exec": {**LAMBDA_EXEC, **(exec_extra or {})}, "block": block}
    t.update(extra)
    return t


def md(tid, title, row, order, width, template, color):
    return tile(tid, title, row, order, width, {"type": "markdown", "config": {"template": template, "content": "..."}}, color)


def select(tid, label, row, order, width, input_id, options, value):
    return {"id": tid, "title": label, "position": {"row": row, "order": order, "width": width},
            "card": {"color": "secondary", "outline": True},
            "block": {"type": "input_select", "config": {
                "input_id": input_id, "label": label, "label_position": "top", "component": "dropdown",
                "clearable": False, "value": value, "options": [{"label": a, "value": b} for a, b in options]}}}


MARK = {"type": "scatter", "mode": "markers+text", "name": "Defect and mesh frequencies", "x": "@mk_f", "y": "@mk_y",
        "text": "@mk_text", "textposition": "top center", "cliponaxis": False,
        "marker": {"symbol": "triangle-down", "size": 9, "color": "@mk_color"},
        "textfont": {"size": 11}, "hovertemplate": "%{text}: %{x:.1f} Hz<extra></extra>"}

LAYOUT = [
    {"id": "intro", "position": {"row": 0, "order": 0, "width": 12}, "card": {"show_header": False},
     "block": {"type": "markdown", "config": {"content": [
         "## Vibration Lab",
         "An accelerometer on a gearbox shaft records 1,000 s at 51.2 kHz through a run-up, a steady run and a coast-down. "
         "Pick a machine condition and a shaft speed: the spectrum, the envelope spectrum and the KPIs are computed from every "
         "one of the 51.2 million samples, and the bearing faults show in the envelope while the overall level barely moves. "
         "**Synthetic data**, generated for this demo."]}}},
    select("condition", "Machine condition", 1, 0, 3, "condition", CONDITIONS, "outer"),
    select("speed", "Shaft speed", 1, 1, 2, "speed", SPEEDS, "1800"),
    md("kpi_vel", "RMS velocity, 10-1000 Hz", 1, 2, 3,
       "### {v_rms:.2f} mm/s\nISO 10816-1 class II zone {zone}: {zone_text}. 1x {v1:.2f}, 2x {v2:.2f} mm/s RMS.", "primary"),
    md("kpi_wave", "Peak, crest factor, kurtosis", 1, 3, 4,
       "### {peak_g:.2f} g peak\nCrest factor {crest:.1f}, kurtosis {kurtosis:.1f} (Gaussian noise is 3). RMS {rms_g:.3f} g.", "warning"),
    md("diagnosis", "Diagnosis from the envelope spectrum", 2, 0, 12, "**{scope}.** {diagnosis}", "success"),
    tile("waveform", "Raw waveform, 51.2 M samples (uPlot extension)", 3, 0, 12,
         {"type": "raw_html", "config": {
             "extension": UPLOT,
             "options": {"x": "t", "series": [{"column": "a", "label": "Acceleration (g)"}], "y_label": "g"},
             "downsample": {"x": "t", "y": ["a"], "max_points": 40000},
             "height": "400px"}}, "info", exec_extra={"result_layout": "prefix"}),
    tile("waveform_slice", "Raw waveform, 4.1 M-sample slice, 400-480 s (native plotly_resampler: zoom to re-resample)", 4, 0, 12,
         {"type": "plotly_resampler", "config": {"theme_colors": True, "height": "340px", "max_points": 4000, "figure": {
             "data": [{"type": "scatter", "mode": "lines", "name": "Acceleration", "x": "@t", "y": "@a",
                       "line": {"width": 1}, "hovertemplate": "%{x:.4f} s: %{y:.3f} g<extra></extra>"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 44, "l": 56}, "xaxis": {"title": "time (s)"},
                        "yaxis": {"title": "acceleration (g)"}}}}}, "secondary"),
    tile("spectrum", "Acceleration spectrum (Welch, steady state, log scale)", 5, 0, 6,
         {"type": "plotly", "config": {"theme_colors": True, "height": "380px", "figure": {
             "data": [{"type": "scatter", "mode": "lines", "name": "PSD", "x": "@f", "y": "@psd",
                       "line": {"color": "#9fb3c8", "width": 1}, "hovertemplate": "%{x:.1f} Hz<extra></extra>"}, MARK],
             "layout": {"margin": {"t": 10, "r": 14, "b": 44, "l": 64}, "showlegend": False,
                        "xaxis": {"title": "frequency (Hz)", "type": "log", "range": [1, 4.41]},
                        "yaxis": {"title": "g²/Hz", "type": "log", "exponentformat": "power"}}}}}, "info"),
    tile("envelope", "Envelope spectrum (band-pass 4.8-8 kHz, Hilbert demodulation)", 5, 1, 6,
         {"type": "plotly", "config": {"theme_colors": True, "height": "380px", "figure": {
             "data": [{"type": "scatter", "mode": "lines", "name": "Envelope", "x": "@f", "y": "@env",
                       "line": {"color": "#9fb3c8", "width": 1}, "hovertemplate": "%{x:.1f} Hz<extra></extra>"}, MARK],
             "layout": {"margin": {"t": 10, "r": 14, "b": 44, "l": 64}, "showlegend": False,
                        "xaxis": {"title": "envelope frequency (Hz)", "range": [0, 1000]},
                        "yaxis": {"title": "envelope amplitude (g)"}}}}}, "danger"),
    tile("waterfall", "Spectrogram of the whole run, 0-8 kHz: run-up, steady, coast-down", 6, 0, 12,
         {"type": "plotly", "config": {"theme_colors": True, "height": "400px", "figure": {
             "data": [{"type": "heatmap", "x": "@t", "y": "@f_khz", "z": "@db", "colorscale": "Inferno",
                       "zmin": -78, "zmax": -38, "colorbar": {"title": "dB re 1 g²/Hz"},
                       "hovertemplate": "%{x:.0f} s, %{y:.2f} kHz: %{z:.0f} dB<extra></extra>"}],
             "layout": {"margin": {"t": 10, "r": 14, "b": 44, "l": 56},
                        "xaxis": {"title": "time (s)"}, "yaxis": {"title": "frequency (kHz)"}}}}}, "secondary"),
]


def build(version=VERSION):
    module = {
        "schema_version": "1.0",
        "module_id": MODULE_ID,
        "module_type": "app",
        "label": "Vibration Lab",
        "description": "Vibration analysis of a rotating machine with synthetic data: 51.2 million accelerometer samples "
                       "through a run-up, steady run and coast-down, with five machine conditions. The raw waveform in the "
                       "uPlot extension, a native plotly_resampler slice, the spectrum, the envelope spectrum where bearing "
                       "defect frequencies stand out, a spectrogram, and ISO 10816 KPIs.",
        "version": version,
        "service_dependencies": [
            {"service_type": "lambda", "name": "vibration_lab.vib", "required": True},
            {"service_type": "s3", "name": "stratabi system bucket (tile results and the waveform cache)", "required": True},
            {"service_type": "other", "name": "uplot_blocks (the uPlot extension)", "required": True},
        ],
        "lambdas": [{"function_id": "vib", "handler": "handler.handler", "runtime": RUNTIME, "memory_mb": MEMORY_MB,
                     "timeout_seconds": TIMEOUT_S, "trigger": "dashboard_event",
                     "description": "Every tile: generates and caches the 51.2 M-sample run once per condition and speed, "
                                    "then answers each tile from the cache."}],
        "layout": copy.deepcopy(LAYOUT),
        "metadata": {"author": "Shaleio", "tags": ["engineering", "vibration", "time-series", "demo", "synthetic"]},
    }
    (HERE / "module.json").write_text(json.dumps(module, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    local = []
    for t in LAYOUT:
        t = copy.deepcopy(t)
        if t["id"] in ("waveform",):
            continue  # needs core's extension resolver and the S3 prefix; checked live
        if "exec" in t:
            t["exec"] = {"type": "cache", "cache_s3_uri": f"s3://stratabi-mock/modules/{MODULE_ID}/{t['id']}.parquet"}
            t.pop("triggered_by", None)
            t.pop("load", None)
        local.append(t)
    page = {"name": MODULE_ID, "description": module["description"], "layout": local}
    (HERE / "local-pages").mkdir(exist_ok=True)
    (HERE / "local-pages" / "vibration_lab.json").write_text(json.dumps(page, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return module


if __name__ == "__main__":
    v = sys.argv[sys.argv.index("--version") + 1] if "--version" in sys.argv else VERSION
    build(v)
    print("wrote module.json and local-pages/vibration_lab.json", v)
