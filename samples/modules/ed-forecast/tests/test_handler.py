"""The Lambda contract: every tile's frame has the columns its block binds, inputs are parsed defensively,
the manifest is what build.py writes, the pages validate and lint clean, and the package stays small. No AWS:
results are written to an in-memory stand-in for S3.

    python -m pytest samples/modules/ed-forecast/tests -q
"""
import io
import json
import re
import sys
from pathlib import Path

import pandas as pd
import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "src" / "edfc"))
import build  # noqa: E402
import handler  # noqa: E402
import hospital  # noqa: E402

MODULE = json.loads((HERE / "module.json").read_text(encoding="utf-8"))
LAYOUT = MODULE["layout"]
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
INPUT_SETS = [{}, {"horizon": "28", "level": "95", "threshold": "90", "surge": 25, "beds": 300, "los": -15},
              {"horizon": "7", "level": "80", "threshold": "100", "surge": [-10], "beds": {"value": 360}, "los": "10"}]


@pytest.mark.parametrize("inputs", INPUT_SETS, ids=["defaults", "surge-few-beds", "quiet"])
@pytest.mark.parametrize("tile", DATA_TILES, ids=lambda t: t["id"])
def test_every_tile_writes_the_columns_its_block_binds(s3, tile, inputs):
    entry = getattr(handler, MODULE["lambdas"][tile["exec"]["lambda_index"]]["handler"].split(".", 1)[1])
    out = entry(_event(tile["id"], inputs))
    assert out["status"] == "SUCCEEDED", out
    df = pd.read_parquet(io.BytesIO(s3.objects[f"r/{tile['id']}.parquet"]))
    missing = _columns_needed(tile) - set(df.columns)
    assert not missing, f"{tile['id']} lacks {missing}"
    assert len(df) >= 1


def test_census_chart_and_table_cover_the_horizon(s3):
    handler.forecast_handler(_event("census_chart", {"horizon": "21"}))
    df = pd.read_parquet(io.BytesIO(s3.objects["r/census_chart.parquet"]))
    assert len(df) == handler.HISTORY_DAYS + 21
    fut = df.iloc[handler.HISTORY_DAYS:]
    assert (fut["lo"] <= fut["median"]).all() and (fut["median"] <= fut["hi"]).all()
    handler.forecast_handler(_event("projection_table", {"horizon": "21", "beds": 300}))
    t = pd.read_parquet(io.BytesIO(s3.objects["r/projection_table.parquet"]))
    assert len(t) == 21 and t["date"].iloc[0] == "2026-12-01"
    assert set(t["status"]) <= {"Over", "Watch", "OK"}
    assert (t["occupancy_pct"] == (100 * t["census"] / 300).round(1)).all()


def test_inputs_are_parsed_defensively():
    p = handler.parse({"horizon": "1000", "level": "0.5", "threshold": "nope", "surge": "nan", "beds": 9999, "los": -99})
    assert p.horizon == 14 and p.level == 0.90 and p.threshold_pct == 95.0
    assert handler.parse({"level": 0.95, "horizon": 21.0}).level == 0.95
    assert p.surge_pct == 0.0 and p.beds == handler.BEDS[1] and p.los_pct == handler.LOS[0]
    assert handler.parse({}) == handler.census.Plan()


def test_unknown_tiles_fail_cleanly(s3):
    assert handler.forecast_handler(_event("nope"))["status"] == "FAILED"
    assert handler.history_handler(_event("census_chart"))["status"] == "FAILED"


def test_module_json_is_what_build_writes():
    committed = (HERE / "module.json").read_text(encoding="utf-8")
    module = build.build()
    assert json.dumps(module, indent=2, ensure_ascii=False) + "\n" == committed, "run python build.py"


def test_pages_validate_and_lint_clean():
    from stratabi.cli import _schema_errors
    from stratabi.core.design_lint import lint
    page = {"name": "ed_forecast_page", "description": MODULE["description"], "layout": LAYOUT}
    local = json.loads((HERE / "local-pages" / "ed_forecast.json").read_text(encoding="utf-8"))
    for dash in (page, local):
        assert _schema_errors(dash) == []
        assert [f for f in lint(dash)["findings"] if f["severity"] in ("error", "warning")] == []


def test_each_scenario_tile_follows_its_controls():
    by_id = {t["id"]: t for t in LAYOUT}
    controls = {t["block"]["config"]["input_id"]: t["id"] for t in LAYOUT if t["block"]["type"].startswith("input_")}
    assert set(by_id["census_chart"]["triggered_by"]) == set(controls.values())
    assert set(by_id["arrivals_chart"]["triggered_by"]) == {controls["horizon"], controls["level"], controls["surge"]}
    for tid in ("kpi_accuracy", "season_chart", "pattern_heatmap"):
        assert "triggered_by" not in by_id[tid]                       # history: load once, no re-runs


def test_the_lambda_package_is_small_and_has_no_heavy_dependencies():
    files = sorted(p.name for p in (HERE / "src" / "edfc").glob("*.py"))
    script = (HERE / "scripts" / "build.sh").read_text(encoding="utf-8")
    assert all(f in script for f in files)
    assert sum((HERE / "src" / "edfc" / f).stat().st_size for f in files) < 120_000
    for f in files:
        text = (HERE / "src" / "edfc" / f).read_text(encoding="utf-8")
        assert not re.search(r"^\s*(import|from)\s+(scipy|statsmodels|sklearn)", text, re.M), f


def test_history_tiles_describe_the_data(s3):
    handler.history_handler(_event("pattern_heatmap"))
    h = pd.read_parquet(io.BytesIO(s3.objects["r/pattern_heatmap.parquet"]))
    assert len(h) == 7 * 24
    by_hour = h.groupby("hour")["arrivals"].mean()
    assert by_hour.idxmax() in range(9, 15) and by_hour.idxmin() in range(2, 7)   # late-morning peak, quiet small hours
    handler.history_handler(_event("season_chart"))
    s = pd.read_parquet(io.BytesIO(s3.objects["r/season_chart.parquet"]))
    assert len(s) == hospital.N_DAYS and s["holiday"].notna().sum() >= 10
