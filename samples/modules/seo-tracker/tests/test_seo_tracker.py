"""SEO Tracker: the generator is deterministic, the cards reconcile with the detail tables, the story is in the
data, and every tile binds columns its function returns. Needs the real numpy, pandas and pyarrow.

  python -m pytest -q samples/modules/seo-tracker/tests
"""
import io
import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE / "src" / "seo")]
import build  # noqa: E402
import handler  # noqa: E402
import model  # noqa: E402
import tiles  # noqa: E402

COMBOS = [
    {}, {"period": "28"}, {"period": "180", "device": "mobile"}, {"country": "GB", "group": "desks"},
    {"brand": "nonbranded", "group": "learn", "period": "28"}, {"brand": "branded"}, {"group": "guides", "device": "tablet"},
]


@pytest.fixture(scope="module")
def cube():
    return model.get_cube()


def sel(p, cube):
    return tiles.parse_inputs(p, cube=cube)


# ------------------------------------------------------------------------------ determinism --
def test_generator_is_deterministic(cube):
    again = model.Cube(model.SEED)
    for name in ("impressions", "clicks", "sessions", "conversions", "pos_x_impr", "pos"):
        assert np.array_equal(getattr(cube, name), getattr(again, name)), name
    assert np.array_equal(cube.bl_new, again.bl_new) and np.array_equal(cube.rd, again.rd)
    assert np.array_equal(cube.cwv["lcp"], again.cwv["lcp"])


def test_seed_changes_the_data(cube):
    assert not np.array_equal(cube.clicks, model.Cube(model.SEED + 1).clicks)


def test_shape_and_period(cube):
    assert model.T == 548 and len(model.DATES) == 548 and model.DATES[-1] == model.END
    assert cube.clicks.shape == (model.K, 3, 6, 548)
    assert model.N_TRACKED == 55 and model.K == 55 + len(model.PAGES)


# ------------------------------------------------------------------------------ reconciliation --
@pytest.mark.parametrize("p", COMBOS, ids=lambda p: ",".join(f"{k}={v}" for k, v in p.items()) or "defaults")
def test_cards_reconcile_with_tables(cube, p):
    s = sel(p, cube)
    k = tiles.kpis(s).iloc[0]
    pg = tiles.pages(s, limit=None)
    kw = tiles.keywords(s, tracked_only=False)
    assert pg["clicks"].sum() == k["clicks"] == kw["clicks"].sum()
    assert pg["impressions"].sum() == k["impressions"] == kw["impressions"].sum()
    assert pg["conversions"].sum() == k["conversions"]
    # the daily trend over the same days
    tr = tiles.trend(s)
    assert tr["clicks"].tail(s.days).sum() == k["clicks"]
    assert tr["sessions"].tail(s.days).sum() == k["sessions"]
    # click-through rate and position are the impression-weighted ratios of the same rows
    assert k["ctr"] == pytest.approx(100 * k["clicks"] / k["impressions"])
    if k["impressions"]:
        assert (pg["position"] * pg["impressions"]).sum() / pg["impressions"].sum() == pytest.approx(k["position"], abs=0.06)
    # weekly page-group chart adds up to the daily trend over the whole 78 weeks it covers
    g = tiles.groups(s)
    assert g["clicks"].sum() == tr["clicks"].iloc[2:2 + 7 * model.N_WEEKS].sum()


@pytest.mark.parametrize("p", COMBOS, ids=lambda p: ",".join(f"{k}={v}" for k, v in p.items()) or "defaults")
def test_audience_splits_add_up(cube, p):
    s = sel(p, cube)
    a = tiles.audience(s)
    # each split ignores its own filter, so it must equal the cards with that filter cleared
    dev_total = tiles.kpis(s.with_(device="all")).iloc[0]["clicks"]
    cty_total = tiles.kpis(s.with_(country="all")).iloc[0]["clicks"]
    assert a[a.dimension == "device"]["clicks"].sum() == dev_total
    assert a[a.dimension == "country"]["clicks"].sum() == cty_total
    assert a[a.dimension == "device"]["share_pct"].sum() == pytest.approx(100, abs=0.3)


def test_tracked_keywords_plus_long_tail_is_the_total(cube):
    s = sel({}, cube)
    full = tiles.keywords(s, tracked_only=False)
    tracked = tiles.keywords(s)
    assert len(tracked) == model.N_TRACKED
    assert full["clicks"].sum() > tracked["clicks"].sum()
    assert 0.4 < tracked["clicks"].sum() / full["clicks"].sum() < 0.9


def test_brand_filter_splits_the_total(cube):
    all_, b, nb = (tiles.kpis(sel({"brand": x}, cube)).iloc[0]["clicks"] for x in ("all", "branded", "nonbranded"))
    assert b + nb == all_


