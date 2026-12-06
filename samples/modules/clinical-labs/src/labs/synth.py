"""Clinical Labs: a seeded, deterministic generator of messy lab feeds. ALL DATA IS SYNTHETIC.

Patients exist only as generated ids (P000123) with an age band, sex, department and clinic: no names, no
addresses, no dates of birth. `gen_patient(i)` yields one patient's raw rows (as an interface would deliver
them: strings) plus the ground truth of every row, so a test can check that the harmoniser recovered
what was injected. `gen_all()` yields every patient. Same seed, same bytes.
"""
from __future__ import annotations

import math
import random
from functools import lru_cache
from datetime import date, datetime, timedelta

import labdefs as L

SEED = 20261205
N_PATIENTS = 2000
START = datetime(2021, 11, 1)
END = datetime(2026, 10, 31)
YEARS = 5.0

PATIENT_NUMS = sorted(random.Random(SEED).sample(range(1, 6000), N_PATIENTS))
PATIENT_IDS = [f"P{n:06d}" for n in PATIENT_NUMS]
INDEX_OF = {pid: i for i, pid in enumerate(PATIENT_IDS)}

DEPARTMENTS = ["Primary Care", "Endocrinology", "Nephrology", "Cardiology", "Oncology", "Emergency"]
DEPT_W = [0.35, 0.12, 0.10, 0.17, 0.10, 0.16]
DEPT_VISITS = {"Primary Care": 1.0, "Endocrinology": 1.65, "Nephrology": 1.65, "Cardiology": 1.2, "Oncology": 1.4,
               "Emergency": 0.7}   # visits a year
CLINICS = {"NORTH": ["Harbor Clinic", "Maple Street Clinic"], "WEST": ["Canyon Clinic", "Lakeview Clinic"]}
AGE_BANDS = ["18-39", "40-49", "50-59", "60-69", "70+"]

# Injected mess, as a share of results (or of rows). Ground truth keeps what was injected.
RATES = {
    "local_code": 0.30, "no_code": 0.06, "unknown_test": 0.006,
    "si_unit": {"NORTH": 0.07, "WEST": 0.50},   # for tests that have an SI unit that differs
    "decimal_comma": {"NORTH": 0.01, "WEST": 0.09},
    "unit_in_value": 0.03, "unit_dropped": 0.025, "unit_typo": 0.004,
    "text": 0.035,                                # hemolyzed 1.5, qns .8, see comment .7, pending .5
    "censored": 0.015, "correction": 0.012, "duplicate": 0.015,
    "tz_offset_given": 0.03, "bad_timestamp": 0.003,
}
TEXT_RESULTS = [("HEMOLYZED", ["HEMOLYZED", "Hemolyzed", "hemolyzed - recollect", "HEMOLYSED"]),
                ("QNS", ["QNS", "QNS - insufficient sample", "Quantity not sufficient"]),
                ("COMMENT", ["see comment", "SEE COMMENT", "See Comment"]),
                ("PENDING", ["pending", "PENDING", "Pending"])]
TEXT_SHARES = [0.015, 0.008, 0.007, 0.005]
TEXT_FLAG = {"HEMOLYZED": "text_hemolyzed", "QNS": "text_qns", "COMMENT": "text_comment", "PENDING": "text_pending"}

UNIT_SPELLINGS = {"mg/dl": ["mg/dL", "mg/dL", "mg/dl", "MG/DL"], "mmol/l": ["mmol/L", "mmol/L", "mmol/l", "MMOL/L"],
                  "umol/l": ["µmol/L", "umol/L", "μmol/L", "UMOL/L"], "%": ["%", "%", "% "],
                  "mmol/mol": ["mmol/mol"], "g/dl": ["g/dL", "g/dl", "G/DL"], "g/l": ["g/L"],
                  "u/l": ["U/L", "U/L", "IU/L", "u/l"], "miu/l": ["mIU/L", "mIU/L", "uIU/mL", "mU/L"],
                  "ml/min/1.73m2": ["mL/min/1.73 m2", "mL/min/1.73m²", "mL/min/1.73m2"]}
