"""Fennimar Workspace: eighteen months of synthetic organic-search data for a fictional online furniture
company (fennimar.example). Nothing here is real: not the company, the keywords' volumes, the rankings, the
events or the people.

The data is a deterministic cube generated from a seed (SEED). Its grain is

    keyword x device x country x day      (85 keywords incl. one long-tail row per page, 3 devices,
                                           6 countries, 548 days = 18 months)

with impressions, clicks, sessions, conversions and position x impressions in each cell. Every table on the
dashboard is a sum over that cube, so the KPI cards reconcile with the detail tables by construction.

The story it tells (all invented, none tied to a real search engine's updates or dates):

  U1  2025-10-09  "Synthetic update 1": the how-to content ranks worse for about a month, then recovers.
  U2  2026-02-18  "Synthetic update 2": the buying guides climb and keep climbing; that page group surges.
  R1  2026-05-06  A site release slows mobile pages (LCP and CLS fall out of "good"). About two weeks later
                  the mobile rankings of the category pages slip.
  FIX 2026-08-04  The mobile performance fix ships: Core Web Vitals recover, rankings follow within weeks.
  U3  2026-09-24  "Synthetic update 3": ripples only.

A few old how-to pages also lose clicks steadily (content decay), and a digital-PR push lifts links to the
guides after U2.

numpy and pandas are the only dependencies (the AWS SDK for pandas layer provides them on Lambda).
"""
from __future__ import annotations

import functools
import math

import numpy as np
import pandas as pd

SEED = 20261130
SITE, DOMAIN = "Fennimar Workspace", "www.fennimar.example"
END = pd.Timestamp("2026-11-30")
N_DAYS = 548                                   # 18 months, daily
DATES = pd.date_range(end=END, periods=N_DAYS, freq="D")
T = N_DAYS
N_WEEKS = (N_DAYS - 2) // 7                    # 78 whole weeks; the last one ends on END

# The "good" thresholds of the Core Web Vitals (the 75th percentile of page loads must be at or under them).
CWV_GOOD = {"lcp_s": 2.5, "inp_ms": 200.0, "cls": 0.1}
CWV_PASS_SHARE = 0.75

EVENTS = [
    {"id": "u1", "date": "2025-10-09", "kind": "update", "label": "Synthetic update 1",
     "detail": "Invented ranking update. The how-to content ranks worse for a month, then recovers."},
    {"id": "u2", "date": "2026-02-18", "kind": "update", "label": "Synthetic update 2",
     "detail": "Invented ranking update. The buying guides start to climb."},
    {"id": "r1", "date": "2026-05-06", "kind": "release", "label": "Site release",
     "detail": "A release slows mobile pages: LCP and CLS leave the good range."},
    {"id": "fix", "date": "2026-08-04", "kind": "release", "label": "Mobile fix",
     "detail": "The mobile performance fix ships. Core Web Vitals recover, rankings follow."},
    {"id": "u3", "date": "2026-09-24", "kind": "update", "label": "Synthetic update 3",
     "detail": "Invented ranking update. Ripples only."},
]


def day_index(date: str) -> int:
    return int((pd.Timestamp(date) - DATES[0]).days)


EV = {e["id"]: day_index(e["date"]) for e in EVENTS}

DEVICES = ["desktop", "mobile", "tablet"]
COUNTRIES = [("US", "United States"), ("GB", "United Kingdom"), ("CA", "Canada"),
             ("AU", "Australia"), ("DE", "Germany"), ("IN", "India")]
GROUPS = [("desks", "Desks"), ("chairs", "Chairs"), ("accessories", "Accessories"),
          ("guides", "Buying guides"), ("learn", "How-to"), ("brand", "Brand and support")]
GROUP_LABEL = dict(GROUPS)
INTENTS = ["informational", "commercial", "transactional", "navigational"]
COUNTRY_LABEL = dict(COUNTRIES)