def test_backlinks_by_group_add_up(cube):
    total = tiles.backlinks(sel({}, cube))
    parts = [tiles.backlinks(sel({"group": g}, cube)) for g, _ in model.GROUPS]
    assert sum(p["new_links"].sum() for p in parts) == total["new_links"].sum()
    assert sum(p["referring_domains"].iloc[-1] for p in parts) == total["referring_domains"].iloc[-1]
    assert (total["lost_links"] <= 0).all()


# ------------------------------------------------------------------------------------ the story --
def _weekly_group(cube, group, **f):
    g = tiles.groups(sel({"group": group, **f}, cube))
    return g["clicks"].to_numpy(float), pd.to_datetime(g["week_end"])


def _mean_between(vals, weeks, a, b):
    m = (weeks >= pd.Timestamp(a)) & (weeks < pd.Timestamp(b))
    return vals[m].mean()


def test_update_one_dip_and_recovery(cube):
    v, w = _weekly_group(cube, "learn")
    before = _mean_between(v, w, "2025-08-10", "2025-10-05")
    trough = _mean_between(v, w, "2025-10-20", "2025-11-20")
    after = _mean_between(v, w, "2026-01-05", "2026-02-10")
    assert trough < 0.75 * before                  # a clear dip
    assert after > 0.97 * before                   # back at or above where it was


def test_guides_surge_after_update_two(cube):
    v, w = _weekly_group(cube, "guides")
    early = _mean_between(v, w, "2025-06-01", "2025-12-01")
    late = _mean_between(v, w, "2026-09-01", "2026-12-01")
    assert late > 4 * early
    others = sum(_weekly_group(cube, g)[0] for g, _ in model.GROUPS if g != "guides")
    assert v[-1] / (v[-1] + others[-1]) > 2 * v[0] / (v[0] + others[0])


def test_mobile_cwv_regression_lines_up_with_a_rank_drop(cube):
    s = sel({"group": "desks"}, cube)
    c = tiles.cwv_rank(s)
    w = pd.to_datetime(c["week_end"])
    pre, mid, post = (lambda a, b: c[(w >= a) & (w < b)])("2026-03-01", "2026-04-28"), \
        (lambda a, b: c[(w >= a) & (w < b)])("2026-06-15", "2026-08-01"), (lambda a, b: c[(w >= a) & (w < b)])("2026-10-01", "2026-11-30")
    for k in ("lcp_pass", "cls_pass"):
        assert mid[k].mean() < 0.8 * pre[k].mean()             # the vitals fall out of "good"...
        assert post[k].mean() > 0.9 * pre[k].mean()            # ...and the fix brings them back
    gap = lambda d: (d["pos_mobile"] - d["pos_desktop"]).mean()  # noqa: E731
    assert gap(mid) > gap(pre) + 1.5                            # mobile ranks worse than desktop only in the window
    assert gap(post) < gap(pre) + 0.7
    # the rank effect follows the vitals, not the other way round
    cwv_drop = w[(c["lcp_pass"] < 0.8 * pre["lcp_pass"].mean())].min()
    pos_drop = w[((c["pos_mobile"] - c["pos_desktop"]) > gap(pre) + 1.0)].min()
    assert cwv_drop < pos_drop


def test_decay_lists_old_howto_pages_first(cube):
    d = tiles.decay(sel({}, cube))
    assert len(d) >= 3 and (d["change_pct"] <= -8).all()
    assert d["page"].iloc[0].startswith("/learn/") and (d["status"] == "Decaying").any()


def test_keyword_movement_arrows(cube):
    kw = tiles.keywords(sel({"period": "180"}, cube))
    assert set(kw["movement"].str[0]) <= {"▲", "▼", "–", "n"}
    up = kw[kw["movement"].str.startswith("▲")]
    assert (up["rank_change"] >= 0.5).all() and (up["rank_now"] < up["rank_then"]).all()


# ------------------------------------------------------------------------------ Core Web Vitals --
def test_good_thresholds_are_the_published_ones():
    assert model.CWV_GOOD == {"lcp_s": 2.5, "inp_ms": 200.0, "cls": 0.1} and model.CWV_PASS_SHARE == 0.75


def test_pass_flags_follow_the_thresholds(cube):
    assert np.array_equal(cube.cwv_pass["lcp"], cube.cwv["lcp"] <= 2.5)
    assert np.array_equal(cube.cwv_pass["inp"], cube.cwv["inp"] <= 200.0)
    assert np.array_equal(cube.cwv_pass["cls"], cube.cwv["cls"] <= 0.1)
    assert np.array_equal(cube.cwv_pass["all"], cube.cwv_pass["lcp"] & cube.cwv_pass["inp"] & cube.cwv_pass["cls"])
    now = tiles.cwv_now(sel({}, cube))
    assert now["pass_pct"].between(0, 100).all() and set(now["metric"]) == {m for _, m in tiles.METRICS}


