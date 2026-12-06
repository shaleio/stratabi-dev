"""County Map: the synthetic model and its Lambda. Real numpy, pandas and pyarrow are needed (the repository's
unit suite stubs them), so run this folder on its own:

    python -m pytest samples/modules/county-map/tests -q

The point of the module is the small-count rule: no value derived from a count of 1 to 10 may leave the
Lambda. The tests check the rule at its boundary, then every metric, year, county and age band, and every
result the handler writes."""
import io
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(HERE / "src" / "county"), str(HERE)]
import handler  # noqa: E402
import model  # noqa: E402

COUNT_COLUMNS = {"num", "den", "numerator", "denominator", "count", "visits", "n"}


# ----------------------------------------------------------------------------- the rule itself --
@pytest.mark.parametrize("num,den,kind,hidden", [
    (0, 50, "share", False), (1, 50, "share", True), (10, 50, "share", True), (11, 50, "share", False),
    (30, 50, "share", False), (40, 50, "share", True),          # 10 not-events: the complement is a cell
    (39, 50, "share", False), (50, 50, "share", False),
    (30, 10, "share", True), (30, 11, "share", False), (0, 0, "share", False),
    (1, 500, "rate", True), (10, 500, "rate", True), (11, 500, "rate", False), (400, 10, "rate", True),
    (490, 500, "rate", False)])
def test_cell_size_rule_at_its_boundary(num, den, kind, hidden):
    assert bool(model.suppress(np.array(num), np.array(den), kind)) is hidden


def test_publishable_never_returns_a_rate_for_a_hidden_cell():
    rng = np.arange(0, 60)
    num, den = np.meshgrid(rng, rng)
    for kind in ("share", "rate"):
        keep = num <= den if kind == "share" else np.ones_like(num, dtype=bool)
        rate, status = model.publishable(num[keep], den[keep], kind)
        hidden = model.suppress(num[keep], den[keep], kind) & (den[keep] > 0)
        assert np.isnan(rate[hidden]).all()
        assert (status[hidden] == "suppressed").all()
        assert (status[den[keep] == 0] == "none").all()


# --------------------------------------------------------------------------------- the model --
def test_the_model_is_deterministic():
    model.cells.cache_clear()
    a = model.map_payload("screening", 2021)
    model.cells.cache_clear()
    b = model.map_payload("screening", 2021)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_there_are_suppressed_counties_to_show_but_most_are_reported():
    for metric in model.METRICS:
        p = model.map_payload(metric, 2024)
        assert 10 <= len(p["suppressed"]) < 0.3 * 3142
        assert len(p["values"]) > 0.7 * 3142
        assert not set(p["values"]) & set(p["suppressed"])


def test_geographic_structure_urban_better_than_rural_and_states_differ():
    cy = model.county_year("screening", 5)
    ok = cy["status"] == "ok"
    pop = model.places()["pop"]
    assert np.median(cy["rate"][ok & (pop > 250_000)]) > np.median(cy["rate"][ok & (pop < 10_000)]) + 2
    state = model.places()["state_idx"]
    means = [np.nanmean(cy["rate"][ok & (state == s)]) for s in range(model.places()["n_states"]) if (ok & (state == s)).sum() > 5]
    assert np.std(means) > 1.5


def test_the_year_dip_and_the_fixed_legend_domain():
    t = {r["year"]: r["nation"] for r in model.trend(model.DEFAULT_COUNTY, "screening")}
    assert t[2020] < t[2019] - 3
    assert model.domain("screening") == model.domain("screening")
    for metric in model.METRICS:
        lo, hi = model.domain(metric)
        vals = np.array(list(model.map_payload(metric, 2024)["values"].values()))
        assert lo <= np.percentile(vals, 5) and np.percentile(vals, 95) <= hi


def test_topology_and_county_list_agree():
    topo = json.loads((HERE / "app-src" / "vendor" / "counties-albers-10m.json").read_text(encoding="utf-8"))
    ids = {g["id"] for g in topo["objects"]["counties"]["geometries"]}
    assert ids == set(model.geography()["fips"])
    assert model.DEFAULT_COUNTY in ids and len(ids) == 3142


# ------------------------------------------------------------ suppression never emits a count --
def _walk(value, found):
    if isinstance(value, dict):
        for k, v in value.items():
            found.append(("key", str(k)))
            _walk(v, found)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _walk(v, found)


def test_the_map_payload_carries_no_counts():
    for metric in model.METRICS:
        for year in model.YEARS:
            p = model.map_payload(metric, year)
            keys = []
            _walk({k: v for k, v in p.items() if k not in ("values", "states")}, keys)
            assert not {k for kind, k in keys} & COUNT_COLUMNS
            assert len(json.dumps(p)) < 1_000_000                    # a sync op result is at most 1 MB
            for v in list(p["values"].values()) + list(p["states"].values()):
                assert v is None or isinstance(v, float)


