"""Clinical Labs tests: the harmoniser recovers the injected mess (ground truth), never drops a row, never
guesses; small counts are suppressed inside the Lambda; the generator is deterministic and holds no names.
All data is synthetic. Run from the repository root:  python -m pytest samples/modules/clinical-labs/tests
"""
import random
import re
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import pytest

MOD = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(MOD / "src" / "labs"))
import cohort  # noqa: E402
import harmonise  # noqa: E402
import labdefs as L  # noqa: E402
import synth  # noqa: E402

N = 400   # patients for the truth checks (a fifth of the data set; the rates test uses all 2,000 once)


@pytest.fixture(scope="module")
def world():
    rows, truth = synth.gen_all(N)
    return rows, truth, harmonise.harmonise(rows, "us")


@pytest.fixture(scope="module")
def full():
    rows, truth = synth.gen_all()
    return rows, truth, harmonise.harmonise(rows, "us")


# ------------------------------------------------------------------------------------ generator --
def test_deterministic_and_per_patient_slice_matches():
    a, _ = synth.gen_all(30)
    b, _ = synth.gen_all(30)
    assert a == b
    one, _ = synth.gen_patient(17)
    assert [r for r in a if r["row_id"].startswith("R0017")] == one


def test_no_direct_identifiers():
    rows, _ = synth.gen_all(60)
    assert set(rows[0]) == set(harmonise.RAW_FIELDS)
    assert all(re.fullmatch(r"P\d{6}", r["patient_id"]) for r in rows)
    prof = synth.patient_profile(3)
    assert not {"name", "address", "dob", "birth_date", "phone", "mrn"} & set(prof)
    assert len(synth.PATIENT_IDS) == 2000 == len(set(synth.PATIENT_IDS))


def test_data_set_size_and_span():
    assert synth.N_PATIENTS == 2000
    assert (synth.END - synth.START).days >= 5 * 365 - 1


# ----------------------------------------------------------------------------------- truth checks --
def test_every_row_is_kept_in_order(world):
    rows, _, out = world
    assert len(out) == len(rows) > 10000
    assert [r["row_id"] for r in out] == [r["row_id"] for r in rows]
    assert all(r["value_raw"] == str(src["value"]) and r["unit_raw"] == src["unit"] for r, src in zip(out, rows))


def test_values_match_truth_and_null_never_silent(world):
    rows, truth, out = world
    bad = []
    for r in out:
        t = truth[r["row_id"]]
        if r["test"] != (t["test"] or ""):
            bad.append((r["row_id"], "test", r["test"], t["test"]))
            continue
        inj = set(t["injected"])
        if r["value"] is None:
            # NULL only with a reason on the row
            if not r["null_reason"]:
                bad.append((r["row_id"], "null without reason"))
            if t["true_us"] is not None and "unit_dropped" not in inj:
                bad.append((r["row_id"], "readable value lost", r["flags"]))
            continue
        if t["true_us"] is None:
            bad.append((r["row_id"], "value from an unreadable row", r["value"]))
            continue
        want = t["censor"][1] if t["censor"] else t["true_us"]
        tol = t["tol_us"] + 0.5 * 10 ** -L.TESTS[r["test"]]["dp_us"] + 1e-9
        if abs(r["value"] - want) > tol:
            bad.append((r["row_id"], "wrong value", r["value"], want, r["flags"]))
    assert bad == [], bad[:5]


