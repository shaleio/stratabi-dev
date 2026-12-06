"""Clinical Labs: parse and harmonise raw lab rows. Pure Python, no I/O, no third-party packages. Synthetic data only.

Contract: every input row yields exactly one output row (`len(out) == len(rows)`, same order). A value that
cannot be read safely becomes None with the reason in `flags` on that row; nothing is guessed when two
readings are both plausible, and nothing is dropped. The raw value and unit always travel with the row.

Input row (strings): row_id, patient_id, site, clinic, order_id, code, desc, value, unit, collected, reported,
status ("F" final, "C" corrected).
"""
from __future__ import annotations

import re
from functools import lru_cache
from datetime import date, datetime, timedelta

import labdefs as L

RAW_FIELDS = ("row_id", "patient_id", "site", "clinic", "order_id", "code", "desc", "value", "unit", "collected",
              "reported", "status")

_NUM = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?|\.\d+)"
_CENSORED = re.compile(rf"^(<=|>=|<|>|≤|≥)\s*({_NUM})\s*(.*)$")
_PLAIN = re.compile(rf"^({_NUM})\s*(.*)$")
_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?\s*(Z|[+-]\d{2}:?\d{2})?$")
_US = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_OP = {"≤": "<=", "≥": ">="}


# ------------------------------------------------------------------------------------------- time --
@lru_cache(maxsize=None)
def _nth_sunday(year: int, month: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))


def local_to_utc(t: datetime, std_hours: int) -> tuple[datetime, list[str]]:
    """US daylight saving (second Sunday of March to first Sunday of November) for a clock reading with no
    zone. The hour that does not exist (clocks forward) is read as standard time; the hour that happens twice
    (clocks back) is read as its first occurrence. Both are flagged."""
    start = datetime.combine(_nth_sunday(t.year, 3, 2), datetime.min.time()) + timedelta(hours=2)
    end = datetime.combine(_nth_sunday(t.year, 11, 1), datetime.min.time()) + timedelta(hours=2)
    one = timedelta(hours=1)
    std = timedelta(hours=std_hours)
    if start <= t < start + one:
        return t - std, ["dst_gap"]
    if start + one <= t < end - one:
        return t - (std + one), []
    if end - one <= t < end:
        return t - (std + one), ["dst_ambiguous"]
    return t - std, []


def parse_time(text: str, site: str) -> tuple[datetime | None, list[str]]:
    utc, flags = _parse_time(str(text or ""), site)
    return utc, list(flags)


@lru_cache(maxsize=65536)
def _parse_time(text: str, site: str) -> tuple[datetime | None, tuple[str, ...]]:
    """UTC (naive datetime) and flags. A timestamp with its own offset is exact; one without is read in the
    site's zone and flagged tz_assumed."""
    s = str(text or "").strip()
    std = L.SITES.get(site, ("", -5))[1]
    try:
        m = _ISO.match(s)
        if m:
            y, mo, d, h, mi, sec, off = m.groups()
            t = datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec or 0))
            if off:
                if off == "Z":
                    return t, ()
                sign = -1 if off[0] == "-" else 1
                digits = off[1:].replace(":", "")
                return t - sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:])), ()
        else:
            m = _US.match(s)
            if not m:
                return None, ("bad_timestamp",)
            mo, d, y, h, mi, sec = m.groups()
            t = datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec or 0))
    except ValueError:
        return None, ("bad_timestamp",)
    utc, flags = local_to_utc(t, std)
    return utc, ("tz_assumed", *flags)


# ------------------------------------------------------------------------------------------- test --
def identify_test(code: str, desc: str) -> tuple[str | None, list[str]]:
    test, flags = _identify(str(code or ""), str(desc or ""))
    return test, list(flags)