# path, group, content last updated, decay (0 = none; the share of its demand the page loses by the end)
PAGES = [
    ("/desks/", "desks", "2025-04-02", 0.0),
    ("/desks/standing-desks/", "desks", "2025-09-12", 0.0),
    ("/desks/l-shaped-desks/", "desks", "2025-03-18", 0.0),
    ("/desks/small-space-desks/", "desks", "2025-05-06", 0.0),
    ("/desks/walnut-desk/", "desks", "2024-11-21", 0.5),
    ("/chairs/", "chairs", "2025-04-02", 0.0),
    ("/chairs/ergonomic-chairs/", "chairs", "2025-08-19", 0.0),
    ("/chairs/mesh-office-chair/", "chairs", "2025-02-27", 0.0),
    ("/chairs/kneeling-chair/", "chairs", "2024-09-30", 0.4),
    ("/accessories/monitor-arms/", "accessories", "2025-06-10", 0.0),
    ("/accessories/desk-mats/", "accessories", "2025-01-15", 0.35),
    ("/accessories/cable-management/", "accessories", "2025-05-28", 0.0),
    ("/accessories/footrests/", "accessories", "2025-03-03", 0.0),
    ("/guides/best-standing-desks/", "guides", "2026-02-10", 0.0),
    ("/guides/best-ergonomic-chairs/", "guides", "2026-02-12", 0.0),
    ("/guides/best-desks-for-small-spaces/", "guides", "2026-02-05", 0.0),
    ("/guides/standing-vs-sitting-desk/", "guides", "2025-12-01", 0.0),
    ("/guides/best-monitor-arms/", "guides", "2026-02-16", 0.0),
    ("/learn/home-office-setup/", "learn", "2025-07-08", 0.0),
    ("/learn/sit-at-a-desk-correctly/", "learn", "2024-02-14", 0.55),
    ("/learn/ergonomic-desk-height/", "learn", "2025-05-20", 0.0),
    ("/learn/standing-desk-benefits/", "learn", "2023-11-06", 0.65),
    ("/learn/monitor-height/", "learn", "2024-06-18", 0.5),
    ("/learn/back-pain-at-desk/", "learn", "2023-08-22", 0.6),
    ("/learn/neck-strain-tips/", "learn", "2023-10-09", 0.6),
    ("/", "brand", "2026-01-20", 0.0),
    ("/about/", "brand", "2025-02-10", 0.0),
    ("/support/shipping/", "brand", "2026-03-04", 0.0),
    ("/support/returns/", "brand", "2025-11-17", 0.0),
    ("/contact/", "brand", "2025-01-08", 0.0),
]
PAGE_PATH = [p[0] for p in PAGES]
PAGE_GROUP = [p[1] for p in PAGES]
PAGE_IDX = {p[0]: i for i, p in enumerate(PAGES)}