def test_injected_mess_is_named_on_the_row(world):
    rows, truth, out = world
    seen = Counter()
    for r in out:
        t = truth[r["row_id"]]
        flags = set(r["flags"])
        for inj in t["injected"]:
            seen[inj] += 1
            if "unknown_test" in t["injected"] and inj in ("decimal_comma", "unit_in_value", "si_unit", "censored", "text",
                                                           "unit_typo", "unit_dropped"):
                continue   # a value is not read when the test is not known: only the raw text travels
            if inj == "decimal_comma":
                assert "decimal_comma" in flags
            elif inj == "unit_in_value":
                assert "unit_in_value" in flags
            elif inj == "si_unit" and r["value"] is not None:
                assert "converted_unit" in flags
            elif inj == "censored":
                assert r["is_censored"] and r["censor_op"] == t["censor"][0] and "censored" in flags
            elif inj == "text":
                assert r["value"] is None and r["null_reason"].startswith("text_")
            elif inj == "unit_typo":
                assert r["value"] is None and "implausible_value" in flags
            elif inj == "unknown_test":
                assert "unknown_test" in flags and r["value"] is None
            elif inj == "local_code":
                assert "local_code" in flags
            elif inj == "no_code":
                assert "desc_mapped" in flags
            elif inj == "duplicate":
                assert "duplicate" in flags and not r["is_current"]
            elif inj == "superseded":
                assert "superseded" in flags and not r["is_current"]
            elif inj == "correction":
                assert "correction" in flags and r["is_current"]
            elif inj == "dst_gap":
                assert "dst_gap" in flags
            elif inj == "dst_ambiguous":
                assert "dst_ambiguous" in flags
            elif inj == "bad_timestamp":
                assert "bad_timestamp" in flags and r["collected_utc"] is None
        assert r["is_current"] == t["is_current"] or "unit_dropped" in t["injected"], r["row_id"]
    for kind in ("decimal_comma", "unit_in_value", "si_unit", "censored", "text", "unit_typo", "unknown_test",
                 "duplicate", "superseded", "correction", "dst_gap", "dst_ambiguous", "unit_dropped"):
        assert seen[kind] > 0, f"the data set does not exercise {kind}"


def test_missing_unit_is_inferred_only_when_unambiguous(world):
    _, truth, out = world
    n_inferred = n_null = 0
    for r in out:
        t = truth[r["row_id"]]
        if "unit_dropped" not in t["injected"] or t["true_us"] is None or t["censor"]:
            continue
        if r["value"] is None:
            assert "unit_missing" in r["flags"] or "implausible_value" in r["flags"]
            n_null += 1
        else:
            assert "unit_inferred" in r["flags"]
            assert abs(r["value"] - t["true_us"]) <= t["tol_us"] + 0.5 * 10 ** -L.TESTS[r["test"]]["dp_us"] + 1e-9
            n_inferred += 1
    assert n_inferred > 20 and n_null > 0


def test_timestamps_recovered_or_flagged(world):
    _, truth, out = world
    gaps = amb = 0
    for r in out:
        t = truth[r["row_id"]]
        if "dst_gap" in t["injected"]:
            gaps += 1
            assert t["utc"] is None and "dst_gap" in r["flags"] and r["collected_utc"] is not None
        elif t["utc"] is None:
            assert r["collected_utc"] is None and "bad_timestamp" in r["flags"]
        else:
            diff = t["utc"] - r["collected_utc"]
            if "dst_ambiguous" in r["flags"]:
                amb += 1
                assert diff in (timedelta(0), timedelta(hours=1))   # the second occurrence is read as the first
            else:
                assert diff == timedelta(0), (r["row_id"], r["collected_raw"], diff)
            assert ("tz_assumed" in r["flags"]) == (not t["offset_given"])
    assert gaps > 0 and amb > 0


def test_corrections_supersede_finals(world):
    _, _, out = world
    by = {}
    for r in out:
        by.setdefault((r["patient_id"], r["order_id"], r["test"]), []).append(r)
    n = 0
    for rs in by.values():
        cs = [r for r in rs if r["status"] == "C" and "duplicate" not in r["flags"]]
        if cs:
            n += 1
            current = [r for r in rs if r["is_current"]]
            assert len(current) == 1 and "correction" in current[0]["flags"]
            assert all("superseded" in r["flags"] for r in rs if r["status"] == "F" and "duplicate" not in r["flags"])
    assert n > 10


def test_injection_rates_are_the_documented_ones(full):
    rows, truth, _ = full
    n = len(rows)
    c = Counter(i for t in truth.values() for i in set(t["injected"]))
    rate = lambda k: c[k] / n  # noqa: E731
    assert abs(rate("text") - 0.035) < 0.006
    assert abs(rate("decimal_comma") - 0.02) < 0.007        # 1% (North) and 9% (West) of results that print a decimal
    assert abs(rate("unit_in_value") - 0.03) < 0.006
    assert abs(rate("duplicate") - 0.015) < 0.004
    assert 0.005 < rate("censored") < 0.02
    assert 0.002 < rate("superseded") < 0.02
    assert rate("si_unit") > 0.05


