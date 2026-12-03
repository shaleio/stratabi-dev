"""A fictional turbofan fleet and a simple, deterministic life model. All data is synthetic.

Damage per component is a linear sum (Robinson / Miner rule) of three mechanisms:

  creep           Larson-Miller: t_rupture = 10^(LMP(s) / T - C), LMP(s) = LMP0 (1 - 0.3 s), T in kelvin,
                  s the stress fraction. Exposure is hours at take-off/climb temperature plus hours at the
                  cooler cruise temperature, each divided by its own rupture time.
  thermal fatigue Coffin-Manson on the start-to-take-off temperature swing: N_f = 0.5 (de / 2 e_f)^(1/c),
                  de = phi alpha dT, e_f = 0.30, c = -0.6.
  mechanical LCF  a Basquin-type law on the take-off stress: N_f = N_ref (s_ref / s)^m.

The constants (LMP0, phi, N_ref) are derived from three round figures per component (rupture life at
design temperature and stress, cycles to crack at the design swing, cycles to LCF at design stress), so
the figures are easy to read and the temperature and stress sensitivities come from the physics.

An engine's flights, hours per flight and hot-day severity move every temperature; the deterioration of
its gas path (EGT margin lost) adds to the hot-section metal temperatures.
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

C_LM = 20.0                  # Larson-Miller constant
E_F, C_CM = 0.30, -0.6       # Coffin-Manson
M_BASQUIN = 7.0
COLD_C = 20.0                # temperature at start-up

# id: name, T take-off metal temp C, limit C, s stress fraction, tr rupture life h at (T, s), nf_th cycles to
# crack at the design swing, nf_mech cycles to LCF at design stress, alpha 1e-6/K, cruise drop K,
# peak share of flight hours at take-off/climb condition, sensor, subparts (name, dT, ds)
COMPONENTS = {
    "spinner": dict(name="Spinner", T=45, limit=120, s=0.25, tr=5e9, nf_th=3e5, nf_mech=90000, alpha=9, drop=15, sensor="n1",
                    parts=[("Nose cone", 0, 0), ("Spinner mount", 5, 0.08)]),
    "fan": dict(name="Fan", T=62, limit=130, s=0.55, tr=2e9, nf_th=2e5, nf_mech=36000, alpha=9, drop=20, sensor="n1",
                parts=[("Fan blades", 0, 0), ("Fan disk", 8, 0.1), ("Fan case containment", -15, -0.2), ("Blade roots", 4, 0.15)]),
    "nacelle": dict(name="Nacelle and fan case", T=70, limit=150, s=0.2, tr=1e10, nf_th=2e5, nf_mech=120000, alpha=10, drop=20, sensor="n1",
                    parts=[("Inlet lip", -10, 0), ("Fan cowl", 0, 0), ("Thrust reverser", 20, 0.1)]),
    "lpc": dict(name="Low-pressure compressor", T=190, limit=330, s=0.5, tr=5e7, nf_th=1.4e5, nf_mech=34000, alpha=9, drop=40, sensor="n1",
                parts=[("Booster stage 1", 0, 0), ("Booster stage 2", 15, 0.04), ("Booster stage 3", 30, 0.07), ("Booster disk", 20, 0.15)]),
    "hpc": dict(name="High-pressure compressor", T=575, limit=680, s=0.58, tr=4.5e5, nf_th=90000, nf_mech=24000, alpha=11, drop=110, sensor="n2",
                parts=[("Stage 1 blades", -120, -0.05), ("Stage 4 blades", -40, 0), ("Stage 7 disk", 25, 0.12), ("Stage 10 blades", 50, 0.06), ("Rear drum", 35, 0.1)]),
    "combustor": dict(name="Combustor", T=1010, limit=1100, s=0.22, tr=5.4e4, nf_th=26000, nf_mech=1e5, alpha=15, drop=260, sensor="egt",
                      parts=[("Liner panel A", 0, 0), ("Liner panel B", 15, 0), ("Fuel nozzles", -60, -0.1), ("Dome", 25, 0.05), ("Diffuser case", -300, -0.1)]),
    "hpt": dict(name="High-pressure turbine", T=1015, limit=1080, s=0.52, tr=50000, nf_th=40000, nf_mech=34000, alpha=14, drop=190, sensor="n2",
                parts=[("Stage 1 blades", 25, 0.0), ("Stage 1 vanes", 55, -0.25), ("Stage 1 disk", -330, 0.2), ("Stage 2 blades", -75, 0.03), ("Shroud segments", 30, -0.3)]),
    "lpt": dict(name="Low-pressure turbine", T=790, limit=900, s=0.45, tr=1.9e5, nf_th=34000, nf_mech=26000, alpha=13, drop=150, sensor="n1",
                parts=[("Stage 1 blades", 40, 0.04), ("Stage 3 blades", -40, 0.0), ("Stage 5 blades", -110, -0.02), ("LPT disk", -300, 0.15)]),
    "nozzle": dict(name="Exhaust nozzle", T=640, limit=800, s=0.2, tr=1.1e7, nf_th=70000, nf_mech=1e5, alpha=14, drop=90, sensor="egt",
                   parts=[("Core nozzle", 0, 0), ("Plug", 40, 0.05), ("Tailcone", -30, -0.05)]),
    "lp_shaft": dict(name="LP shaft", T=330, limit=480, s=0.6, tr=1e9, nf_th=2e5, nf_mech=26000, alpha=11, drop=60, sensor="n1",
                     parts=[("Shaft body", 0, 0), ("Coupling splines", 15, 0.1), ("Bearing journal", 40, 0.05)]),
    "hp_shaft": dict(name="HP shaft", T=470, limit=580, s=0.62, tr=3e8, nf_th=1.6e5, nf_mech=22000, alpha=11, drop=80, sensor="n2",
                     parts=[("Shaft body", 0, 0), ("Curvic coupling", 20, 0.12), ("Bearing journal", 55, 0.05)]),
}
HOT = {"combustor", "hpt", "lpt", "hpc", "nozzle"}

# id: flights since new, hours per flight, severity C (hot-and-high operation), gas-path wear scale, part
# replacement offsets (flights already removed from a component's age), fault (component, growth)
FLEET = {
    "TF-884178": dict(csn=7420, hpf=2.7, sev=18, wear=1.15, swap={"fan": 0, "lpc": 1800, "hpc": 0, "combustor": 3100, "hpt": 0, "lpt": 0}, fault=("hpt", 0.014)),
    "TF-884203": dict(csn=5180, hpf=3.4, sev=2, wear=0.85, swap={"hpt": 0, "combustor": 0}, fault=None),
    "TF-885117": dict(csn=9960, hpf=2.1, sev=6, wear=1.0, swap={"hpt": 4200, "lpt": 2500, "fan": 0}, fault=("fan", 0.009)),
    "TF-886540": dict(csn=3340, hpf=3.9, sev=-4, wear=0.7, swap={}, fault=None),
    "TF-887009": dict(csn=8660, hpf=2.9, sev=24, wear=1.3, swap={"hpc": 3300, "hpt": 3300}, fault=None),
    "TF-887342": dict(csn=6240, hpf=2.5, sev=10, wear=1.0, swap={"combustor": 2200, "nozzle": 0}, fault=None),
}
DEFAULT_ENGINE = "TF-884178"
PEAK_SHARE = 0.16

SENSORS = {   # sensor: title, unit, threshold, threshold name, higher_is_worse
    "egt": ("EGT margin", "°C", 8.0, "Shop-visit margin (8 °C)", False),
    "n1": ("N1 vibration", "mm/s", 12.0, "Alarm (12 mm/s)", True),
    "n2": ("N2 vibration", "mm/s", 10.0, "Alarm (10 mm/s)", True),
}


# ---------------------------------------------------------------------------------------- physics --
def _derived(c: dict) -> dict:
    """LMP0, phi and the mechanical reference, from the three round figures."""
    Tk = c["T"] + 273.15
    lmp0 = Tk * (C_LM + math.log10(c["tr"])) / (1 - 0.3 * c["s"])
    de = 2 * E_F * (2 * c["nf_th"]) ** C_CM
    phi = de / (c["alpha"] * 1e-6 * (c["T"] - COLD_C))
    return {"lmp0": lmp0, "phi": phi}


@lru_cache(maxsize=None)
def _consts(cid: str) -> dict:
    return _derived(COMPONENTS[cid])


def damage_per_flight(cid: str, dT: float, ds: float, hpf: float, shift_c: float) -> tuple[float, float, float]:
    """Creep, thermal-fatigue and LCF damage for one flight of hpf hours; shift_c moves the metal temperature."""
    c, k = COMPONENTS[cid], _consts(cid)
    T = c["T"] + dT + shift_c
    s = min(max(c["s"] + ds, 0.02), 0.98)
    Tk = T + 273.15
    lmp = k["lmp0"] * (1 - 0.3 * s)
    t_peak = hpf * PEAK_SHARE
    t_cruise = hpf * (1 - PEAK_SHARE) * 0.8
    tr_peak = 10 ** (lmp / Tk - C_LM)
    tr_cruise = 10 ** (lmp / (Tk - c["drop"]) - C_LM)
    creep = t_peak / tr_peak + t_cruise / tr_cruise
    de = k["phi"] * c["alpha"] * 1e-6 * max(T - COLD_C, 1.0)
    nf_th = 0.5 * (de / (2 * E_F)) ** (1 / C_CM)
    s_ref = c["s"]
    nf_mech = c["nf_mech"] * (s_ref / s) ** M_BASQUIN
    return creep, 1.0 / nf_th, 1.0 / nf_mech


def egt_loss(eng: dict, flights: float) -> float:
    """EGT margin lost to gas-path wear (degrees C) after `flights` flights, before washes."""
    return eng["wear"] * (0.36 * math.sqrt(flights) + 0.0005 * flights)


# ---------------------------------------------------------------------------------- engine state --
def _age(eng: dict, cid: str) -> int:
    return max(eng["csn"] - eng["swap"].get(cid, 0), 1)


def evaluate(eid: str, cid: str, dT: float = 0.0, ds: float = 0.0) -> dict:
    """The state of one component (or sub-part, via dT and ds) of one engine."""
    eng, c = FLEET[eid], COMPONENTS[cid]
    F = _age(eng, cid)
    loss_now = egt_loss(eng, eng["csn"])
    k_hot = 0.55 if cid in HOT else 0.0
    shift_now = eng["sev"] * (1.0 if cid in HOT else 0.2) + k_hot * loss_now
    shift_avg = eng["sev"] * (1.0 if cid in HOT else 0.2) + k_hot * egt_loss(eng, eng["csn"] / 2)
    cr, th, me = (x * F for x in damage_per_flight(cid, dT, ds, eng["hpf"], shift_avg))
    cr_n, th_n, me_n = damage_per_flight(cid, dT, ds, eng["hpf"], shift_now)
    D = cr + th + me
    rate = cr_n + th_n + me_n
    # a developing fault speeds the damage of its component up
    anomaly = bool(eng["fault"] and eng["fault"][0] == cid)
    if anomaly:
        rate *= 1.35
    life_total = F + (1 - D) / rate if D < 1 else F
    sigma = 0.22 if cr > th + me else 0.15
    z = 1.2816
    def remaining(mult):
        return max(0.0, life_total * mult - F)
    temp = c["T"] + dT + shift_now
    mech = max((("creep", cr), ("thermal fatigue", th), ("mechanical LCF", me)), key=lambda kv: kv[1])[0]
    used = 100.0 * D
    vib_penalty = 15.0 if anomaly else 0.0
    health = max(0.0, min(100.0, 100.0 - used - vib_penalty))
    return {
        "component": cid, "name": c["name"], "flights": int(F),
        "temp_c": round(temp, 1), "temp_limit_c": float(c["limit"]), "temp_margin_c": round(c["limit"] - temp, 1),
        "life_used_pct": round(used, 1), "health_pct": round(health, 1),
        "creep_pct": round(100 * cr, 1), "thermal_pct": round(100 * th, 1), "lcf_pct": round(100 * me, 1),
        "dominant": mech,
        "rul_flights": int(remaining(1.0)),
        "rul_p10": int(remaining(math.exp(-z * sigma))), "rul_p90": int(remaining(math.exp(z * sigma))),
        "status": "Replace soon" if used >= 85 or health < 25 else "Watch" if used >= 65 or health < 55 else "OK",
        "sensor": c["sensor"],
    }


@lru_cache(maxsize=None)
def engine_state(eid: str) -> dict:
    eng = FLEET[eid]
    comps = {cid: evaluate(eid, cid) for cid in COMPONENTS}
    return {"engine": eid, "flights": eng["csn"], "hours": int(eng["csn"] * eng["hpf"]),
            "hours_per_flight": eng["hpf"], "components": comps, "synthetic": True}


def subparts(eid: str, cid: str) -> list[dict]:
    rows = []
    for name, dT, ds in COMPONENTS[cid]["parts"]:
        r = evaluate(eid, cid, dT, ds)
        r["part"] = name
        rows.append(r)
    return rows


# --------------------------------------------------------------------------------------- trends --
def _rng(eid: str, sensor: str) -> np.random.Generator:
    return np.random.default_rng(abs(hash_str(eid + sensor)))


def hash_str(s: str) -> int:   # stable across processes (Python's hash() is salted)
    h = 2166136261
    for ch in s.encode():
        h = ((h ^ ch) * 16777619) & 0xFFFFFFFF
    return h


def history(eid: str, sensor: str, n: int = 420) -> tuple[np.ndarray, np.ndarray]:
    """The last n flights of one sensor: (flight numbers, values). Deterministic."""
    eng = FLEET[eid]
    last = eng["csn"]
    f = np.arange(last - n + 1, last + 1, dtype=float)
    rng = _rng(eid, sensor)
    fault = eng["fault"]
    if sensor == "egt":
        wash_every = 260
        since = f % wash_every
        rec = 6.0 * eng["wear"] * (1 - np.exp(-since / 90.0))
        base = 78.0 - np.array([egt_loss(eng, x) for x in f]) - rec
        v = base + rng.normal(0, 1.7, n)
        return f, v
    base = 4.6 if sensor == "n1" else 4.1
    v = base + 0.0003 * (f - f[0]) + rng.normal(0, 0.18, n)
    if fault and ((sensor == "n2" and fault[0] in ("hpt", "hpc")) or (sensor == "n1" and fault[0] in ("fan", "lpt", "lpc"))):
        t0 = last - 190
        v += np.where(f > t0, 0.55 * (np.exp(fault[1] * (f - t0)) - 1), 0.0)
    return f, v


def fit_projection(f: np.ndarray, v: np.ndarray, sensor: str, horizon: int = 320) -> dict:
    """Polynomial fit with a 95% prediction band, a projection `horizon` flights ahead and the crossing of the threshold."""
    title, unit, thr, thr_name, higher_worse = SENSORS[sensor]
    if sensor == "egt":                       # linear, over the flights since the last wash
        last_wash = f[(f % 260) == 0]
        start = last_wash[-1] if len(last_wash) else f[0]
        mask = f > start + 25
        if mask.sum() < 25:
            mask = f > f[-1] - 120
        deg = 1
    else:
        mask = f > f[-1] - 220
        deg = 2
    x0 = f[-1]
    X = np.vander(f[mask] - x0, deg + 1)
    beta, *_ = np.linalg.lstsq(X, v[mask], rcond=None)
    resid = v[mask] - X @ beta
    dof = max(mask.sum() - (deg + 1), 1)
    s2 = float(resid @ resid / dof)
    XtXi = np.linalg.inv(X.T @ X)
    xs = np.concatenate([f, x0 + np.arange(1, horizon + 1)])
    Xa = np.vander(xs - x0, deg + 1)
    fit = Xa @ beta
    se = np.sqrt(s2 * (1 + np.einsum("ij,jk,ik->i", Xa, XtXi, Xa)))
    lo, hi = fit - 1.96 * se, fit + 1.96 * se
    # the model holds only over the window it was fitted on (EGT: since the last wash), so draw it there and ahead
    before = xs < f[mask][0]
    fit, lo, hi = (np.where(before, np.nan, a) for a in (fit, lo, hi))

    def cross(series):
        proj = series[len(f):]
        idx = np.nonzero(proj <= thr)[0] if not higher_worse else np.nonzero(proj >= thr)[0]
        return int(idx[0] + 1) if idx.size else None
    # earliest crossing is the pessimistic edge of the band
    p50 = cross(fit)
    p_early = cross(lo if not higher_worse else hi)
    p_late = cross(hi if not higher_worse else lo)
    return {"xs": xs, "fit": fit, "lo": lo, "hi": hi, "n_hist": len(f), "p50": p50, "early": p_early, "late": p_late,
            "title": title, "unit": unit, "threshold": thr, "threshold_name": thr_name, "sigma": float(np.sqrt(s2))}