# keyword, intent, branded, landing page, monthly search volume (primary market), starting position
_KW = [
    ("standing desk", "commercial", 0, "/desks/standing-desks/", 40500, 9.5),
    ("electric standing desk", "commercial", 0, "/desks/standing-desks/", 14800, 7.0),
    ("adjustable height desk", "commercial", 0, "/desks/standing-desks/", 12100, 11.0),
    ("buy standing desk online", "transactional", 0, "/desks/standing-desks/", 1900, 6.0),
    ("standing desk under 300", "transactional", 0, "/desks/standing-desks/", 2400, 8.0),
    ("l shaped desk", "commercial", 0, "/desks/l-shaped-desks/", 22200, 10.5),
    ("l shaped standing desk", "commercial", 0, "/desks/l-shaped-desks/", 3600, 5.5),
    ("small desk for small spaces", "commercial", 0, "/desks/small-space-desks/", 5400, 6.5),
    ("narrow desk", "commercial", 0, "/desks/small-space-desks/", 6600, 12.5),
    ("walnut desk", "commercial", 0, "/desks/walnut-desk/", 4400, 4.5),
    ("home office desk", "commercial", 0, "/desks/", 33100, 14.0),
    ("ergonomic office chair", "commercial", 0, "/chairs/ergonomic-chairs/", 27100, 9.0),
    ("buy ergonomic chair", "transactional", 0, "/chairs/ergonomic-chairs/", 1600, 6.5),
    ("lumbar support office chair", "commercial", 0, "/chairs/ergonomic-chairs/", 5400, 7.5),
    ("office chair for tall people", "commercial", 0, "/chairs/ergonomic-chairs/", 2900, 10.0),
    ("mesh office chair", "commercial", 0, "/chairs/mesh-office-chair/", 12100, 8.5),
    ("breathable office chair", "commercial", 0, "/chairs/mesh-office-chair/", 1300, 5.0),
    ("kneeling chair", "informational", 0, "/chairs/kneeling-chair/", 8100, 6.0),
    ("office chairs", "commercial", 0, "/chairs/", 74000, 24.0),
    ("monitor arm", "commercial", 0, "/accessories/monitor-arms/", 33100, 8.0),
    ("dual monitor arm", "commercial", 0, "/accessories/monitor-arms/", 9900, 6.5),
    ("buy monitor arm", "transactional", 0, "/accessories/monitor-arms/", 1000, 5.0),
    ("desk mat", "commercial", 0, "/accessories/desk-mats/", 27100, 13.0),
    ("large desk mat", "commercial", 0, "/accessories/desk-mats/", 4400, 7.0),
    ("cable management tray", "commercial", 0, "/accessories/cable-management/", 3600, 6.0),
    ("under desk footrest", "commercial", 0, "/accessories/footrests/", 9900, 7.5),
    ("best standing desks", "commercial", 0, "/guides/best-standing-desks/", 18100, 19.0),
    ("standing desk reviews", "commercial", 0, "/guides/best-standing-desks/", 5400, 18.0),
    ("best standing desk for tall people", "commercial", 0, "/guides/best-standing-desks/", 1600, 20.0),
    ("best ergonomic office chairs", "commercial", 0, "/guides/best-ergonomic-chairs/", 9900, 22.0),
    ("best home office chairs", "commercial", 0, "/guides/best-ergonomic-chairs/", 6600, 25.0),
    ("best desk for small space", "commercial", 0, "/guides/best-desks-for-small-spaces/", 3600, 17.0),
    ("standing desk vs sitting", "informational", 0, "/guides/standing-vs-sitting-desk/", 5400, 15.0),
    ("is a standing desk worth it", "informational", 0, "/guides/standing-vs-sitting-desk/", 2900, 13.0),
    ("best monitor arms", "commercial", 0, "/guides/best-monitor-arms/", 8100, 21.0),
    ("how to set up a home office", "informational", 0, "/learn/home-office-setup/", 14800, 5.5),
    ("ergonomic desk setup", "informational", 0, "/learn/home-office-setup/", 9900, 6.0),
    ("how to sit at a desk correctly", "informational", 0, "/learn/sit-at-a-desk-correctly/", 6600, 4.5),
    ("correct sitting posture at desk", "informational", 0, "/learn/sit-at-a-desk-correctly/", 4400, 5.0),
    ("how high should my desk be", "informational", 0, "/learn/ergonomic-desk-height/", 8100, 4.0),
    ("standing desk height calculator", "informational", 0, "/learn/ergonomic-desk-height/", 12100, 7.5),
    ("benefits of standing desk", "informational", 0, "/learn/standing-desk-benefits/", 9900, 3.5),
    ("monitor height ergonomics", "informational", 0, "/learn/monitor-height/", 3600, 4.0),
    ("back pain from sitting all day", "informational", 0, "/learn/back-pain-at-desk/", 8100, 6.5),
    ("neck pain from computer", "informational", 0, "/learn/neck-strain-tips/", 5400, 8.0),
    ("fennimar", "navigational", 1, "/", 9900, 1.2),
    ("fennimar workspace", "navigational", 1, "/", 2400, 1.1),
    ("fennimar standing desk", "commercial", 1, "/desks/standing-desks/", 3600, 1.6),
    ("fennimar desk review", "informational", 1, "/guides/best-standing-desks/", 1000, 2.8),
    ("fennimar chair", "commercial", 1, "/chairs/ergonomic-chairs/", 2400, 1.5),
    ("fennimar discount code", "transactional", 1, "/", 1600, 2.2),
    ("fennimar shipping", "navigational", 1, "/support/shipping/", 1300, 1.4),
    ("fennimar returns", "navigational", 1, "/support/returns/", 1900, 1.3),
    ("fennimar order status", "navigational", 1, "/support/shipping/", 880, 1.8),
    ("fennimar company", "navigational", 1, "/about/", 480, 1.5),
]
# The long tail: one row per page for every query the tool does not track by name.
_TAIL_VOLUME = {"desks": 9000, "chairs": 8000, "accessories": 5000, "guides": 3200, "learn": 4800, "brand": 700}
_TAIL_INTENT = {"desks": "commercial", "chairs": "commercial", "accessories": "commercial", "guides": "commercial",
                "learn": "informational", "brand": "navigational"}

KEYWORDS = []
for _i, (_t, _intent, _b, _path, _vol, _pos) in enumerate(_KW):
    KEYWORDS.append(dict(text=_t, intent=_intent, branded=bool(_b), path=_path, group=PAGES[PAGE_IDX[_path]][1],
                         volume=_vol, pos0=_pos, tail=False))