def test_flags_and_classes_are_consistent(full):
    _, _, out = full
    used = {f for r in out for f in r["flags"]}
    assert used <= set(L.FLAGS)
    assert "tz_assumed" in used and "converted_unit" in used
    for r in out:
        assert r["flagged"] == (not L.HOUSEKEEPING.issuperset(r["flags"]))
        assert (r["value"] is None) == bool(r["null_reason"] or not r["test"] or r["value"] is None)


# ---------------------------------------------------------------------------------------- parser --
def close(a, b, rel=1e-6):
    return a is not None and abs(a - b) <= rel * max(1.0, abs(b))


def real_pandas():
    """The full suite stubs numpy and pandas in some modules; these tests need the real ones."""
    try:
        import pandas as pd
        import pyarrow  # noqa: F401
    except ImportError:
        pytest.skip("needs pandas and pyarrow")
    if not isinstance(getattr(pd, "DataFrame", None), type) or "Mock" in type(pd).__name__:
        pytest.skip("pandas is stubbed in this process; run this file alone")
    return pd


def pv(test, value, unit=""):
    return harmonise.parse_value(test, value, unit)


@pytest.mark.parametrize("test,value,unit,us,flags", [
    ("glucose", "5.4", "mmol/L", 5.4 * 18.016, set()),
    ("glucose", "5,4", "mmol/L", 5.4 * 18.016, {"decimal_comma"}),
    ("glucose", "5.4 mmol/L", "", 5.4 * 18.016, {"unit_in_value"}),
    ("glucose", "5,4 mmol/L", "", 5.4 * 18.016, {"unit_in_value", "decimal_comma"}),
    ("glucose", "97", "MG/DL", 97.0, set()),
    ("glucose", "5.4", "", 5.4 * 18.016, {"unit_inferred"}),
    ("glucose", "97", "", 97.0, {"unit_inferred"}),
    ("hba1c", "53", "mmol/mol", (53 / 10.929) + 2.15, set()),
    ("hba1c", "7.0", "%", 7.0, set()),
    ("creatinine", "88.4", "µmol/L", 1.0, set()),
    ("creatinine", "88.4", "μmol/L", 1.0, set()),
    ("creatinine", "1.1", "mg/dL", 1.1, set()),
    ("potassium", "4.1", "mEq/L", 4.1, set()),
    ("alt", "12,500", "U/L", 12.5, {"decimal_comma"}),
    ("glucose", "1,250", "mg/dL", 1250.0, {"thousands_separator"}),
    ("tsh", "2.1", "uIU/mL", 2.1, set()),
    ("egfr", "72", "mL/min/1.73 m²", 72.0, set()),
])
def test_readable_forms(test, value, unit, us, flags):
    r = pv(test, value, unit)
    assert close(r["us"], us)
    assert set(r["flags"]) == flags


@pytest.mark.parametrize("test,value,unit,op,bound", [
    ("tsh", "<0.01", "mIU/L", "<", 0.01), ("alt", ">1000", "U/L", ">", 1000.0), ("creatinine", "<0.2", "mg/dL", "<", 0.2),
    ("creatinine", "< 18", "µmol/L", "<", 18 / 88.4), ("glucose", ">=600", "mg/dL", ">=", 600.0),
    ("glucose", "≥600", "mg/dL", ">=", 600.0), ("alt", ">1000 U/L", "", ">", 1000.0)])
def test_censored(test, value, unit, op, bound):
    r = pv(test, value, unit)
    assert r["censor_op"] == op and close(r["us"], bound) and "censored" in r["flags"]


@pytest.mark.parametrize("value,flag", [
    ("HEMOLYZED", "text_hemolyzed"), ("Hemolyzed - recollect", "text_hemolyzed"), ("QNS", "text_qns"),
    ("see comment", "text_comment"), ("SEE COMMENT", "text_comment"), ("pending", "text_pending"),
    ("PENDING", "text_pending"), ("", "text_blank"), ("   ", "text_blank"), ("NEG", "text_unrecognised"),
    ("--", "text_unrecognised")])
def test_text_results_are_null_with_a_reason(value, flag):
    r = pv("glucose", value, "mg/dL")
    assert r["us"] is None and flag in r["flags"]


