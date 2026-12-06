"""The data behind each tile: pure functions from the page inputs to a DataFrame (all synthetic, see model.py).

Every function takes the parsed selection (`Sel`) and reads the same cube, so the cards, tables and charts
add up to one another: for the same inputs, the clicks of the KPI card equal the sum of the landing-page
rows, of the keyword rows (plus the untracked long tail), and of either side of the audience split.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import model

PERIODS = (28, 90, 180)
METRICS = [("lcp", "LCP ≤ 2.5 s"), ("inp", "INP ≤ 200 ms"), ("cls", "CLS ≤ 0.1"), ("all", "All three")]
KPI_KEYS = ["sessions", "clicks", "impressions", "ctr", "position", "conversions"]


class Sel:
    """The page's filters, resolved to index arrays on the cube."""

    def __init__(self, period="90", device="all", country="all", group="all", brand="all", cube=None):
        self.cube = cube or model.get_cube()
        self.days = int(period) if str(period) in {str(p) for p in PERIODS} else 90
        self.device = device if device in model.DEVICES else "all"
        self.country = country if country in model.COUNTRY_LABEL else "all"
        self.group = group if group in model.GROUP_LABEL else "all"
        self.brand = brand if brand in ("branded", "nonbranded") else "all"
        kw = self.cube.kw
        m = np.ones(len(kw), bool)
        if self.group != "all":
            m &= (kw["group"] == self.group).to_numpy()
        if self.brand != "all":
            m &= kw["branded"].to_numpy() == (self.brand == "branded")
        self.k = np.flatnonzero(m)
        self.d = np.array([model.DEVICES.index(self.device)]) if self.device != "all" else np.arange(len(model.DEVICES))
        codes = [c for c, _ in model.COUNTRIES]
        self.c = np.array([codes.index(self.country)]) if self.country != "all" else np.arange(len(codes))

    def with_(self, **kw) -> "Sel":
        args = dict(period=self.days, device=self.device, country=self.country, group=self.group, brand=self.brand, cube=self.cube)
        args.update(kw)
        return Sel(**args)

    # one measure, restricted to the selection: (keyword, device, country, day)
    def get(self, name: str) -> np.ndarray:
        return getattr(self.cube, name)[np.ix_(self.k, self.d, self.c)]

    def daily(self, name: str) -> np.ndarray:
        return self.get(name).sum(axis=(0, 1, 2), dtype=np.float64)


def parse_inputs(p: dict, cube=None) -> Sel:
    return Sel(p.get("period", "90"), p.get("device", "all"), p.get("country", "all"), p.get("group", "all"),
               p.get("brand", "all"), cube=cube)


def _win(days: int, back: int = 0) -> slice:
    return slice(model.T - days - back, model.T - back)


def _totals(sel: Sel, sl: slice) -> dict:
    out = {n: float(sel.daily(n)[sl].sum()) for n in ("impressions", "clicks", "sessions", "conversions", "pos_x_impr")}
    out["position"] = out["pos_x_impr"] / out["impressions"] if out["impressions"] else float("nan")
    out["ctr"] = 100.0 * out["clicks"] / out["impressions"] if out["impressions"] else 0.0
    return out


def _rel(cur: float, prev: float) -> float:
    return 100.0 * (cur - prev) / prev if prev else float("nan")


def _day_str(idx) -> list:
    return [d.strftime("%Y-%m-%d") for d in model.DATES[idx]]


# ------------------------------------------------------------------------------------------- KPIs --
def _arrow(x: float) -> str:
    return "▲" if x > 0 else "▼" if x < 0 else "■"