DESCS = {"glucose": ["Glucose", "GLUCOSE, SERUM", "Glucose, plasma"], "hba1c": ["Hemoglobin A1c", "HbA1c", "HGB A1C"],
         "creatinine": ["Creatinine", "CREATININE, SERUM", "Creatinine, plasma"],
         "egfr": ["eGFR", "Estimated GFR", "GFR, estimated"], "potassium": ["Potassium", "POTASSIUM, SERUM"],
         "sodium": ["Sodium", "SODIUM, SERUM"], "hemoglobin": ["Hemoglobin", "HEMOGLOBIN", "Hemoglobin, blood"],
         "ldl": ["LDL cholesterol", "LDL-C", "LDL CHOLESTEROL, CALC"], "tsh": ["TSH", "Thyrotropin", "TSH, 3rd gen"],
         "alt": ["ALT", "Alanine aminotransferase", "ALT (SGPT)"]}
# per-visit probability of each test (BMP group = glucose, creatinine, eGFR, potassium, sodium)
PANEL = {"bmp": 0.88, "hemoglobin": 0.45, "ldl": 0.33, "tsh": 0.27, "alt": 0.40, "hba1c": 0.30}


# -------------------------------------------------------------------------------------------- time --
@lru_cache(maxsize=None)
def _nth_sunday(year: int, month: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))


@lru_cache(maxsize=None)
def _dst_window_utc(year: int, std: int) -> tuple[datetime, datetime]:
    """(start, end) of daylight time as UTC instants, from the transition instants themselves."""
    s = datetime.combine(_nth_sunday(year, 3, 2), datetime.min.time()) + timedelta(hours=2 - std)
    e = datetime.combine(_nth_sunday(year, 11, 1), datetime.min.time()) + timedelta(hours=2 - (std + 1))
    return s, e


def utc_to_wall(u: datetime, std: int) -> tuple[datetime, int]:
    s, e = _dst_window_utc(u.year, std)
    off = std + (1 if s <= u < e else 0)
    return u + timedelta(hours=off), off


def wall_to_utc(w: datetime, std: int, second: bool = False) -> datetime | None:
    """The instant a wall clock reading means, or None if the reading never happens (clocks forward).
    For a reading that happens twice, `second` picks the later instant."""
    cands = []
    for off in (std + 1, std):
        u = w - timedelta(hours=off)
        if utc_to_wall(u, std)[0] == w:
            cands.append(u)
    if not cands:
        return None
    cands.sort()
    return cands[-1] if second else cands[0]


def _fmt_wall(w: datetime, site: str) -> str:
    return w.strftime("%Y-%m-%d %H:%M:%S") if site == "NORTH" else w.strftime("%m/%d/%Y %H:%M")


# ---------------------------------------------------------------------------------------- patients --
def _ckd_epi_2021(creat: float, age: float, female: bool) -> float:
    k, a = (0.7, -0.241) if female else (0.9, -0.302)
    r = creat / k
    return 142 * min(r, 1) ** a * max(r, 1) ** -1.200 * 0.9938 ** age * (1.012 if female else 1.0)


_SLOPE = {"glucose": 9.0, "creatinine": 0.12, "potassium": 0.20, "sodium": -1.1, "hemoglobin": -0.6, "ldl": 11.0,
          "tsh": 1.0, "alt": 10.0}
_TRENDABLE = list(_SLOPE)