@lru_cache(maxsize=8192)
def _identify(code: str, desc: str) -> tuple[str | None, tuple[str, ...]]:
    c = str(code or "").strip().upper()
    if c in L.CODE_TO_TEST:
        return L.CODE_TO_TEST[c], (("local_code",) if c in L.LOCAL_CODES else ())
    d = str(desc or "").upper()
    if "A1C" in d:
        return "hba1c", ("desc_mapped",)
    for key in L.ORDER:
        if any(w in d for w in L.TESTS[key]["words"]):
            return key, ("desc_mapped",)
    return None, ("unknown_test",)


# ------------------------------------------------------------------------------------------ value --
def _candidates(num: str) -> list[tuple[float, str | None]]:
    """The numbers a text could mean, each with the flag that reading earns."""
    if "," not in num:
        return [(float(num), None)]
    if "." in num:
        return [(float(num.replace(",", "")), "thousands_separator")]
    parts = num.split(",")
    if len(parts) > 2:
        return [(float(num.replace(",", "")), "thousands_separator")]
    left, right = parts
    decimal = (float(f"{left}.{right}"), "decimal_comma")
    if len(right) == 3 and 1 <= len(left) <= 3 and not left.startswith("0"):
        return [(float(left + right), "thousands_separator"), decimal]
    return [decimal]


def _text_flag(text: str) -> str:
    up = text.upper()
    for flag, pat in L.TEXT_PATTERNS:
        if pat.search(up):
            return flag
    return "text_unrecognised"


def parse_value(test: str, value, unit) -> dict:
    res = _parse_value(test, "" if value is None else str(value), "" if unit is None else str(unit))
    return {**res, "flags": list(res["flags"])}


@lru_cache(maxsize=65536)
def _parse_value(test: str, value: str, unit: str) -> dict:
    """Read one value field and its unit field. Returns {us, flags, censor_op, bound_us, src_unit, null}:
    `us` is the value in the US unit (a censored value's bound), None when it cannot be read safely."""
    t = L.TESTS[test]
    text = str(value if value is not None else "").replace(" ", " ").strip()
    out = {"us": None, "flags": [], "censor_op": "", "src_unit": "", "null": True}
    if not text:
        out["flags"].append("text_blank")
        return out
    op = ""
    m = _CENSORED.match(text)
    if m:
        op, num, rest = _OP.get(m.group(1), m.group(1)), m.group(2), m.group(3).strip()
    else:
        m = _PLAIN.match(text)
        if not m:
            out["flags"].append(_text_flag(text))
            return out
        num, rest = m.group(1), m.group(2).strip()
    field_unit = L.norm_unit(unit)
    in_value = L.norm_unit(rest)
    if rest and in_value not in t["units"]:
        out["flags"].append("unit_unrecognised")
        return out
    if field_unit and field_unit not in t["units"]:
        out["flags"].append("unit_unrecognised")
        return out
    if in_value and field_unit and in_value != field_unit:
        out["flags"].append("unit_conflict")
        return out
    unit_key = in_value or field_unit
    if in_value:
        out["flags"].append("unit_in_value")
    unit_opts = [unit_key] if unit_key else sorted({t["us_key"], t["si_key"]})
    combos = []
    for uk in unit_opts:
        for number, nflag in _candidates(num):
            us = L.to_us(test, number, uk)
            if L.plausible_us(test, us):
                combos.append((uk, us, nflag))
    if not combos:
        out["flags"].append("implausible_value")
        return out
    if len({c[0] for c in combos}) > 1 and len({round(c[1], 9) for c in combos}) > 1:
        out["flags"].append("unit_missing")
        return out
    if len({round(c[1], 9) for c in combos}) > 1:
        out["flags"].append("ambiguous_separator")
        return out
    uk, us, nflag = combos[0]
    if not unit_key:
        out["flags"].append("unit_inferred")
    if nflag:
        out["flags"].append(nflag)
    out.update(us=us, src_unit=uk, null=False, censor_op=op)
    if op:
        out["flags"].append("censored")
    return out


# --------------------------------------------------------------------------------------- harmonise --
@lru_cache(maxsize=None)
def _same_unit(test: str, a: str, b: str) -> bool:
    """Same unit up to spelling (mEq/L and mmol/L for a monovalent ion): no conversion happens."""
    return a == b or all(abs(L.to_us(test, x, a) - L.to_us(test, x, b)) < 1e-9 for x in (7.0, 100.0))