for _path, _group, _upd, _dec in PAGES:
    KEYWORDS.append(dict(text="(other queries)", intent=_TAIL_INTENT[_group], branded=_group == "brand", path=_path,
                         group=_group, volume=_TAIL_VOLUME[_group], pos0=1.8 if _group == "brand" else 16.0, tail=True))
K = len(KEYWORDS)
N_TRACKED = len(_KW)

# --------------------------------------------------------------------------------------- helpers --
_t = np.arange(T, dtype=float)


def _ramp(start: float, dur: float) -> np.ndarray:
    return np.clip((_t - start) / dur, 0.0, 1.0)


def _phi(x: np.ndarray) -> np.ndarray:
    return 0.5 * (1.0 + np.vectorize(math.erf)(x / math.sqrt(2.0)))


def mobile_release_effect_cwv() -> np.ndarray:
    """0 to 1 across the release (28-day field data catches up slowly) and back to 0 after the fix."""
    return _ramp(EV["r1"], 28) * (1.0 - _ramp(EV["fix"], 28))


def mobile_release_effect_rank() -> np.ndarray:
    """The ranking effect lags the field data by about two weeks and recovers a few weeks after the fix."""
    return _ramp(EV["r1"] + 14, 21) * (1.0 - _ramp(EV["fix"] + 10, 35))