def patient_profile(i: int) -> dict:
    rng = random.Random(f"{SEED}:profile:{i}")
    dept = rng.choices(DEPARTMENTS, DEPT_W)[0]
    site = rng.choice(["NORTH", "WEST"])
    age = int(min(89, max(18, rng.gauss(54, 17))))
    band = "18-39" if age < 40 else "70+" if age >= 70 else f"{age // 10 * 10}-{age // 10 * 10 + 9}"
    female = rng.random() < 0.52
    dm = rng.random() < (0.6 if dept == "Endocrinology" else 0.13)
    ckd = rng.random() < (0.55 if dept == "Nephrology" else 0.05)
    statin = rng.random() < 0.2
    base = {
        "glucose": rng.gauss(150, 32) if dm else rng.gauss(91, 7),
        "creatinine": (rng.gauss(1.7, 0.4) if ckd else rng.gauss(0.8 if female else 1.0, 0.1)) + 0.003 * (age - 50),
        "potassium": rng.gauss(4.2, 0.3) + (0.35 if ckd else 0), "sodium": rng.gauss(140, 1.8),
        "hemoglobin": rng.gauss(13.2 if female else 14.8, 0.9) - (1.4 if ckd else 0),
        "ldl": rng.gauss(115, 26) - (35 if statin else 0), "tsh": math.exp(rng.gauss(math.log(1.8), 0.45)),
        "alt": math.exp(rng.gauss(math.log(24), 0.4)),
    }
    slope = {}
    if rng.random() < 0.30:   # trending out of range: crosses the limit between year 1.5 and 4
        for test in rng.sample(_TRENDABLE, rng.choice([1, 1, 2])):
            s = _SLOPE[test] * (1.5 if (test == "glucose" and dm) else 1) * rng.uniform(0.8, 1.3)
            lo, hi = L.TESTS[test]["ref_us"]
            cross = rng.uniform(1.5, 4.0)
            slope[test] = s
            base[test] = (hi if s > 0 else lo) - s * cross
    clinic = rng.choice(CLINICS[site])
    return {"i": i, "patient_id": PATIENT_IDS[i], "sex": "F" if female else "M", "age": age, "age_band": band,
            "department": dept, "site": site, "clinic": clinic, "dm": dm, "ckd": ckd, "base": base, "slope": slope}


def _visit_values(p: dict, rng: random.Random, t: float, tests: list[str]) -> dict:
    """True US-unit values at t years from the start, for the tests this visit measured."""
    lat = {k: p["base"][k] + p["slope"].get(k, 0.0) * t for k in p["base"]}
    out = {}
    creat = max(0.3, lat["creatinine"] * (1 + rng.gauss(0, 0.06)))
    for test in tests:
        if test == "glucose":
            out[test] = max(40.0, lat["glucose"] * (1 + rng.gauss(0, 0.07)))
        elif test == "hba1c":
            out[test] = max(3.8, (lat["glucose"] + 46.7) / 28.7 + rng.gauss(0, 0.15))
        elif test == "creatinine":
            out[test] = creat
        elif test == "egfr":
            out[test] = _ckd_epi_2021(creat, p["age"] + t, p["sex"] == "F")
        elif test == "potassium":
            out[test] = max(2.2, lat["potassium"] + rng.gauss(0, 0.3))
        elif test == "sodium":
            out[test] = lat["sodium"] + rng.gauss(0, 1.6)
        elif test == "hemoglobin":
            out[test] = max(5.0, lat["hemoglobin"] + rng.gauss(0, 0.6))
        elif test == "ldl":
            out[test] = max(15.0, lat["ldl"] * (1 + rng.gauss(0, 0.1)))
        elif test == "tsh":
            out[test] = lat["tsh"] * math.exp(rng.gauss(0, 0.25)) if lat["tsh"] > 0 else 0.5
        elif test == "alt":
            out[test] = max(6.0, lat["alt"] * math.exp(rng.gauss(0, 0.2)))
    return out


# ------------------------------------------------------------------------------------------ render --
def _src_unit_choice(rng, p, test) -> str:
    t = L.TESTS[test]
    if t["si_key"] != t["us_key"] and rng.random() < RATES["si_unit"][p["site"]]:
        return t["si_key"]
    return t["us_key"]


def _code_for(rng, test: str, unit_key: str) -> tuple[str, bool]:
    """(raw code, is_local)."""
    t = L.TESTS[test]
    r = rng.random()
    if r < RATES["no_code"]:
        return "", False
    if r < RATES["no_code"] + RATES["local_code"]:
        return rng.choice(t["local"]), True
    if unit_key == t["si_key"] and t["loinc_alt"] and test in ("glucose", "creatinine") and rng.random() < 0.8:
        return t["loinc_alt"][0], False
    pool = [t["loinc"], *t["loinc_alt"]] if test in ("egfr", "ldl", "hba1c") else [t["loinc"]]
    return rng.choice(pool), False


def _fmt(x: float, dpl: int) -> str:
    return f"{x:.{dpl}f}"