# --------------------------------------------------------------------------------- the manifest --
def _refs(obj, out):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("split_by", "target") and isinstance(v, str):
                out.add(v.lstrip("@"))
            _refs(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _refs(v, out)
    elif isinstance(obj, str):
        m = re.match(r"^@([A-Za-z_][A-Za-z0-9_]*)", obj)
        if m:
            out.add(m.group(1))
    return out


def test_every_tile_binds_columns_its_function_returns(cube):
    module = build.build()
    s = sel({}, cube)
    n = 0
    for page in module["pages"]:
        for t in page["layout"]:
            ex = t.get("exec")
            if not ex:
                continue
            n += 1
            assert ex["module_id"] == "seo_tracker" and 0 <= ex["lambda_index"] < len(module["lambdas"])
            fn = module["lambdas"][ex["lambda_index"]]["handler"].split(".", 1)[1]
            assert t["id"] in (handler.OVERVIEW if fn == "overview_handler" else handler.DETAIL), t["id"]
            cols = set(tiles.BUILDERS[t["id"]](s).columns)
            cfg = t["block"]["config"]
            wanted = _refs(cfg.get("figure"), set()) | set(re.findall(r"\{([A-Za-z_]\w*)", cfg.get("template", "")))
            wanted |= {c["field"] for c in cfg.get("column_defs", [])}
            assert wanted and wanted <= cols, (t["id"], sorted(wanted - cols))
    assert n == 15
    assert len(module["pages"]) == 2


def test_event_markers_come_from_the_generator(cube):
    dates = [e["date"] for e in model.EVENTS]
    assert [s["x0"] for s in build.event_shapes()] == dates
    assert all(model.DATES[0] < pd.Timestamp(d) < model.END for d in dates)
    assert all("Synthetic" in e["label"] for e in model.EVENTS if e["kind"] == "update")


def test_everything_is_marked_synthetic_and_fictional():
    text = (HERE / "module.json").read_text(encoding="utf-8")
    assert text.count("Synthetic data") >= 2
    hosts = set(re.findall(r"(?:www\.)?[a-z0-9-]+\.(?:com|net|org|io|co|example|test)\b", text))
    assert hosts <= {"www.fennimar.example"}, hosts


# --------------------------------------------------------------------------------- the handlers --
class _FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kw):
        self.objects[(Bucket, Key)] = Body


def _event(tile_id, inputs):
    return {"tile_id": tile_id, "tile": {"id": tile_id}, "invocation": "sync", "run_id": "t", "inputs": {"inputs": inputs},
            "status_context": {"system_bucket": "b", "result_s3_key": "r/x.parquet", "result_kind": "dataframe", "result_format": "parquet"}}


@pytest.fixture()
def fake(monkeypatch):
    s3 = _FakeS3()
    monkeypatch.setattr(handler, "_client", lambda name="s3": s3)
    return s3


def test_handlers_write_a_parquet_result(fake):
    out = handler.overview_handler(_event("kpi_clicks", {"period": {"value": "28"}, "device": ["mobile"], "group": "desks"}))
    assert out["status"] == "SUCCEEDED"
    df = pd.read_parquet(io.BytesIO(fake.objects[("b", "r/x.parquet")]))
    assert df.iloc[0]["days"] == 28
    out = handler.detail_handler(_event("keywords", {}))
    assert out["status"] == "SUCCEEDED" and len(pd.read_parquet(io.BytesIO(fake.objects[("b", "r/x.parquet")]))) == model.N_TRACKED


def test_handlers_refuse_unknown_tiles_and_survive_odd_inputs(fake):
    assert handler.overview_handler(_event("keywords", {}))["status"] == "FAILED"
    assert handler.detail_handler(_event("nope", {}))["status"] == "FAILED"
    out = handler.overview_handler(_event("kpi_ctr", {"period": "7; DROP", "device": "x" * 500, "country": None, "group": {}, "brand": 3}))
    assert out["status"] == "SUCCEEDED"
    df = pd.read_parquet(io.BytesIO(fake.objects[("b", "r/x.parquet")]))
    assert df.iloc[0]["days"] == 90


def test_an_empty_selection_still_answers(fake):
    for fn, tid in ((handler.overview_handler, "kpi_position"), (handler.detail_handler, "keywords"), (handler.detail_handler, "decay"),
                    (handler.detail_handler, "pages"), (handler.overview_handler, "groups")):
        assert fn(_event(tid, {"group": "accessories", "brand": "branded"}))["status"] == "SUCCEEDED", tid


def test_a_tile_is_fast_enough_for_a_sync_call(cube):
    import time
    t0 = time.perf_counter()
    for tid, f in tiles.BUILDERS.items():
        f(sel({}, cube))
    assert time.perf_counter() - t0 < 4.0                # all fifteen tiles, warm