def _fmt_flags(flags: list[str]) -> str:
    return "; ".join(L.FLAGS[f][1] for f in flags)


def harmonise(rows: list[dict], system: str = "us") -> list[dict]:
    """One output dict per input row, same order. `system` is "us" (US-conventional) or "si"."""
    system = "si" if system == "si" else "us"
    out: list[dict] = []
    seen: set = set()
    for row in rows:
        test, flags = identify_test(row.get("code"), row.get("desc"))
        res = {"us": None, "censor_op": "", "src_unit": "", "flags": []}
        if test:
            res = parse_value(test, row.get("value"), row.get("unit"))
            flags = flags + res["flags"]
        utc, tflags = parse_time(row.get("collected"), row.get("site"))
        flags = flags + tflags
        key = (row.get("patient_id"), row.get("site"), row.get("clinic"), row.get("order_id"), row.get("code"),
               row.get("desc"), row.get("value"), row.get("unit"), row.get("collected"), row.get("reported"),
               row.get("status"))
        if key in seen:
            flags.append("duplicate")
        seen.add(key)
        value = bound = None
        unit = ""
        if test:
            unit = L.unit_label(test, system)
            if res["us"] is not None:
                value = round(L.from_us(test, res["us"], system), L.dp(test, system))
                if not _same_unit(test, res["src_unit"], L.TESTS[test]["si_key" if system == "si" else "us_key"]):
                    flags.append("converted_unit")
                if res["censor_op"]:
                    bound = value
        out.append({
            "row_id": row.get("row_id"), "patient_id": row.get("patient_id"), "site": row.get("site"),
            "clinic": row.get("clinic"), "order_id": row.get("order_id"), "status": row.get("status"),
            "test": test or "", "test_name": L.TESTS[test]["name"] if test else "",
            "loinc": L.TESTS[test]["loinc"] if test else "",
            "code_raw": row.get("code") or "", "desc_raw": row.get("desc") or "",
            "value_raw": "" if row.get("value") is None else str(row.get("value")),
            "unit_raw": row.get("unit") or "", "collected_raw": row.get("collected") or "",
            "collected_utc": utc, "value": value, "unit": unit,
            "is_censored": bool(res["censor_op"]), "censor_op": res["censor_op"], "censor_bound": bound,
            "flags": flags, "_reported": row.get("reported"),
        })
    _supersede(out)
    for r in out:
        r["flags"] = sorted(set(r["flags"]), key=L.FLAG_ORDER.index)
        r["flag_list"] = "|".join(r["flags"])
        r["flag_text"] = _fmt_flags(r["flags"])
        r["flagged"] = not L.HOUSEKEEPING.issuperset(r["flags"])
        r["is_current"] = "superseded" not in r["flags"] and "duplicate" not in r["flags"]
        r["null_reason"] = next((f for f in r["flags"] if f in L.UNUSABLE_VALUE), "")
        r["kind"] = ("censored" if r["is_censored"] else "flagged" if r["flagged"] else "clean")
        del r["_reported"]
    return out


def _supersede(out: list[dict]) -> None:
    """A corrected row ("C") supersedes the finals before it for the same patient, order and test. Of several
    corrections the latest report wins (file order breaks a tie). Exact duplicates take no part."""
    groups: dict[tuple, list[int]] = {}
    for i, r in enumerate(out):
        if r["test"] and "duplicate" not in r["flags"]:
            groups.setdefault((r["patient_id"], r["order_id"], r["test"]), []).append(i)
    for idx in groups.values():
        corrected = [i for i in idx if out[i]["status"] == "C"]
        if not corrected:
            continue

        def when(i):
            ts, _ = parse_time(out[i]["_reported"], out[i]["site"])
            return (ts or datetime.min, i)
        win = max(corrected, key=when)
        for i in idx:
            if i != win:
                out[i]["flags"].append("superseded")
        out[win]["flags"].append("correction")