def kpis(sel: Sel) -> pd.DataFrame:
    cur, prev = _totals(sel, _win(sel.days)), _totals(sel, _win(sel.days, sel.days))
    row = {"days": sel.days}
    for k in ("sessions", "clicks", "impressions", "conversions"):
        d = _rel(cur[k], prev[k])
        row[k], row[k + "_prev"] = cur[k], prev[k]
        row[k + "_txt"] = f"{cur[k]:,.0f}"
        row[k + "_delta"] = "no prior period" if d != d else f"{_arrow(d)} {abs(d):.1f}%"
        row[k + "_cls"] = "md-badge-muted" if d != d or abs(d) < 0.5 else "md-badge-ok" if d > 0 else "md-badge-bad"
    d = cur["ctr"] - prev["ctr"]
    row.update(ctr=cur["ctr"], ctr_prev=prev["ctr"], ctr_txt=f"{cur['ctr']:.2f}%",
               ctr_delta=f"{_arrow(d)} {abs(d):.2f} pp", ctr_cls="md-badge-muted" if abs(d) < 0.005 else "md-badge-ok" if d > 0 else "md-badge-bad")
    d = cur["position"] - prev["position"]
    ok = d == d
    row.update(position=cur["position"], position_prev=prev["position"],
               position_txt=f"{cur['position']:.1f}" if ok else "—",
               position_delta=f"{_arrow(d)} {abs(d):.1f}" if ok else "no data",
               position_cls="md-badge-muted" if not ok or abs(d) < 0.05 else "md-badge-ok" if d < 0 else "md-badge-bad")
    return pd.DataFrame([row])


# ------------------------------------------------------------------------------------ trend lines --
def trend(sel: Sel) -> pd.DataFrame:
    clicks = sel.daily("clicks")
    sessions = sel.daily("sessions")
    avg7 = pd.Series(clicks).rolling(7, min_periods=1).mean().to_numpy()
    return pd.DataFrame({"date": _day_str(slice(None)), "clicks": clicks.astype(int), "clicks_7d": avg7.round(1),
                         "sessions": sessions.astype(int)})


def _weekly(daily: np.ndarray) -> np.ndarray:
    return daily[2:2 + 7 * model.N_WEEKS].reshape(model.N_WEEKS, 7).sum(axis=1)


def _week_ends() -> list:
    return [d.strftime("%Y-%m-%d") for d in model.get_cube().week_end]


def groups(sel: Sel) -> pd.DataFrame:
    """Weekly clicks by page group (the page-group filter, if set, leaves one group)."""
    rows = []
    kw = sel.cube.kw
    for gid, label in model.GROUPS:
        if sel.group not in ("all", gid):
            continue
        part = sel.with_(group=gid)
        w = _weekly(part.daily("clicks")) if len(part.k) else np.zeros(model.N_WEEKS)
        rows.append(pd.DataFrame({"week_end": _week_ends(), "group": label, "clicks": w.astype(int)}))
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame({"week_end": [], "group": [], "clicks": []})


# ----------------------------------------------------------------------------------------- keywords --
def _per_kw(sel: Sel, name: str, sl: slice) -> pd.Series:
    arr = sel.get(name)[..., sl].sum(axis=(1, 2, 3), dtype=np.float64)
    return pd.Series(arr, index=sel.k)


def keywords(sel: Sel, tracked_only: bool = True) -> pd.DataFrame:
    kw = sel.cube.kw
    cur, prev, now, then = _win(sel.days), _win(sel.days, sel.days), _win(7), _win(7, sel.days)

    def rank(sl):
        i, p = _per_kw(sel, "impressions", sl), _per_kw(sel, "pos_x_impr", sl)
        return (p / i.where(i > 0)).astype(float)

    df = kw.loc[sel.k, ["text", "intent", "branded", "path", "volume", "tail"]].copy()
    df["clicks"] = _per_kw(sel, "clicks", cur).astype(int)
    df["impressions"] = _per_kw(sel, "impressions", cur).astype(int)
    df["rank_now"], df["rank_then"] = rank(now), rank(then)
    if tracked_only:
        df = df[~df["tail"]]
    chg = df["rank_then"] - df["rank_now"]
    df["rank_change"] = chg.round(1)
    df["movement"] = [("new" if c != c and n == n else "–" if c != c or abs(c) < 0.5 else f"{_arrow(c)} {abs(c):.1f}")
                      for c, n in zip(chg, df["rank_now"])]
    out = pd.DataFrame({
        "keyword": df["text"].to_numpy(), "intent": df["intent"].str.capitalize().to_numpy(),
        "type": np.where(df["branded"], "Branded", "Non-branded"), "page": df["path"].to_numpy(),
        "volume": df["volume"].to_numpy(), "clicks": df["clicks"].to_numpy(), "impressions": df["impressions"].to_numpy(),
        "rank_then": df["rank_then"].round(1).to_numpy(), "rank_now": df["rank_now"].round(1).to_numpy(),
        "rank_change": df["rank_change"].to_numpy(), "movement": df["movement"].to_numpy()})
    return out.sort_values("clicks", ascending=False, ignore_index=True)