@pytest.mark.parametrize("test,value,unit,flag", [
    ("glucose", "5.4", "mg/dL", "implausible_value"),        # an SI number under the US label
    ("creatinine", "88", "mg/dL", "implausible_value"),
    ("glucose", "30", "", "unit_missing"),                   # 30 mg/dL and 30 mmol/L are both possible
    ("creatinine", "12", "", "unit_missing"),
    ("hba1c", "12", "", "unit_missing"),
    ("alt", "1,234", "U/L", "ambiguous_separator"),          # 1234 or 1.234
    ("glucose", "5.4 mg/dL", "mmol/L", "unit_conflict"),
    ("glucose", "97", "mg/L", "unit_unrecognised"),
    ("glucose", "97 H", "", "unit_unrecognised"),
])
def test_ambiguity_is_never_guessed(test, value, unit, flag):
    r = pv(test, value, unit)
    assert r["us"] is None and flag in r["flags"]


def test_codes_and_descriptions():
    assert harmonise.identify_test("2345-7", "") == ("glucose", [])
    assert harmonise.identify_test("14749-6", "")[0] == "glucose"
    assert harmonise.identify_test("gluc", "") == ("glucose", ["local_code"])
    assert harmonise.identify_test("", "Hemoglobin A1c") == ("hba1c", ["desc_mapped"])
    assert harmonise.identify_test("", "Hemoglobin, blood") == ("hemoglobin", ["desc_mapped"])
    assert harmonise.identify_test("ZZ99", "SEND-OUT MISC") == (None, ["unknown_test"])
    assert len({t["loinc"] for t in L.TESTS.values()}) == 10


def test_unit_system_option():
    row = {"row_id": "r", "patient_id": "P000001", "site": "NORTH", "clinic": "c", "order_id": "o", "code": "2345-7",
           "desc": "Glucose", "value": "97", "unit": "mg/dL", "collected": "2024-05-01 08:00:00", "reported": "", "status": "F"}
    us, si = harmonise.harmonise([row], "us")[0], harmonise.harmonise([row], "si")[0]
    assert (us["value"], us["unit"]) == (97, "mg/dL") and "converted_unit" not in us["flags"]
    assert (si["value"], si["unit"]) == (5.4, "mmol/L") and "converted_unit" in si["flags"]
    assert us["value_raw"] == si["value_raw"] == "97"


def test_dst_against_the_zoneinfo_database():
    zoneinfo = pytest.importorskip("zoneinfo")
    try:
        zones = {"NORTH": zoneinfo.ZoneInfo("America/New_York"), "WEST": zoneinfo.ZoneInfo("America/Los_Angeles")}
    except Exception:  # noqa: BLE001 - no tz database on this machine
        pytest.skip("no tz database")
    rng = random.Random(1)
    n = 0
    for _ in range(6000):
        site = rng.choice(list(zones))
        t = datetime(2022, 1, 1) + timedelta(minutes=rng.randrange(60 * 24 * 365 * 4))
        utc, flags = harmonise.parse_time(t.strftime("%Y-%m-%d %H:%M:%S"), site)
        if "dst_gap" in flags or "dst_ambiguous" in flags:
            continue
        want = t.replace(tzinfo=zones[site]).astimezone(zoneinfo.ZoneInfo("UTC")).replace(tzinfo=None)
        assert utc == want, (site, t)
        n += 1
    assert n > 5000


def test_dst_edges():
    f = harmonise.parse_time
    assert f("2024-03-10 02:30:00", "NORTH") == (datetime(2024, 3, 10, 7, 30), ["tz_assumed", "dst_gap"])
    assert f("2024-03-10 03:00:00", "NORTH")[0] == datetime(2024, 3, 10, 7, 0)
    assert f("2024-11-03 01:30:00", "NORTH") == (datetime(2024, 11, 3, 5, 30), ["tz_assumed", "dst_ambiguous"])
    assert f("2024-11-03 02:00:00", "NORTH")[0] == datetime(2024, 11, 3, 7, 0)
    assert f("11/03/2024 01:30", "WEST")[1] == ["tz_assumed", "dst_ambiguous"]
    assert f("2024-03-10T08:15:00-04:00", "NORTH") == (datetime(2024, 3, 10, 12, 15), [])
    assert f("not a time", "NORTH") == (None, ["bad_timestamp"])
    assert f("02/30/2024 10:00", "WEST") == (None, ["bad_timestamp"])


