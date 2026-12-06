"""Clinical Labs: what the ten tests are, shared by the generator and the harmoniser. All data is synthetic.

Every test has a canonical US-conventional unit and an SI unit. `units` maps each normalised unit spelling to
the pair (to_us, from_us) that converts to and from the US unit. LOINC codes were checked against the
NLM Clinical Tables LOINC search (clinicaltables.nlm.nih.gov); see README.md.
"""
from __future__ import annotations

import re
from functools import lru_cache

HB_A1C_SLOPE = 10.929   # IFCC mmol/mol = (NGSP % - 2.15) x 10.929
GLU_MGDL_PER_MMOL = 18.016
CREAT_UMOL_PER_MGDL = 88.4
LDL_MGDL_PER_MMOL = 38.67


def _lin(k):
    return (lambda x: x * k, lambda x: x / k)


_ID = (lambda x: x, lambda x: x)

TESTS: dict[str, dict] = {
    "glucose": dict(
        name="Glucose", loinc="2345-7", loinc_alt=["14749-6"], local=["GLU", "GLUC"], words=["GLUCOSE"],
        us="mg/dL", si="mmol/L", ref_us=(70.0, 99.0), plaus_us=(20.0, 1500.0), dp_us=0, dp_si=1,
        limits=(None, 600.0), units={"mg/dl": (lambda x: x, lambda x: x),
                                     "mmol/l": (lambda x: x * GLU_MGDL_PER_MMOL, lambda x: x / GLU_MGDL_PER_MMOL)},
        us_key="mg/dl", si_key="mmol/l", note="fasting reference"),
    "hba1c": dict(
        name="HbA1c", loinc="4548-4", loinc_alt=["17856-6"], local=["A1C", "HGBA1C"], words=["A1C"],
        us="%", si="mmol/mol", ref_us=(4.0, 5.6), plaus_us=(3.0, 20.0), dp_us=1, dp_si=0,
        limits=(None, 15.0), units={"%": _ID, "mmol/mol": (lambda x: x / HB_A1C_SLOPE + 2.15,
                                                          lambda x: (x - 2.15) * HB_A1C_SLOPE)},
        us_key="%", si_key="mmol/mol", note=""),
    "creatinine": dict(
        name="Creatinine", loinc="2160-0", loinc_alt=["14682-9"], local=["CREAT", "CRE"], words=["CREATININE"],
        us="mg/dL", si="µmol/L", ref_us=(0.6, 1.3), plaus_us=(0.1, 30.0), dp_us=2, dp_si=0,
        limits=(0.2, 20.0), units={"mg/dl": _ID, "umol/l": (lambda x: x / CREAT_UMOL_PER_MGDL,
                                                          lambda x: x * CREAT_UMOL_PER_MGDL)},
        us_key="mg/dl", si_key="umol/l", note=""),
    "egfr": dict(
        name="eGFR", loinc="98979-8", loinc_alt=["62238-1"], local=["EGFR", "GFR"], words=["GFR"],
        us="mL/min/1.73 m²", si="mL/min/1.73 m²", ref_us=(60.0, 120.0), plaus_us=(1.0, 200.0), dp_us=0, dp_si=0,
        limits=(5.0, 120.0), units={"ml/min/1.73m2": _ID}, us_key="ml/min/1.73m2", si_key="ml/min/1.73m2",
        note="CKD-EPI 2021 creatinine equation"),
    "potassium": dict(
        name="Potassium", loinc="2823-3", loinc_alt=[], local=["K", "POTASS"], words=["POTASSIUM"],
        us="mmol/L", si="mmol/L", ref_us=(3.5, 5.1), plaus_us=(1.5, 10.0), dp_us=1, dp_si=1,
        limits=(None, None), units={"mmol/l": _ID, "meq/l": _ID}, us_key="mmol/l", si_key="mmol/l", note=""),
    "sodium": dict(
        name="Sodium", loinc="2951-2", loinc_alt=[], local=["NA", "SODIUM"], words=["SODIUM"],
        us="mmol/L", si="mmol/L", ref_us=(135.0, 145.0), plaus_us=(100.0, 180.0), dp_us=0, dp_si=0,
        limits=(None, None), units={"mmol/l": _ID, "meq/l": _ID}, us_key="mmol/l", si_key="mmol/l", note=""),
    "hemoglobin": dict(
        name="Hemoglobin", loinc="718-7", loinc_alt=[], local=["HGB", "HB"], words=["HEMOGLOBIN", "HAEMOGLOBIN"],
        us="g/dL", si="g/L", ref_us=(12.0, 17.5), plaus_us=(3.0, 25.0), dp_us=1, dp_si=0,
        limits=(None, None), units={"g/dl": _ID, "g/l": (lambda x: x / 10.0, lambda x: x * 10.0)},
        us_key="g/dl", si_key="g/l", note=""),
    "ldl": dict(
        name="LDL cholesterol", loinc="13457-7", loinc_alt=["2089-1"], local=["LDL", "LDLC"], words=["LDL"],
        us="mg/dL", si="mmol/L", ref_us=(0.0, 100.0), plaus_us=(5.0, 600.0), dp_us=0, dp_si=2,
        limits=(10.0, 500.0), units={"mg/dl": _ID, "mmol/l": (lambda x: x * LDL_MGDL_PER_MMOL,
                                                             lambda x: x / LDL_MGDL_PER_MMOL)},
        us_key="mg/dl", si_key="mmol/l", note="optimal below 100"),
    "tsh": dict(
        name="TSH", loinc="3016-3", loinc_alt=[], local=["TSH", "TSH3"], words=["TSH", "THYROTROPIN", "THYROID STIM"],
        us="mIU/L", si="mIU/L", ref_us=(0.4, 4.0), plaus_us=(0.001, 500.0), dp_us=2, dp_si=2,
        limits=(0.01, 100.0), units={"miu/l": _ID, "uiu/ml": _ID, "mu/l": _ID}, us_key="miu/l", si_key="miu/l", note=""),
    "alt": dict(
        name="ALT", loinc="1742-6", loinc_alt=[], local=["ALT", "SGPT"], words=["ALANINE", "SGPT", "ALT"],
        us="U/L", si="U/L", ref_us=(7.0, 56.0), plaus_us=(1.0, 10000.0), dp_us=0, dp_si=0,
        limits=(5.0, 1000.0), units={"u/l": _ID, "iu/l": _ID}, us_key="u/l", si_key="u/l", note=""),
}
ORDER = list(TESTS)