def _render(rng, p, test, v_us, site, censor=None, force_text=None, unit_key=None) -> dict:
    """Raw value and unit for one result, plus what was injected. `censor` is ("<"|">", limit in US units)."""
    t = L.TESTS[test]
    meta = {"injected": [], "true_us": v_us, "tol_us": 0.0, "censor": None, "null_flag": None}
    if force_text:
        label, spellings = force_text
        meta.update(injected=["text"], true_us=None, null_flag=TEXT_FLAG[label])
        unit = rng.choice(UNIT_SPELLINGS[t["us_key"]]) if rng.random() < 0.3 else ""
        return {"value": rng.choice(spellings), "unit": unit, "unit_key": t["us_key"], "meta": meta}
    uk = unit_key or _src_unit_choice(rng, p, test)
    dpl = t["dp_si"] if uk == t["si_key"] and t["si_key"] != t["us_key"] else t["dp_us"]
    from_us = t["units"][uk][1]
    to_us = t["units"][uk][0]
    if censor:
        op, limit = censor
        printed = round(from_us(limit), dpl)
        txt = f"{op}{_fmt(printed, dpl)}"
        meta["censor"] = (op, limit)
        meta["injected"].append("censored")
        meta["true_us"] = limit
        v_print = printed
    else:
        v_print = round(from_us(v_us), dpl)
        txt = _fmt(v_print, dpl)
    half = 0.5 * 10 ** -dpl
    meta["tol_us"] = abs(to_us(v_print + half) - to_us(v_print - half)) / 2 + 1e-9
    if censor:
        meta["tol_us"] = max(meta["tol_us"], abs(censor[1] - to_us(v_print)) + 1e-9)
    elif meta["tol_us"] < 1e-6:
        meta["tol_us"] = 1e-6
    if dpl > 0 and rng.random() < RATES["decimal_comma"][site]:
        txt = txt.replace(".", ",")
        meta["injected"].append("decimal_comma")
    spelled = rng.choice(UNIT_SPELLINGS[uk])
    if uk == "mmol/l" and test in ("potassium", "sodium") and rng.random() < 0.15:
        spelled = "mEq/L"
    unit_field = spelled
    r = rng.random()
    if r < RATES["unit_in_value"]:
        txt = f"{txt} {spelled}"
        unit_field = spelled if rng.random() < 0.3 else ""
        meta["injected"].append("unit_in_value")
    elif r < RATES["unit_in_value"] + RATES["unit_dropped"]:
        unit_field = ""
        meta["injected"].append("unit_dropped")
    elif (r < RATES["unit_in_value"] + RATES["unit_dropped"] + RATES["unit_typo"] and not censor
          and uk == t["si_key"] and t["si_key"] != t["us_key"] and test in ("glucose", "creatinine", "hba1c")
          and not L.plausible_us(test, v_print)):
        unit_field = rng.choice(UNIT_SPELLINGS[t["us_key"]])   # SI number under the US unit label
        meta.update(injected=[*meta["injected"], "unit_typo"], true_us=None, null_flag="implausible_value")
    if uk != t["us_key"]:
        meta["injected"].append("si_unit")
    return {"value": txt, "unit": unit_field, "unit_key": uk, "meta": meta}


# --------------------------------------------------------------------------------------- generation --
def _poisson(rng, lam: float) -> int:
    limit, k, prod = math.exp(-lam), 0, rng.random()
    while prod > limit:
        k += 1
        prod *= rng.random()
    return k


def _visit_times(rng, p: dict) -> list[datetime]:
    """True UTC instants of this patient's visits."""
    std = L.SITES[p["site"]][1]
    n = _poisson(rng, DEPT_VISITS[p["department"]] * YEARS)
    out = []
    for _ in range(n):
        day = START + timedelta(days=rng.randrange(int((END - START).days) + 1))
        if p["department"] != "Emergency":
            while day.weekday() >= 5:
                day += timedelta(days=1)
            hour = rng.choice([7, 8, 8, 9, 9, 10, 11, 13, 14, 15, 16])
        else:
            hour = rng.randrange(24)
        wall = day.replace(hour=hour, minute=rng.randrange(60), second=rng.randrange(60) if p["site"] == "NORTH" else 0)
        u = wall_to_utc(wall, std, second=rng.random() < 0.5)
        if u is not None and u <= datetime(2026, 10, 31, 23, 0):
            out.append(u)
    return sorted(out)