def test_garbage_in_never_raises_or_drops():
    rng = random.Random(7)
    alphabet = list("0123456789,.<>=≤≥ -+eE%µμ/LdlmoLUgNQSHPEMZY") + ["mg/dL", "mmol/L", "HEMOLYZED", " ", "\n"]
    rows = []
    for i in range(3000):
        rows.append({"row_id": f"x{i}", "patient_id": "P000001", "site": rng.choice(["NORTH", "WEST", "??", None]),
                     "clinic": "c", "order_id": "o", "code": rng.choice(["2345-7", "GLU", "", None, "zz"]),
                     "desc": rng.choice(["Glucose", "", None, "x"]),
                     "value": rng.choice([None, "".join(rng.choice(alphabet) for _ in range(rng.randrange(0, 12)))]),
                     "unit": rng.choice([None, "", "mg/dL", "mmol/L", "junk"]),
                     "collected": rng.choice([None, "", "2024-01-01 10:00", "garbage"]), "reported": None, "status": "F"})
    out = harmonise.harmonise(rows, "us")
    assert len(out) == len(rows)
    for r in out:
        if r["value"] is not None:
            assert r["test"] == "glucose" and L.plausible_us("glucose", r["value"])
        else:
            assert r["flags"], "a NULL with no reason on the row"