def test_no_published_value_comes_from_a_small_cell_anywhere():
    """Every county, metric, year and band: if its counts are in 1..10 (or the rule says so) the output is empty."""
    for metric in model.METRICS:
        c, kind = model.cells(metric), model.METRICS[metric]["kind"]
        for yi, year in enumerate(model.YEARS):
            payload = model.map_payload(metric, year)
            published = set(payload["values"])
            num, den = c["num"][:, yi, :].sum(axis=1), c["den"][:, yi, :].sum(axis=1)
            hidden = model.suppress(num, den, kind)
            fips = model.geography()["fips"]
            for i in np.where(hidden)[0]:
                assert fips[i] not in published
            for i in np.where(~hidden & (den > 0))[0][:400]:
                assert fips[i] in published
        # age bands, for a spread of counties including the small ones
        for i in list(range(0, 3142, 53)) + [int(j) for j in np.argsort(model.places()["pop"])[:60]]:
            fp = model.geography()["fips"][i]
            for row in model.bands(fp, metric, 2024):
                b = model.BANDS.index(row["band"])
                n, d = int(c["num"][i, 5, b]), int(c["den"][i, 5, b])
                if model.suppress(np.array(n), np.array(d), kind) or d == 0:
                    assert row["county"] is None and "suppressed" in row["label"] or d == 0


def _small(df: pd.DataFrame):
    """Integer-valued columns that would be a count: every such value must be 0 or above 10."""
    for col in df.columns:
        s = pd.to_numeric(df[col], errors="coerce").dropna()
        if len(s) and col in COUNT_COLUMNS | {"patients"}:
            assert not ((s >= 1) & (s <= model.SMALL)).any(), col


def test_every_frame_for_every_county_hides_counts_from_one_to_ten():
    sample = list(range(0, 3142, 41)) + [int(j) for j in np.argsort(model.places()["pop"])[:40]]
    fips = [model.geography()["fips"][i] for i in sample]
    for metric in model.METRICS:
        for year in (2020, 2024):
            for fp in fips:
                for df in (handler.card_frame(fp, metric, year), handler.trend_frame(fp, metric),
                           handler.bands_frame(fp, metric, year), handler.rank_frame(fp, metric, year)):
                    assert not set(df.columns) & COUNT_COLUMNS
                    _small(df)
                p = model.profile(fp, metric, year)
                if p["status"] != "ok":
                    assert p["value"] is None and p["patients"] is None and p["rank"] is None
                else:
                    assert p["patients"] > model.SMALL


def test_a_suppressed_county_shows_no_number_in_any_tile():
    metric = "diabetes_control"
    cy = model.county_year(metric, 5)
    i = int(np.where(cy["status"] == "suppressed")[0][0])
    fp = model.geography()["fips"][i]
    card = handler.card_frame(fp, metric, 2024).iloc[0]
    assert card["value_text"] == "suppressed" and "no number" in card["patients_text"]
    assert not any(ch.isdigit() for ch in card["rank_text"])
    ranks = handler.rank_frame(fp, metric, 2024)
    row = ranks[ranks["county"] == model.geography()["name"][i]]
    assert row["value_text"].iloc[0] == "suppressed"
    assert (ranks["here"] == "selected").sum() == 1


# ------------------------------------------------------------------------------- the handler --
class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kw):
        self.objects[(Bucket, Key)] = Body


@pytest.fixture()
def s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(handler, "_client", lambda name="s3": fake)
    return fake


def _event(tile=None, inputs=None, app=None):
    e = {"inputs": {"inputs": inputs or {}}, "tile_id": tile or "", "run_id": "t", "invocation": "sync",
         "status_context": {"system_bucket": "b", "result_s3_key": "k/result.parquet", "run_id": "t"}}
    if app:
        e["app"] = app
    return e


@pytest.mark.parametrize("tile,rows", [("county_card", 1), ("county_trend", 6), ("county_bands", 5), ("county_rank", 11)])
def test_each_tile_writes_a_parquet_frame(s3, tile, rows):
    out = handler.data_handler(_event(tile, {"county": "06037", "metric": "screening", "year": "2022"}))
    assert out["status"] == "SUCCEEDED"
    df = pd.read_parquet(io.BytesIO(s3.objects[("b", "k/result.parquet")]))
    assert len(df) == rows


def test_the_op_writes_json_and_rejects_unknown_ops(s3):
    out = handler.data_handler(_event(app={"op": "county_map", "args": {"metric": "ed_visits", "year": 2020}}))
    assert out["status"] == "SUCCEEDED"
    body = json.loads(s3.objects[("b", "k/result.parquet")])
    assert body["metric"] == "ed_visits" and body["year"] == 2020 and body["unit"] == "per 1,000"
    assert handler.data_handler(_event(app={"op": "nope", "args": {}}))["status"] == "FAILED"
    assert handler.data_handler(_event("mystery"))["status"] == "FAILED"


def test_bad_inputs_fall_back_to_the_defaults(s3):
    for bad in ({"county": "'; drop table", "metric": "x", "year": "1900"}, {"county": "99999"}, {"county": {"value": ["17031"]}}):
        assert handler.data_handler(_event("county_card", bad))["status"] == "SUCCEEDED"
    df = pd.read_parquet(io.BytesIO(s3.objects[("b", "k/result.parquet")]))
    assert df["fips"].iloc[0] == "17031"


def test_the_handler_is_fast():
    import time
    t0 = time.perf_counter()
    for metric in model.METRICS:
        handler.card_frame("17031", metric, 2024), handler.rank_frame("17031", metric, 2024)
    assert time.perf_counter() - t0 < 5


def test_module_json_is_what_build_py_writes():
    import build
    built = build.build()
    assert json.loads((HERE / "module.json").read_text(encoding="utf-8")) == json.loads(json.dumps(built))
    op = built["app"]["operations"][0]
    assert op["op"] == "county_map" and op["input_schema"]["additionalProperties"] is False