def _dst_visits(rng, p: dict) -> list[tuple[datetime | None, datetime]]:
    """Emergency visits near the clock changes: (true UTC or None if the wall time never happens, wall time)."""
    if p["department"] != "Emergency" or rng.random() > 0.55:
        return []
    std = L.SITES[p["site"]][1]
    out = []
    changes = [(_nth_sunday(y, 3, 2), "spring") for y in range(2022, 2027)] + \
              [(_nth_sunday(y, 11, 1), "fall") for y in range(2021, 2026)]
    for d, _kind in rng.sample(changes, 3):
        wall = datetime.combine(d, datetime.min.time()) + timedelta(hours=rng.choice([0, 1, 1, 1, 2, 2, 2, 3]),
                                                                    minutes=rng.randrange(60))
        out.append((wall_to_utc(wall, std, second=rng.random() < 0.5), wall))
    return out


def gen_patient(i: int) -> tuple[list[dict], dict]:
    """(raw rows, truth by row_id) for patient i. Rows are in report order."""
    p = patient_profile(i)
    rng = random.Random(f"{SEED}:rows:{i}")
    std = L.SITES[p["site"]][1]
    visits = [(u, None) for u in _visit_times(rng, p)] + [(u, w) for u, w in _dst_visits(rng, p)]
    rows: list[tuple[datetime, int, dict, dict]] = []
    seq = [0]

    def emit(raw: dict, truth: dict, reported_utc: datetime):
        seq[0] += 1
        rows.append((reported_utc, seq[0], raw, truth))

    for k, (u, wall_forced) in enumerate(visits):
        t_years = ((u or wall_to_utc(wall_forced, std) or START) - START).total_seconds() / (365.25 * 86400)
        t_years = max(0.0, min(YEARS, t_years)) if wall_forced is None else max(0.0, min(YEARS, t_years or 0))
        tests = []
        if wall_forced is not None or rng.random() < PANEL["bmp"]:
            tests += ["glucose", "creatinine", "egfr", "potassium", "sodium"]
        for tkey in ("hemoglobin", "ldl", "tsh", "alt"):
            if wall_forced is None and rng.random() < PANEL[tkey]:
                tests.append(tkey)
        if wall_forced is None and rng.random() < (0.8 if p["dm"] else PANEL["hba1c"]):
            tests.append("hba1c")
        if not tests:
            continue
        values = _visit_values(p, rng, t_years, tests)
        order_id = f"ORD{PATIENT_NUMS[i]:05d}{k:03d}"
        for test in tests:
            v = values[test]
            gap = u is None
            site = p["site"]
            wall = wall_forced if wall_forced is not None else utc_to_wall(u, std)[0]
            truth_utc = None if gap else u
            offset_given = (not gap) and rng.random() < RATES["tz_offset_given"]
            if offset_given:
                off = utc_to_wall(u, std)[1]
                sign = "-" if off < 0 else "+"
                collected = wall.strftime("%Y-%m-%dT%H:%M:%S") + f"{sign}{abs(off):02d}:00"
            elif (not gap) and rng.random() < RATES["bad_timestamp"]:
                collected, truth_utc = rng.choice(["", "00/00/0000 00:00", "unknown"]), None
            else:
                collected = _fmt_wall(wall, site)
            rep_utc = (u or wall_to_utc(wall + timedelta(hours=1), std) or START) + timedelta(hours=rng.uniform(3, 30))
            reported = _fmt_wall(utc_to_wall(rep_utc, std)[0], site)
            # what kind of row is this?
            unknown = rng.random() < RATES["unknown_test"]
            text = None
            r = rng.random()
            acc = 0.0
            for (label, spell), share in zip(TEXT_RESULTS, TEXT_SHARES):
                acc += share
                if r < acc:
                    text = (label, spell)
                    break
            lims = L.TESTS[test]["limits"]
            censor = None
            if not text and not unknown and any(lims) and rng.random() < RATES["censored"]:
                use_low = lims[0] is not None and (lims[1] is None or rng.random() < 0.5)
                censor = ("<", lims[0]) if use_low else (">", lims[1])
            unit_key = None
            rendered = _render(rng, p, test, v, site, censor=censor, force_text=text)
            meta = rendered["meta"]
            code, local = _code_for(rng, test, rendered["unit_key"])
            desc = rng.choice(DESCS[test])
            true_test = test
            if unknown:
                code, desc, true_test = "ZZ99", "SEND-OUT MISC", None
                meta = {**meta, "true_us": None, "null_flag": "unknown_test",
                        "injected": [*meta["injected"], "unknown_test"]}
            if not unknown:
                if code == "":
                    meta["injected"].append("no_code")
                elif local:
                    meta["injected"].append("local_code")
            if collected == "" or collected in ("00/00/0000 00:00", "unknown"):
                meta["injected"].append("bad_timestamp")
            if gap:
                meta["injected"].append("dst_gap")
            elif u is not None and offset_given is False and truth_utc is not None:
                s_, e_ = _dst_window_utc(u.year, std)
                if e_ <= u < e_ + timedelta(hours=1):
                    meta["injected"].append("dst_ambiguous")
            raw = {"patient_id": p["patient_id"], "site": site, "clinic": p["clinic"], "order_id": order_id,
                   "code": code, "desc": desc, "value": rendered["value"], "unit": rendered["unit"],
                   "collected": collected, "reported": reported, "status": "F"}
            truth = {"test": true_test, "true_us": meta["true_us"], "tol_us": meta["tol_us"],
                     "censor": meta["censor"], "null_flag": meta["null_flag"], "utc": truth_utc,
                     "injected": meta["injected"], "is_current": True, "superseded": False,
                     "duplicate": False, "correction": False, "offset_given": offset_given}
            usable = (not text) and (not unknown) and (not censor) and meta["null_flag"] is None and not gap
            if usable and rng.random() < RATES["correction"]:
                sign = rng.choice([-1, 1])
                wrong = v * (1 + sign * rng.uniform(0.06, 0.2))
                wrong_r = _render(rng, p, test, wrong, site, unit_key=rendered["unit_key"])
                wrong_r["meta"]["injected"] = [x for x in wrong_r["meta"]["injected"] if x in ("decimal_comma",)]
                raw_f = {**raw, "value": wrong_r["value"], "unit": rendered["unit"] if "unit_in_value" not in meta["injected"]
                         else wrong_r["unit"]}
                if "unit_in_value" in meta["injected"] or "unit_dropped" in meta["injected"]:
                    raw_f["value"] = wrong_r["value"].split(" ")[0]
                    raw_f["unit"] = rendered["unit"] or rng.choice(UNIT_SPELLINGS[rendered["unit_key"]])
                tf = {**truth, "true_us": wrong, "tol_us": wrong_r["meta"]["tol_us"], "is_current": False,
                      "superseded": True, "injected": ["superseded", *wrong_r["meta"]["injected"]]}
                emit(raw_f, tf, rep_utc)
                rep2 = rep_utc + timedelta(hours=rng.uniform(20, 70))
                raw_c = {**raw, "status": "C", "reported": _fmt_wall(utc_to_wall(rep2, std)[0], site)}
                tc = {**truth, "correction": True, "injected": [*truth["injected"], "correction"]}
                emit(raw_c, tc, rep2)
                continue
            emit(raw, truth, rep_utc)
            if rng.random() < RATES["duplicate"]:
                emit(dict(raw), {**truth, "is_current": False, "duplicate": True,
                                 "injected": [*truth["injected"], "duplicate"]}, rep_utc)
    rows.sort(key=lambda r: (r[0], r[1]))
    out_rows, truths = [], {}
    for n, (_, _, raw, truth) in enumerate(rows):
        rid = f"R{i:04d}{n:05d}"
        out_rows.append({"row_id": rid, **raw})
        truths[rid] = truth
    return out_rows, truths


def gen_all(limit: int | None = None) -> tuple[list[dict], dict]:
    rows, truth = [], {}
    for i in range(limit or N_PATIENTS):
        r, t = gen_patient(i)
        rows += r
        truth.update(t)
    return rows, truth
