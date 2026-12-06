"""The Lambda contract: every tile's frame has the columns its block binds, inputs are parsed defensively,
the app operation answers what the app draws, the direct forecast call validates its input, and the
packaging stays small. No AWS: results are written to an in-memory stand-in for S3.

    python -m pytest samples/modules/cost-forecast/tests -q
"""
import io
import json
import re
import sys
from pathlib import Path

import jsonschema
import numpy as np
import pandas as pd
import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "src" / "costfc"))
import build  # noqa: E402
import handler  # noqa: E402
import ledger  # noqa: E402

MODULE = json.loads((HERE / "module.json").read_text(encoding="utf-8"))
LAYOUT = MODULE["app"]["layout"]
REF = re.compile(r"^@([A-Za-z_][A-Za-z0-9_]*)(\[-?\d+\])?$")


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **_):
        self.objects[Key] = Body


@pytest.fixture()
def s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(handler, "_s3", fake)
    return fake


def _event(tile_id, inputs=None):
    return {"inputs": {"inputs": inputs or {}}, "tile": {"id": tile_id}, "tile_id": tile_id, "run_id": "t",
            "invocation": "sync", "status_context": {"system_bucket": "b", "result_s3_key": f"r/{tile_id}.parquet"}}


def _bound(obj, out):
    if isinstance(obj, str):
        m = REF.match(obj)
        if m:
            out.add(m.group(1))
    elif isinstance(obj, dict):
        for v in obj.values():
            _bound(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _bound(v, out)
    return out


def _columns_needed(tile):
    cfg = tile["block"]["config"]
    if tile["block"]["type"] == "markdown":
        return set(re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)", cfg["template"]))
    if tile["block"]["type"] == "table":
        return {c["field"] for c in cfg["column_defs"]}
    return _bound(cfg["figure"], set())


DATA_TILES = [t for t in LAYOUT if t.get("exec")]
INPUT_SETS = [
    {},
    {"center": "Logistics", "category": "Freight", "horizon": "24", "level": "80", "seasonal": "off", "order": "1,1,1",
     "scenario": [1, 2, 3, 4, -2, -4, -6, -8, 0.5, 1, 1.5, 2, 10, 20, 15, 5]},
    {"center": "Facilities", "category": "ALL", "horizon": "6", "level": "99", "seasonal": ["on"], "order": "auto"},
]


@pytest.mark.parametrize("inputs", INPUT_SETS, ids=["defaults", "logistics-freight", "facilities"])
@pytest.mark.parametrize("tile", DATA_TILES, ids=lambda t: t["id"])
def test_every_tile_writes_the_columns_its_block_binds(s3, tile, inputs):
    entry = getattr(handler, MODULE["lambdas"][tile["exec"]["lambda_index"]]["handler"].split(".", 1)[1])
    out = entry(_event(tile["id"], inputs))
    assert out["status"] == "SUCCEEDED", out
    df = pd.read_parquet(io.BytesIO(s3.objects[f"r/{tile['id']}.parquet"]))
    missing = _columns_needed(tile) - set(df.columns)
    assert not missing, f"{tile['id']} lacks {missing}"
    assert len(df) >= 1


def test_forecast_chart_shape_and_scenario_line(s3):
    handler.forecast_handler(_event("forecast_chart", {"horizon": "18"}))
    df = pd.read_parquet(io.BytesIO(s3.objects["r/forecast_chart.parquet"]))
    assert len(df) == ledger.N_MONTHS + 18
    assert df["scenario"].isna().all()                   # no line until a scenario is drawn
    assert (df["lo"].dropna() <= df["base"].dropna() + 1e-9).all() and (df["base"].dropna() <= df["hi"].dropna() + 1e-9).all()
    handler.forecast_handler(_event("forecast_chart", {"scenario": [0] * 12 + [5, 10, 10, 10]}))
    df = pd.read_parquet(io.BytesIO(s3.objects["r/forecast_chart.parquet"]))
    fut = df.iloc[ledger.N_MONTHS:]
    assert (fut["scenario"] > fut["base"]).all()          # dearer energy, dearer costs


def test_inputs_are_parsed_defensively():
    s = handler.parse({"center": "Nowhere", "category": 7, "horizon": "1000", "level": "0.9", "seasonal": "OFF",
                       "order": "9,9,9", "scenario": ["x"] * 16})
    assert s["center"] == "ALL" and s["category"] == "ALL" and s["horizon"] == 12 and s["level"] == 90
    assert s["seasonal"] is False and s["order"] is None and s["scenario"] == (0.0,) * 16
    s = handler.parse({"scenario": [999, -999, float("nan"), 3] + [0] * 12, "horizon": {"value": "24"}})
    assert s["scenario"][:4] == (50.0, -50.0, 0.0, 3.0) and s["horizon"] == 24
    assert handler.parse({})["seasonal"] is True


def test_unknown_tile_and_operation_fail_cleanly(s3):
    assert handler.forecast_handler(_event("nope"))["status"] == "FAILED"
    out = handler.drivers_handler({"app": {"op": "drop_tables", "args": {}}, "status_context": {"system_bucket": "b", "result_s3_key": "k"}})
    assert out["status"] == "FAILED"


def test_app_operation_answers_what_the_app_draws(s3):
    path = [0] * 12 + [5, 10, 10, 10]
    out = handler.drivers_handler({"app": {"op": "scenario", "args": {"center": "ALL", "category": "Energy",
                                                                      "horizon": "12", "level": "95", "path": path}},
                                   "status_context": {"system_bucket": "b", "result_s3_key": "op.json"}})
    assert out["status"] == "SUCCEEDED"
    body = json.loads(s3.objects["op.json"])
    assert [d["id"] for d in body["drivers"]] == ledger.DRIVERS
    assert all(len(d["history"]) == handler.DRIVER_HISTORY and len(d["base"]) == 12 for d in body["drivers"])
    assert len(body["future_months"]) == 12 and body["future_months"][0] == "2026-12"
    energy = body["drivers"][3]
    assert energy["effect_pct"] == pytest.approx(100 * (1.10 ** energy["elasticity"] - 1), abs=0.01)
    assert body["impact_lo_pct"] < body["impact_pct"] < body["impact_hi_pct"]
    assert body["synthetic"] is True


def test_operation_schema_accepts_what_the_app_sends_and_refuses_the_rest():
    schema = MODULE["app"]["operations"][0]["input_schema"]
    jsonschema.validate({"center": "ALL", "category": "Labor", "horizon": "12", "level": "95", "path": [0] * 16}, schema)
    jsonschema.validate({"center": None, "category": None, "horizon": None, "level": None, "path": None}, schema)
    for bad in ({"center": "Mars"}, {"path": [0] * 15}, {"path": [80] + [0] * 15}, {"sql": "select 1"}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, schema)


def test_direct_call_forecasts_any_series():
    y = ledger.series("Corporate", "Labor")
    out = handler.forecast_handler({"series": [float(v) for v in y], "start": "2019-01", "horizon": 6, "holdout": 12})
    assert out["status"] == "SUCCEEDED" and len(out["forecast"]) == 6
    assert out["forecast"][0]["month"] == "2026-12"
    assert all(r["lo"] < r["median"] < r["hi"] for r in out["forecast"])
    assert out["backtest"]["mape"] < out["backtest"]["mape_naive"]
    plain = handler.forecast_handler({"series": list(np.linspace(-5, 5, 60)), "seasonal": False, "log": False, "horizon": 3})
    assert plain["status"] == "SUCCEEDED" and "mean" in plain["forecast"][0]
    for bad in ({"series": "1,2,3"}, {"series": [1, 2, None] * 20}, {"series": [1.0] * 700},
                {"series": list(range(-3, 60))}, {"series": [1.0, 2.0] * 30, "horizon": 999}):
        assert handler.forecast_handler(bad)["status"] == "FAILED", bad


def test_module_json_is_what_build_writes(tmp_path, monkeypatch):
    committed = (HERE / "module.json").read_text(encoding="utf-8")
    local = (HERE / "local-pages" / "cost_forecast.json").read_text(encoding="utf-8")
    module = build.build()
    assert json.dumps(module, indent=2, ensure_ascii=False) + "\n" == committed, "run python build.py"
    assert (HERE / "local-pages" / "cost_forecast.json").read_text(encoding="utf-8") == local


def test_module_and_pages_validate_and_lint_clean():
    from stratabi.cli import _schema_errors
    from stratabi.core import html_app_lint
    from stratabi.core.design_lint import lint
    page = {"name": "cost_forecast_app", "description": MODULE["description"], "layout": json.loads(json.dumps(LAYOUT))}
    for t in page["layout"]:          # on its own page the app tile is the module's; elsewhere it names it
        if t["block"]["type"] == "html_app":
            t["block"]["config"]["module_id"] = MODULE["module_id"]
    local = json.loads((HERE / "local-pages" / "cost_forecast.json").read_text(encoding="utf-8"))
    for dash in (page, local):
        assert _schema_errors(dash) == []
        findings = lint(dash)["findings"]
        assert [f for f in findings if f["severity"] in ("error", "warning")] == []
    assert html_app_lint.is_html_app_module(HERE)
    found = html_app_lint.lint(HERE) or []
    assert [f for f in found if f.get("severity") in ("error", "warning")] == [], found


def test_the_lambda_package_is_small_and_has_no_heavy_dependencies():
    files = re.findall(r"src/costfc/(\w+\.py)", (HERE / "scripts" / "build.sh").read_text(encoding="utf-8"))
    assert sorted(files) == sorted(p.name for p in (HERE / "src" / "costfc").glob("*.py"))
    size = sum((HERE / "src" / "costfc" / f).stat().st_size for f in files)
    assert size < 120_000
    for f in files:
        text = (HERE / "src" / "costfc" / f).read_text(encoding="utf-8")
        assert not re.search(r"^\s*(import|from)\s+(scipy|statsmodels|sklearn)", text, re.M), f
