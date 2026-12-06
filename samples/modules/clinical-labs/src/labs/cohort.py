"""Clinical Labs: aggregates for the Data quality and Cohort pages. Pure Python. Synthetic data only.

Small-cell suppression (the CMS rule: a count of 1 to 10 is not shown; "<11" is) is done here, inside the
function, and these functions return labels and shares for the cells that survive. A raw count in 1..10
never leaves this module.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import labdefs as L
import synth

CELL_MIN = 11


def label(n: int | None) -> str:
    """The count as it may be shown: a number, or "<11" when it is 1 to 10."""
    if n is None:
        return ""
    return "<11" if 1 <= n < CELL_MIN else f"{n:,}"


def shown(n: int | None) -> int | None:
    return None if n is None or 1 <= n < CELL_MIN else n


def protect_grid(grid: dict[tuple, int], rows: list, cols: list, extra: set | None = None):
    """Suppress a two-way table of counts with its margins. Primary: cells of 1 to 10 (and any cell in `extra`).
    Complementary: a lone suppressed cell in a row or column would be recoverable from a margin that is
    shown, so the smallest other non-zero cell goes too, or the margin is hidden when there is none; and a
    lone hidden margin would be recoverable from the grand total, so the smallest other margin goes too.
    Returns (cells hidden, row margins hidden, column margins hidden)."""
    hidden = {k for k, v in grid.items() if 1 <= v < CELL_MIN} | set(extra or ())
    row_tot = {r: sum(grid[(r, c)] for c in cols) for r in rows}
    col_tot = {c: sum(grid[(r, c)] for r in rows) for c in cols}
    hide_r = {r for r in rows if 1 <= row_tot[r] < CELL_MIN}
    hide_c = {c for c in cols if 1 <= col_tot[c] < CELL_MIN}
    changed = True
    while changed:
        changed = False
        for lines, hide_m, tot, cell in ((rows, hide_r, row_tot, lambda x, o: (x, o)),
                                         (cols, hide_c, col_tot, lambda x, o: (o, x))):
            others = cols if lines is rows else rows
            for x in lines:
                cells = [cell(x, o) for o in others]
                if sum(1 for k in cells if k in hidden) == 1 and x not in hide_m:
                    cand = [k for k in cells if k not in hidden and grid[k] > 0]
                    if cand:
                        hidden.add(min(cand, key=lambda k: grid[k]))
                    else:
                        hide_m.add(x)
                    changed = True
            if len(hide_m) == 1:
                cand = [x for x in lines if x not in hide_m and tot[x] > 0]
                if cand:
                    hide_m.add(min(cand, key=lambda x: tot[x]))
                    changed = True
    return hidden, hide_r, hide_c


# ----------------------------------------------------------------------------------------- cohort --
def latest_per_patient(rows: list[dict], test: str, d_from: datetime, d_to: datetime) -> dict[str, tuple]:
    """Each patient's latest usable current result of `test` in [d_from, d_to + 1 day): (when, value, op)."""
    end = d_to + timedelta(days=1)
    best: dict[str, tuple] = {}
    for r in rows:
        if r["test"] != test or not r["is_current"] or r["value"] is None:
            continue
        ts = r["collected_utc"]
        if ts is None or not (d_from <= ts < end):
            continue
        cur = best.get(r["patient_id"])
        if cur is None or ts > cur[0]:
            best[r["patient_id"]] = (ts, r["value"], r["censor_op"])
    return best


def out_of_range(test: str, value: float) -> str:
    lo, hi = L.TESTS[test]["ref_us"]
    return "below" if value < lo else "above" if value > hi else "in"


def cohort(rows_us: list[dict], test: str, d_from: datetime, d_to: datetime) -> dict:
    """The share of patients out of range, by department and age band, suppressed. `rows_us` are harmonised
    in US units. Returns {"cells": [...], "margins": [...], "overall": {...}}."""
    profiles = {pid: synth.patient_profile(i) for pid, i in synth.INDEX_OF.items()}
    best = latest_per_patient(rows_us, test, d_from, d_to)
    depts, bands = synth.DEPARTMENTS, synth.AGE_BANDS
    n = {(d, b): 0 for d in depts for b in bands}
    out = dict(n)
    for pid, (_, value, _op) in best.items():
        pr = profiles[pid]
        key = (pr["department"], pr["age_band"])
        n[key] += 1
        if out_of_range(test, value) != "in":
            out[key] += 1
    hid_n, hr_n, hc_n = protect_grid(n, depts, bands)
    out_grid = dict(out)
    # the in-range remainder (patients minus out of range) is a count too: it must not be 1 to 10
    rest = {k for k in n if 1 <= n[k] - out[k] < CELL_MIN}
    hid_o, hr_o, hc_o = protect_grid(out_grid, depts, bands, extra=rest)
    cells = []
    for d in depts:
        for b in bands:
            k = (d, b)
            nl = "<11" if k in hid_n else label(n[k]) if n[k] else "0"
            ol = "<11" if k in hid_o else label(out[k]) if out[k] else "0"
            can = k not in hid_n and k not in hid_o and n[k] >= CELL_MIN
            share = round(100.0 * out[k] / n[k], 1) if can else None
            cells.append({"department": d, "age_band": b, "patients": nl, "out_of_range": ol, "share_pct": share,
                          "share_text": f"{share:.0f}%" if share is not None else ("" if n[k] == 0 else "<11")})
    margins = []
    for d in depts:
        tn, to = sum(n[(d, b)] for b in bands), sum(out[(d, b)] for b in bands)
        hide = d in hr_n or d in hr_o
        margins.append(_margin("Department", d, tn, to, hide))
    for b in bands:
        tn, to = sum(n[(d, b)] for d in depts), sum(out[(d, b)] for d in depts)
        hide = b in hc_n or b in hc_o
        margins.append(_margin("Age band", b, tn, to, hide))
    tn, to = sum(n.values()), sum(out.values())
    overall = _margin("All patients", "All patients", tn, to, False)
    margins.append(overall)
    return {"cells": cells, "margins": margins, "overall": overall, "test": test}