class Cube:
    """Arrays shaped (keyword, device, country, day), plus the CWV and backlink tables."""

    def __init__(self, seed: int = SEED):
        self.seed = seed
        self.kw = pd.DataFrame(KEYWORDS)
        self.kw["id"] = np.arange(K)
        self.kw["group_idx"] = [[g for g, _ in GROUPS].index(g) for g in self.kw["group"]]
        self.kw["page_idx"] = [PAGE_IDX[p] for p in self.kw["path"]]
        self._build_cube()
        self._build_cwv()
        self._build_backlinks()

    # ------------------------------------------------------------------------------ the main cube --
    def _build_cube(self) -> None:
        ss = np.random.SeedSequence([self.seed, 1])
        rng = np.random.default_rng(ss)
        kw = self.kw
        D, C = len(DEVICES), len(COUNTRIES)
        brand = kw["branded"].to_numpy()
        group = kw["group"].to_numpy()
        intent = kw["intent"].to_numpy()
        path = kw["path"].to_numpy()
        base = kw["pos0"].to_numpy(float)

        # position[k, d, t]: where the keyword ranks on a device, day by day
        dev_off = np.array([0.0, 0.6, 0.3])
        pos = base[:, None, None] + (dev_off[None, :, None] * (~brand)[:, None, None]) + np.zeros((K, D, T))
        drift = np.zeros((K, D, T))
        shock = rng.normal(0.0, 1.0, (K, D, T)) * (0.04 + 0.012 * base)[:, None, None]
        for i in range(1, T):
            drift[:, :, i] = 0.965 * drift[:, :, i - 1] + shock[:, :, i]
        pos += drift

        nb = ~brand
        amp_u1 = np.array([{"learn": 3.4, "guides": 1.0, "chairs": 0.6, "desks": 0.3}.get(g, 0.0) for g in group]) * nb
        pos += (amp_u1[:, None, None] * (_ramp(EV["u1"], 10) * (1.0 - _ramp(EV["u1"] + 32, 70)))[None, None, :])
        guides = (group == "guides") & nb
        target = np.maximum(2.0, base * 0.38)
        pos -= (np.where(guides, base - target, 0.0)[:, None, None] * _ramp(EV["u2"] + 3, 75)[None, None, :])
        pos += (0.4 * nb)[:, None, None] * np.where(_t >= EV["u3"], np.exp(-(_t - EV["u3"]) / 6.0), 0.0)[None, None, :]
        page_decay = np.array([PAGES[i][3] for i in kw["page_idx"]]) * nb
        pos += (page_decay * 4.0)[:, None, None] * _ramp(230, 317)[None, None, :]
        category = np.isin(group, ["desks", "chairs", "accessories"]) & nb
        amp_m = np.where(np.isin(intent, ["commercial", "transactional"]), 2.8, 1.4) * category
        dev_w = np.array([0.0, 1.0, 0.6])
        pos += amp_m[:, None, None] * dev_w[None, :, None] * mobile_release_effect_rank()[None, None, :]
        self.pos = np.clip(pos, 1.0, 60.0)

        # demand
        doy = DATES.dayofyear.to_numpy()
        dow = DATES.dayofweek.to_numpy()
        season = 1.0 + 0.10 * np.cos(2.0 * math.pi * (doy - 15) / 365.0)
        wk = {"informational": [1.05, 1.07, 1.06, 1.04, 0.97, 0.86, 0.90],
              "commercial": [1.03, 1.04, 1.03, 1.02, 0.99, 0.93, 0.96],
              "transactional": [1.02, 1.03, 1.03, 1.02, 1.0, 0.95, 0.97],
              "navigational": [1.04, 1.04, 1.03, 1.01, 0.98, 0.94, 0.96]}
        weekday = np.stack([np.array(wk[i])[dow] for i in intent])                       # (K, T)
        growth = np.where(brand[:, None], 1.0 + 0.0004 * _t[None, :], 1.0 + 0.00028 * _t[None, :])
        decay = 1.0 - (np.array([PAGES[i][3] for i in kw["page_idx"]])[:, None] * 1.0) * _ramp(230, 317)[None, :]
        ar = np.zeros(T)
        eps = rng.normal(0.0, 0.03, T)
        for i in range(1, T):
            ar[i] = 0.6 * ar[i - 1] + eps[i]
        day_noise = np.exp(ar)
        demand = (kw["volume"].to_numpy(float) / 30.0)[:, None] * 2.7 * np.where(brand, 0.4, 1.0)[:, None] * season[None, :] * weekday * growth * decay * day_noise[None, :]

        # who searches, from where
        share_dev = {"learn": [0.30, 0.66, 0.04], "brand": [0.50, 0.46, 0.04]}
        dshare = np.array([share_dev.get(g, [0.50, 0.46, 0.04]) for g in group])         # (K, D)
        cbase = np.array([0.50, 0.16, 0.11, 0.09, 0.08, 0.06])
        cshare = cbase[None, :] * (1.0 + 0.25 * rng.uniform(-1, 1, (K, C)))
        cshare /= cshare.sum(axis=1, keepdims=True)
        coff = rng.normal(0.0, 0.25, (K, C)) + np.array([0.0, -0.1, 0.1, 0.3, 0.4, 1.0])[None, :]
        coff *= np.where(brand, 0.2, 1.0)[:, None]
        pos_cell = np.clip(self.pos[:, :, None, :] + coff[:, None, :, None], 1.0, 80.0)  # (K, D, C, T)

        imp_rate = 0.95 * np.exp(-0.07 * (pos_cell - 1.0))
        expected = (demand[:, None, None, :] * dshare[:, :, None, None] * cshare[:, None, :, None] * imp_rate)
        impressions = rng.poisson(expected).astype(np.int32)
        mult = np.array([{"informational": 0.95, "commercial": 1.0, "transactional": 1.05, "navigational": 1.3}[i] for i in intent])
        mult = mult * np.where(brand, 1.8, 1.0)
        ctr = np.minimum(0.78, 0.30 * pos_cell ** -1.1 * mult[:, None, None, None])
        clicks = rng.binomial(impressions, ctr).astype(np.int32)
        sess_rate = np.array([0.95, 0.90, 0.93])
        sessions = rng.binomial(clicks, sess_rate[None, :, None, None]).astype(np.int32)
        cvr0 = np.array([{"informational": 0.004, "commercial": 0.022, "transactional": 0.045, "navigational": 0.03}[i] for i in intent])
        dev_cvr = np.array([1.2, 0.8, 1.0])
        cwv_hit = 1.0 - 0.12 * (category[:, None, None] * np.array([0.0, 1.0, 0.6])[None, :, None] * mobile_release_effect_cwv()[None, None, :])
        cvr = cvr0[:, None, None] * dev_cvr[None, :, None] * cwv_hit                       # (K, D, T)
        conversions = rng.binomial(sessions, cvr[:, :, None, :]).astype(np.int32)

        self.impressions, self.clicks, self.sessions, self.conversions = impressions, clicks, sessions, conversions
        self.pos_x_impr = pos_cell * impressions

    # ------------------------------------------------------------------------- Core Web Vitals --
    def _build_cwv(self) -> None:
        """Per page, device and day: the 75th percentile of LCP (s), INP (ms) and CLS, from 28-day field data."""
        rng = np.random.default_rng(np.random.SeedSequence([self.seed, 2]))
        P, D = len(PAGES), len(DEVICES)
        grp = np.array(PAGE_GROUP)
        med = {"lcp": {"desktop": 1.30, "mobile": 1.75, "tablet": 1.50},
               "inp": {"desktop": 80.0, "mobile": 125.0, "tablet": 100.0},
               "cls": {"desktop": 0.03, "mobile": 0.055, "tablet": 0.04}}
        sigma = {"lcp": 0.40, "inp": 0.50, "cls": 0.70}
        weak = {  # pages that never pass one metric on mobile: (metric, factor)
            "/chairs/kneeling-chair/": ("lcp", 1.5), "/guides/best-standing-desks/": ("inp", 1.7),
            "/guides/best-ergonomic-chairs/": ("inp", 1.7), "/learn/back-pain-at-desk/": ("cls", 2.2),
            "/desks/walnut-desk/": ("lcp", 1.35), "/desks/standing-desks/": ("inp", 1.3),
            "/accessories/monitor-arms/": ("cls", 1.9)}
        page_jit = {m: rng.uniform(0.88, 1.12, P) for m in med}
        cat = np.isin(grp, ["desks", "chairs", "accessories"])
        reg = mobile_release_effect_cwv()
        dev_w = np.array([0.0, 1.0, 0.6])
        self.cwv = {}
        for m in med:
            arr = np.zeros((P, D, T))
            for di, d in enumerate(DEVICES):
                for pi in range(P):
                    v = med[m][d] * page_jit[m][pi]
                    w = weak.get(PAGES[pi][0])
                    if w and w[0] == m and d != "desktop":
                        v *= w[1]
                    arr[pi, di, :] = v
            per, ph = rng.uniform(120, 220, (P, D, 1)), rng.uniform(0, 2 * math.pi, (P, D, 1))
            noise = 1.0 + 0.03 * np.sin(2 * math.pi * _t[None, None, :] / per + ph)
            arr = arr * noise
            if m == "lcp":
                arr = arr * (1.0 + 0.55 * cat[:, None, None] * dev_w[None, :, None] * reg[None, None, :])
            elif m == "inp":
                arr = arr * (1.0 + 0.20 * cat[:, None, None] * dev_w[None, :, None] * reg[None, None, :])
            else:
                arr = arr + 0.055 * cat[:, None, None] * dev_w[None, :, None] * reg[None, None, :]
            self.cwv[m] = arr * math.exp(0.6745 * sigma[m])                                # p75
        thr = {"lcp": CWV_GOOD["lcp_s"], "inp": CWV_GOOD["inp_ms"], "cls": CWV_GOOD["cls"]}
        self.cwv_pass = {m: self.cwv[m] <= thr[m] for m in thr}
        self.cwv_pass["all"] = self.cwv_pass["lcp"] & self.cwv_pass["inp"] & self.cwv_pass["cls"]
        page_dev_clicks = np.zeros((P, D, T))
        pidx = self.kw["page_idx"].to_numpy()
        per_kw = self.clicks.sum(axis=2)                                                   # (K, D, T)
        for k in range(K):
            page_dev_clicks[pidx[k]] += per_kw[k]
        self.cwv_weight = page_dev_clicks

    # ---------------------------------------------------------------------------------- backlinks --
    def _build_backlinks(self) -> None:
        rng = np.random.default_rng(np.random.SeedSequence([self.seed, 3]))
        G, W = len(GROUPS), N_WEEKS
        w = np.arange(W)
        base_new = np.array([5.0, 4.0, 2.5, 3.0, 7.0, 9.0])
        rate_new = np.repeat(base_new[:, None], W, axis=1)
        u2w = (EV["u2"] - 2) / 7.0
        campaign = 18.0 * np.clip((w - u2w) / 8.0, 0, 1) * (1.0 - 0.55 * np.clip((w - u2w - 20) / 12.0, 0, 1))
        rate_new[3] += campaign
        rate_new *= 1.0 + 0.004 * w[None, :]
        rate_lost = 0.45 * rate_new + np.array([1.0, 1.0, 0.8, 0.5, 2.0, 1.5])[:, None]
        spike_week = int((day_index("2026-03-26") - 2) // 7)
        rate_lost[4, spike_week:spike_week + 2] += 28.0
        new = rng.poisson(rate_new)
        lost = rng.poisson(rate_lost)
        dom_new = rng.binomial(new, 0.62)
        dom_lost = rng.binomial(lost, 0.66)
        rd0 = np.array([310, 260, 150, 120, 420, 380])
        self.bl_new, self.bl_lost = new, lost
        self.rd = rd0[:, None] + np.cumsum(dom_new - dom_lost, axis=1)
        self.rd_start = rd0
        self.week_end = DATES[2 + 7 * np.arange(W) + 6]


@functools.lru_cache(maxsize=2)
def get_cube(seed: int = SEED) -> Cube:
    return Cube(seed)