# -------------------------------------------------------------------------------------------- pages --
def _per_page(sel: Sel, name: str, sl: slice) -> np.ndarray:
    kw = sel.cube.kw
    vals = sel.get(name)[..., sl].sum(axis=(1, 2, 3), dtype=np.float64)
    out = np.zeros(len(model.PAGES))
    np.add.at(out, kw["page_idx"].to_numpy()[sel.k], vals)
    return out


def pages(sel: Sel, limit: int | None = 12) -> pd.DataFrame:
    cur, prev = _win(sel.days), _win(sel.days, sel.days)
    clicks, pclicks = _per_page(sel, "clicks", cur), _per_page(sel, "clicks", prev)
    impr, pxi = _per_page(sel, "impressions", cur), _per_page(sel, "pos_x_impr", cur)
    conv = _per_page(sel, "conversions", cur)
    df = pd.DataFrame({
        "page": model.PAGE_PATH, "group": [model.GROUP_LABEL[g] for g in model.PAGE_GROUP], "clicks": clicks.astype(int),
        "change_pct": [round(_rel(c, p), 1) for c, p in zip(clicks, pclicks)],
        "impressions": impr.astype(int), "ctr_pct": np.where(impr > 0, 100.0 * clicks / np.maximum(impr, 1), 0.0).round(2),
        "position": np.where(impr > 0, pxi / np.maximum(impr, 1), np.nan).round(1), "conversions": conv.astype(int)})
    df = df[df["clicks"] > 0].sort_values("clicks", ascending=False, ignore_index=True)
    return df if limit is None else df.head(limit)


def decay(sel: Sel, limit: int = 10) -> pd.DataFrame:
    """Pages losing clicks: the last 90 days against the 90 before them (the period input does not apply)."""
    s = sel.with_(period=90)
    cur, prev = _win(90), _win(90, 90)
    c, p = _per_page(s, "clicks", cur), _per_page(s, "clicks", prev)
    pos_c = _per_page(s, "pos_x_impr", cur) / np.maximum(_per_page(s, "impressions", cur), 1)
    pos_p = _per_page(s, "pos_x_impr", prev) / np.maximum(_per_page(s, "impressions", prev), 1)
    change = np.array([_rel(a, b) for a, b in zip(c, p)])
    df = pd.DataFrame({"page": model.PAGE_PATH, "group": [model.GROUP_LABEL[g] for g in model.PAGE_GROUP],
                       "clicks_90d": c.astype(int), "lost_clicks": (p - c).astype(int), "change_pct": change.round(1),
                       "position_shift": (pos_c - pos_p).round(1), "last_updated": [x[2] for x in model.PAGES]})
    df = df[(p >= 30) & (change <= -8.0)].copy()
    df["status"] = np.where(df["change_pct"] <= -20.0, "Decaying", "Watch")
    return df.sort_values("lost_clicks", ascending=False, ignore_index=True).head(limit)