def _margin(dim: str, name: str, total: int, out: int, hide: bool) -> dict:
    tl = "<11" if hide or 1 <= total < CELL_MIN else (label(total) if total else "0")
    ol = "<11" if hide or 1 <= out < CELL_MIN or 1 <= total - out < CELL_MIN else (label(out) if out else "0")
    share = None
    if not hide and total >= CELL_MIN and ol != "<11":
        share = round(100.0 * out / total, 1)
    return {"dimension": dim, "name": name, "patients": tl, "out_of_range": ol, "share_pct": share,
            "share_text": f"{share:.0f}%" if share is not None else "<11"}


# ------------------------------------------------------------------------------------------ quality --
REASON_GROUPS = [
    ("Unit converted", {"converted_unit"}),
    ("Format repaired", {"decimal_comma", "thousands_separator", "unit_in_value", "unit_inferred"}),
    ("Censored (limit)", {"censored"}),
    ("Unreadable (NULL)", set(L.UNUSABLE_VALUE)),
    ("Superseded or duplicate", {"superseded", "duplicate", "correction"}),
    ("Clock (zone, DST, bad time)", {"dst_ambiguous", "dst_gap", "bad_timestamp"}),
]


def in_test(r: dict, test: str) -> bool:
    return test in ("", "ALL") or r["test"] == test


def quality(rows_in: int, out_rows: list[dict], test: str, reason: str, sample_n: int = 60) -> dict:
    """Counts for the Data quality page. `rows_in` is the number of raw rows received; `out_rows` what the
    harmoniser returned. Counts of 1 to 10 are suppressed."""
    rows = [r for r in out_rows if in_test(r, test)]
    n_flag = {}
    by_reason_site: dict[tuple, int] = {}
    monthly: dict[tuple, int] = {}
    month_total: dict[str, int] = {}
    for r in rows:
        month = r["collected_utc"].strftime("%Y-%m") if r["collected_utc"] else ""
        if month:
            month_total[month] = month_total.get(month, 0) + 1
        for f in r["flags"]:
            by_reason_site[(f, r["site"])] = by_reason_site.get((f, r["site"]), 0) + 1
            n_flag[f] = n_flag.get(f, 0) + 1
        if month:
            fl = set(r["flags"])
            for gname, gset in REASON_GROUPS:
                if fl & gset:
                    monthly[(month, gname)] = monthly.get((month, gname), 0) + 1
    unreadable = sum(1 for r in rows if r["null_reason"])
    flagged = sum(1 for r in rows if r["flagged"])
    kpi = {"rows_in": rows_in, "rows_out": len(out_rows), "dropped": rows_in - len(out_rows),
           "rows_in_label": f"{rows_in:,}", "rows_out_label": f"{len(out_rows):,}",
           "selected": label(len(rows)), "unreadable": label(unreadable), "flagged": label(flagged),
           "converted": label(n_flag.get("converted_unit", 0)), "censored": label(n_flag.get("censored", 0)),
           "superseded": label(n_flag.get("superseded", 0)), "duplicates": label(n_flag.get("duplicate", 0)),
           "clean": label(len(rows) - flagged)}
    reasons = []
    for f in L.FLAG_ORDER:
        for site in L.SITES:
            c = by_reason_site.get((f, site), 0)
            if c:
                reasons.append({"reason": f, "reason_label": f.replace("_", " "), "class": L.FLAGS[f][0],
                                "meaning": L.FLAGS[f][1], "site": site, "count": shown(c), "count_label": label(c)})
    months = sorted(month_total)
    time_rows = []
    for m in months:
        for gname, _ in REASON_GROUPS:
            c = monthly.get((m, gname), 0)
            ok = shown(c)
            time_rows.append({"month": m + "-01", "group": gname, "count": ok, "count_label": label(c),
                              "share_pct": round(100.0 * c / month_total[m], 2) if ok is not None else None})
    pick = [r for r in rows if (r["flagged"] or r["null_reason"]) and (reason in ("", "ALL") or reason in r["flags"])]
    step = max(1, len(pick) // sample_n)
    sample = []
    for r in pick[::step][:sample_n]:
        sample.append({
            "row_id": r["row_id"], "patient_id": r["patient_id"], "site": r["site"], "test": r["test_name"] or "(unknown)",
            "value_raw": r["value_raw"], "unit_raw": r["unit_raw"],
            "canonical": "NULL" if r["value"] is None else (f"{r['censor_op']}{r['value']:g}" if r["censor_op"] else f"{r['value']:g}"),
            "unit": r["unit"], "collected_raw": r["collected_raw"],
            "collected_utc": r["collected_utc"].strftime("%Y-%m-%d %H:%M") if r["collected_utc"] else "",
            "flags": r["flag_text"], "current": "yes" if r["is_current"] else "no"})
    return {"kpi": kpi, "reasons": reasons, "time": time_rows, "sample": sample, "matched": len(pick)}