CODE_TO_TEST: dict[str, str] = {}
for _k, _t in TESTS.items():
    for _c in [_t["loinc"], *_t["loinc_alt"], *_t["local"]]:
        CODE_TO_TEST[_c.upper()] = _k
LOCAL_CODES = {c for t in TESTS.values() for c in t["local"]}

# Raw unit spellings seen in feeds -> normalised key (see norm_unit)
@lru_cache(maxsize=4096)
def norm_unit(u) -> str:
    s = str(u or "").strip().lower().replace("µ", "u").replace("μ", "u").replace("²", "2").replace(" ", "")
    s = s.replace("/1.73m^2", "/1.73m2").replace("ml/min/1.73sqm", "ml/min/1.73m2")
    return s


def unit_label(test: str, system: str) -> str:
    return TESTS[test]["si" if system == "si" else "us"]


def from_us(test: str, v_us: float, system: str) -> float:
    t = TESTS[test]
    if system != "si":
        return v_us
    return t["units"][t["si_key"]][1](v_us)


def to_us(test: str, v: float, unit_key: str) -> float:
    return TESTS[test]["units"][unit_key][0](v)


def plausible_us(test: str, v_us: float) -> bool:
    lo, hi = TESTS[test]["plaus_us"]
    return lo <= v_us <= hi


def dp(test: str, system: str) -> int:
    return TESTS[test]["dp_si" if system == "si" else "dp_us"]


def ref_range(test: str, system: str) -> tuple[float, float]:
    lo, hi = TESTS[test]["ref_us"]
    return (round(from_us(test, lo, system), dp(test, system) + 1), round(from_us(test, hi, system), dp(test, system) + 1))


TEXT_PATTERNS = [  # (flag, regex over the upper-cased text)
    ("text_hemolyzed", re.compile(r"HEMOLY|HAEMOLY")),
    ("text_qns", re.compile(r"\bQNS\b|QUANTITY NOT SUFF|INSUFFICIENT")),
    ("text_comment", re.compile(r"SEE (COMMENT|NOTE)|\bSEE CMT")),
    ("text_pending", re.compile(r"PEND|IN PROGRESS|NOT RESULTED")),
]

# Every flag the harmoniser can put on a row: key -> (class, one-line meaning).
#   housekeeping: recorded, but the value is as sent; attention: the value was altered or is uncertain;
#   unusable: no canonical value (NULL) or the row is not the current result.
FLAGS: dict[str, tuple[str, str]] = {
    "tz_assumed": ("housekeeping", "timestamp had no timezone; the site's zone was assumed"),
    "local_code": ("housekeeping", "test identified from a local code, not LOINC"),
    "desc_mapped": ("housekeeping", "test identified from its description; no usable code"),
    "converted_unit": ("attention", "unit converted to the canonical unit"),
    "decimal_comma": ("attention", "decimal comma read as a decimal point"),
    "thousands_separator": ("attention", "comma read as a thousands separator"),
    "unit_in_value": ("attention", "unit was pasted into the value field"),
    "unit_inferred": ("attention", "no unit sent; the only plausible unit was assumed"),
    "censored": ("attention", "result is a limit (less than or greater than), not a measurement"),
    "dst_ambiguous": ("attention", "local time occurs twice (clocks went back); the first was assumed"),
    "dst_gap": ("attention", "local time does not exist (clocks went forward); read as standard time"),
    "correction": ("attention", "corrected result that supersedes an earlier final"),
    "bad_timestamp": ("attention", "collection time unreadable; the result has no date"),
    "superseded": ("unusable", "superseded by a later correction"),
    "duplicate": ("unusable", "exact copy of an earlier row"),
    "text_hemolyzed": ("unusable", "text result: sample hemolyzed"),
    "text_qns": ("unusable", "text result: quantity not sufficient"),
    "text_comment": ("unusable", "text result: see comment (no value)"),
    "text_pending": ("unusable", "text result: pending"),
    "text_blank": ("unusable", "value field empty"),
    "text_unrecognised": ("unusable", "text that is not a number or a known result word"),
    "unit_missing": ("unusable", "no unit, and both units are plausible: not guessed"),
    "unit_unrecognised": ("unusable", "unit not known for this test"),
    "unit_conflict": ("unusable", "unit in the value disagrees with the unit field"),
    "implausible_value": ("unusable", "value impossible in the stated unit: not guessed"),
    "ambiguous_separator": ("unusable", "comma could be decimal or thousands: not guessed"),
    "unknown_test": ("unusable", "code and description match none of the ten tests"),
}
HOUSEKEEPING = {k for k, (c, _) in FLAGS.items() if c == "housekeeping"}
UNUSABLE_VALUE = {k for k, (c, _) in FLAGS.items() if c == "unusable"} - {"superseded", "duplicate"}
FLAG_ORDER = list(FLAGS)

SITES = {  # site -> (label, UTC offset in standard time, in hours)
    "NORTH": ("North campus (US Eastern)", -5),
    "WEST": ("West campus (US Pacific)", -8),
}