# ----------------------------------------------------------------------------------------- audience --
def audience(sel: Sel) -> pd.DataFrame:
    """Clicks by device and by country. Each split ignores its own filter, so a single device or country
    still shows the whole split."""
    cur, prev = _win(sel.days), _win(sel.days, sel.days)
    rows = []
    s_dev = sel.with_(device="all")
    for i, d in enumerate(model.DEVICES):
        part = s_dev.with_(device=d)
        rows.append(("device", d.capitalize(), part.daily("clicks")[cur].sum(), part.daily("clicks")[prev].sum()))
    s_cty = sel.with_(country="all")
    for code, name in model.COUNTRIES:
        part = s_cty.with_(country=code)
        rows.append(("country", name, part.daily("clicks")[cur].sum(), part.daily("clicks")[prev].sum()))
    df = pd.DataFrame(rows, columns=["dimension", "label", "clicks", "prev"])
    df["share_pct"] = df.groupby("dimension")["clicks"].transform(lambda x: 100.0 * x / x.sum() if x.sum() else 0.0).round(1)
    df["change_pct"] = [round(_rel(a, b), 1) for a, b in zip(df["clicks"], df["prev"])]
    df["clicks"] = df["clicks"].astype(int)
    return df.drop(columns="prev")


# ------------------------------------------------------------------------------- Core Web Vitals --
def _page_mask(sel: Sel) -> np.ndarray:
    return np.array([sel.group in ("all", g) for g in model.PAGE_GROUP])


def cwv_now(sel: Sel) -> pd.DataFrame:
    """Share of visits on pages whose 75th percentile is in the good range, by device and metric."""
    cube, pm, sl = sel.cube, _page_mask(sel), _win(sel.days)
    rows = []
    for di in sel.d:
        w = cube.cwv_weight[pm][:, di, sl]
        tot = w.sum()
        for key, label in METRICS:
            ok = (cube.cwv_pass[key][pm][:, di, sl] * w).sum()
            rows.append((model.DEVICES[di].capitalize(), label, round(100.0 * ok / tot, 1) if tot else 0.0))
    return pd.DataFrame(rows, columns=["device", "metric", "pass_pct"])


def cwv_rank(sel: Sel) -> pd.DataFrame:
    """Weekly, mobile: the share of visits passing each vital, beside the average position on mobile and desktop."""
    cube, pm = sel.cube, _page_mask(sel)
    mob = model.DEVICES.index("mobile")
    out = {"week_end": _week_ends()}
    w = cube.cwv_weight[pm][:, mob, :].sum(axis=0)
    wk = _weekly(w)
    for key in ("lcp", "inp", "cls"):
        num = _weekly((cube.cwv_pass[key][pm][:, mob, :] * cube.cwv_weight[pm][:, mob, :]).sum(axis=0))
        out[key + "_pass"] = np.round(100.0 * num / np.maximum(wk, 1), 1)
    for dev in ("mobile", "desktop"):
        s = sel.with_(device=dev)
        i, p = _weekly(s.daily("impressions")), _weekly(s.daily("pos_x_impr"))
        out["pos_" + dev] = np.round(p / np.maximum(i, 1), 2)
    return pd.DataFrame(out)


# --------------------------------------------------------------------------------------- backlinks --
def backlinks(sel: Sel) -> pd.DataFrame:
    cube = sel.cube
    gi = [i for i, (g, _) in enumerate(model.GROUPS) if sel.group in ("all", g)]
    return pd.DataFrame({"week_end": _week_ends(), "new_links": cube.bl_new[gi].sum(axis=0),
                         "lost_links": -cube.bl_lost[gi].sum(axis=0), "referring_domains": cube.rd[gi].sum(axis=0)})


BUILDERS = {
    "kpi_sessions": kpis, "kpi_clicks": kpis, "kpi_impressions": kpis, "kpi_ctr": kpis, "kpi_position": kpis,
    "kpi_conversions": kpis, "trend": trend, "groups": groups,
    "keywords": keywords, "pages": pages, "decay": decay, "audience": audience, "cwv_now": cwv_now,
    "cwv_rank": cwv_rank, "backlinks": backlinks,
}