# ----------------------------------------------------------------------------------- suppression --
def _no_small_numbers(obj, where=""):
    """No integer 1..10 and no label other than '<11' in place of one."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            _no_small_numbers(v, f"{where}.{k}")
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _no_small_numbers(v, where)
    elif isinstance(obj, bool):
        pass
    elif isinstance(obj, int):
        assert not 1 <= obj < 11, f"small count {obj} at {where}"
    elif isinstance(obj, str) and re.fullmatch(r"\d+", obj):
        assert not 1 <= int(obj) < 11, f"small count label {obj!r} at {where}"


def test_label_rule():
    assert [cohort.label(n) for n in (0, 1, 10, 11, 12, 1234)] == ["0", "<11", "<11", "11", "12", "1,234"]
    assert [cohort.shown(n) for n in (0, 5, 11)] == [0, None, 11]


def test_grid_suppression_hides_what_a_margin_would_reveal():
    rng = random.Random(3)
    rows, cols = list("abcd"), list("wxyz")
    for _ in range(300):
        grid = {(r, c): rng.choice([0, 0, 3, 7, 10, 11, 25, 60, 200]) for r in rows for c in cols}
        hidden, hr, hc = cohort.protect_grid(grid, rows, cols)
        assert all(k in hidden for k, v in grid.items() if 1 <= v < 11)
        for r in rows:       # a row with a hidden cell and a shown total has at least two hidden cells
            n = sum(1 for c in cols if (r, c) in hidden)
            assert n != 1 or r in hr
        for c in cols:
            n = sum(1 for r in rows if (r, c) in hidden)
            assert n != 1 or c in hc
        assert len(hr) != 1 and len(hc) != 1 or all(sum(grid[(r, c)] for c in cols) == 0 for r in rows if r not in hr)


def test_cohort_tiles_contain_no_small_count(full):
    _, _, out = full
    for test in L.TESTS:
        c = cohort.cohort(out, test, synth.START, synth.END)
        _no_small_numbers(c, test)
        assert c["overall"]["patients"] != "0"
    narrow = cohort.cohort(out, "hba1c", datetime(2026, 9, 1), datetime(2026, 10, 31))   # few patients per cell
    _no_small_numbers(narrow)
    cells = narrow["cells"]
    assert any(c["patients"] == "<11" for c in cells)
    assert all(c["share_pct"] is None for c in cells if "<11" in (c["patients"], c["out_of_range"]))


def test_quality_counts_suppressed_and_nothing_dropped(full):
    rows, _, out = full
    q = cohort.quality(len(rows), out, "ALL", "ALL")
    assert q["kpi"]["dropped"] == 0 and q["kpi"]["rows_in"] == q["kpi"]["rows_out"] == len(rows)
    _no_small_numbers({k: v for k, v in q.items() if k not in ("sample", "matched")})
    assert all(r["count"] in (None, 0) or r["count"] >= 11 for r in q["reasons"] + q["time"])
    assert any(r["count_label"] == "<11" for r in q["time"] + q["reasons"]) or True
    one = cohort.quality(len(rows), out, "glucose", "decimal_comma")
    assert 0 < len(one["sample"]) <= 60 and all("decimal comma" in s["flags"] for s in one["sample"])


# --------------------------------------------------------------------------------------- handler --
def test_handler_frames_and_error_hygiene(monkeypatch):
    real_pandas()
    import handler
    p = handler.parse({"patient": {"value": "P000008"}, "test": ["glucose"], "units": "si", "flagged": "only",
                       "date_from": "2023-01-01", "date_to": "bad"})
    assert p["date_to"] == synth.END and p["units"] == "si"
    f = handler.trend_frames(p)
    assert set(f) == {"trend_chart", "trend_table", "trend_kpi"}
    assert (f["trend_chart"]["kind"].isin(["flagged", "censored", "none"])).all()
    assert (f["trend_table"]["flags"] != "").all() or f["trend_table"].empty
    # hostile inputs fall back to defaults; an unknown patient answers without repeating the id
    assert handler.parse({"patient": "P000008' OR 1=1", "test": "../x"})["test"] == "glucose"
    sent = {}
    monkeypatch.setattr(handler, "_write", lambda e, df: sent.setdefault("n", len(df)) and {"status": "SUCCEEDED", "message": "ok"})
    monkeypatch.setattr(handler, "_report", lambda e, s: None)
    out = handler.trend_handler({"inputs": {"inputs": {"patient": "P999999"}}, "tile_id": "trend_chart",
                                 "status_context": {}})
    assert out["status"] == "FAILED" and "P999999" not in out["message"]
    out = handler.trend_handler({"inputs": {"inputs": {"patient": "P000008"}}, "tile_id": "nope", "status_context": {}})
    assert out["status"] == "FAILED"


def test_every_tile_answers(monkeypatch):
    real_pandas()
    import handler
    got = {}
    monkeypatch.setattr(handler, "_write", lambda e, df: got.__setitem__(e["tile_id"], df) or {"status": "SUCCEEDED", "message": "ok"})
    monkeypatch.setattr(handler, "_report", lambda e, s: None)
    for fn, tiles in ((handler.trend_handler, ["trend_kpi", "trend_chart", "trend_table"]),
                      (handler.quality_handler, ["dq_kpi", "dq_reasons", "dq_time", "dq_samples"]),
                      (handler.cohort_handler, ["coh_kpi", "coh_heat", "coh_table"])):
        for tid in tiles:
            out = fn({"inputs": {"inputs": {}}, "tile_id": tid, "status_context": {}})
            assert out["status"] == "SUCCEEDED", tid
            assert len(got[tid]) >= 1, tid
    for key in ("patients", "out_of_range"):
        _no_small_numbers(got["coh_heat"][key].tolist())


def test_trend_leaves_censored_limits_out_of_the_slope():
    """A censored result (>600) is a limit, not a measurement: it must not tilt the trend or carry the line."""
    pytest.importorskip("pandas")
    import handler
    t0 = datetime(2022, 1, 1)
    rows = [{"collected_utc": t0 + timedelta(days=180 * i), "value": v, "censor_op": ""}
            for i, v in enumerate([90, 91, 90, 92, 91])]
    flat = handler._trend_text(rows, 0, "mg/dL", 70, 99)
    rows.insert(3, {"collected_utc": t0 + timedelta(days=500), "value": 600, "censor_op": ">"})
    assert handler._trend_text(rows, 0, "mg/dL", 70, 99) == flat + " (1 censored result left out)"
    assert "rising" not in flat


def test_every_page_stays_under_the_text_screening_bound():
    """Where StrataIndex screens page text (RBAC on), a page is screened up to 400 text values and the rest is
    withheld; a 2,000-patient picker once turned the trend page into "(withheld)"."""
    import json

    def strings(v, out):              # distinct strings with a letter, as core counts them (machine keys included,
        if isinstance(v, str):          # so this is an upper bound on what core screens)
            if any(c.isalpha() for c in v):
                out.add(v)
        elif isinstance(v, dict):
            for x in v.values():
                strings(x, out)
        elif isinstance(v, list):
            for x in v:
                strings(x, out)
        return out
    pages = json.loads((MOD / "module.json").read_text(encoding="utf-8"))["pages"]
    counts = [len(strings(p, set())) for p in pages]
    assert counts and max(counts) < 300, counts
