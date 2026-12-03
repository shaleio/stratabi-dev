"""Large series in Plotly tiles - no Python lists, never more points than the chart can draw.

Measured: turning every value into a Python object (and
every timestamp into a string) before the figure is built cost 21 s and +1.4 GiB for 5M points;
the browser then received 205 MB. Here:

  * The binder (`core/binder.py`) gives Plotly NumPy arrays; Dash serializes them with orjson.
  * `downsample_figure` keeps at most N points per line trace with MinMaxLTTB (tsdownsample):
    every peak and trough survives, so the overview is faithful.
  * The full-resolution series is spilled once per render to memory-mapped files, so a zoom
    re-downsamples only the visible window from disk instead of holding every series in memory.
    A zoom whose files have expired keeps the overview it has.

Settings: STRATABI_RESAMPLE_DIR (default <tmp>/stratabi-resample), STRATABI_RESAMPLE_MAX_MB
(2048), STRATABI_RESAMPLE_TTL_SECONDS (7200), STRATABI_RESAMPLE_SYNC_MB (64: a larger spill is
written in the background), STRATABI_PLOTLY_AUTO_RESAMPLE (200000: the plain
plotly block downsamples a line trace longer than this).
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

log = logging.getLogger("stratabi.large_data")

GRAPH_TYPE = "sbi-resampled"
DEFAULT_MAX_POINTS = 2000          # per trace; a wide chart is ~1,500-2,500 px
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def auto_threshold() -> int:
    return _env_int("STRATABI_PLOTLY_AUTO_RESAMPLE", 200_000)


def spill_dir() -> Path:
    return Path(os.getenv("STRATABI_RESAMPLE_DIR") or Path(tempfile.gettempdir()) / "stratabi-resample")


# ------------------------------------------------------------------------------ downsampling --
def _as_array(values):
    if isinstance(values, np.ndarray):
        return values
    if isinstance(values, (list, tuple)):
        try:
            arr = np.asarray(values)
        except Exception:  # noqa: BLE001 - ragged / mixed
            return None
        return arr if arr.dtype.kind in "biufM" else None
    return None


_DT_UNITS = ("s", "ms", "us", "ns")


def _x_numeric(x, n: int):
    """(numeric x for the downsampler, kind) - or None when x is categorical. Timestamps are counted
    in their own unit, a view and no copy ("datetime" is nanoseconds; "datetime:s", "datetime:ms" and
    "datetime:us" the others): the binder hands a time column over at its coarsest unit."""
    if x is None:
        return np.arange(n, dtype=np.int64), "index"
    arr = _as_array(x)
    if arr is None or arr.ndim != 1 or len(arr) != n:
        return None
    if arr.dtype.kind == "M":
        unit = np.datetime_data(arr.dtype)[0]
        if unit not in _DT_UNITS:
            arr, unit = arr.astype("datetime64[ns]"), "ns"
        return arr.view(np.int64), "datetime" if unit == "ns" else f"datetime:{unit}"
    if arr.dtype.kind in "biuf":
        return arr.astype(np.float64 if arr.dtype.kind == "f" else np.int64, copy=False), "number"
    return None


def _is_line(trace: dict) -> bool:
    mode = str(trace.get("mode") or "lines")            # Plotly draws long traces as lines by default
    return trace.get("type", "scatter") in ("scatter", "scattergl") and "lines" in mode


def downsample_indices(x: np.ndarray, y: np.ndarray, n_out: int) -> np.ndarray:
    from tsdownsample import MinMaxLTTBDownsampler, NaNMinMaxLTTBDownsampler

    n_out = max(4, int(n_out))
    if len(y) <= n_out:
        return np.arange(len(y))
    y = np.ascontiguousarray(y, dtype=np.float64)
    x = np.ascontiguousarray(x)
    down = NaNMinMaxLTTBDownsampler() if np.isnan(y).any() else MinMaxLTTBDownsampler()
    return down.downsample(x, y, n_out=n_out, parallel=len(y) > 1_000_000)


def downsample_figure(figure: dict, max_points: int, threshold: int | None = None, lines_only: bool = False):
    """Downsample every eligible trace of `figure` (a dict) longer than `threshold` (default
    `max_points`) to `max_points`. Returns (figure, series): series holds the full-resolution,
    x-sorted data per downsampled trace, for zooms; empty when nothing was downsampled."""
    threshold = max_points if threshold is None else threshold
    series = []
    # Traces drawn against the same x array (every series against one time column: the binder hands
    # them one array) share its numeric form, its sort order and, when spilled, its file.
    shared: dict[int, tuple] = {}
    for index, trace in enumerate(figure.get("data") or []):
        if not isinstance(trace, dict) or (lines_only and not _is_line(trace)):
            continue
        if trace.get("type", "scatter") not in ("scatter", "scattergl"):
            continue
        y = _as_array(trace.get("y"))
        if y is None or y.ndim != 1 or y.dtype.kind not in "biuf" or len(y) <= threshold:
            continue
        x_raw = trace.get("x")
        hit = shared.get(id(x_raw)) if isinstance(x_raw, np.ndarray) else None
        if hit is not None and hit[0] is x_raw and len(hit[1]) == len(y):
            _, x_num, kind, order = hit
        else:
            xs = _x_numeric(x_raw, len(y))
            if xs is None:
                continue
            x_num, kind = xs
            order = None
            if len(x_num) > 1 and not np.all(x_num[1:] >= x_num[:-1]):
                order = np.argsort(x_num, kind="stable")
                x_num = x_num[order]
            if isinstance(x_raw, np.ndarray):
                shared[id(x_raw)] = (x_raw, x_num, kind, order)
        y = y.astype(np.float64, copy=False)
        if order is not None:
            y = y[order]
        idx = downsample_indices(x_num, y, max_points)
        trace["x"] = _x_out(x_num[idx], kind)
        trace["y"] = y[idx]
        series.append({"index": index, "x": x_num, "y": y, "kind": kind,
                       "xaxis": str(trace.get("xaxis") or "x"), "n": int(len(y))})
    return figure, series


def downsample_rows(df, x: str, ys: list[str], max_points: int):
    """The rows of `df` an x/y line chart drawn in the browser needs (an external block such as uPlot,
    whose tile sets config.downsample): for each y column, the at most `max_points` rows MinMaxLTTB
    picks against x, all kept together so every row stays whole (a row picked for one series carries
    the others' values too). Ordered by x. `df` itself when it is short enough, or when x or no y
    column is numeric or time (nothing to downsample against)."""
    import pandas as pd
    from stratabi.core.binder import column_values

    n = len(df)
    if n <= max_points or x not in df.columns:
        return df
    xs = _x_numeric(column_values(df[x]), n)
    if xs is None:
        return df
    x_num = xs[0]
    order = None
    if n > 1 and not np.all(x_num[1:] >= x_num[:-1]):
        order = np.argsort(x_num, kind="stable")
        x_num = x_num[order]
    keep = None
    for y in ys:
        if y == x or y not in df.columns:
            continue
        values = df[y]
        if not (pd.api.types.is_numeric_dtype(values) and not pd.api.types.is_bool_dtype(values)):
            continue
        yv = values.to_numpy(dtype="float64", na_value=np.nan)
        if order is not None:
            yv = yv[order]
        idx = downsample_indices(x_num, yv, max_points)
        keep = idx if keep is None else np.union1d(keep, idx)
    if keep is None:
        return df
    rows = order[keep] if order is not None else keep
    return df.iloc[np.sort(rows) if order is None else rows]


def _dt_unit(kind: str) -> str | None:
    """The unit of a datetime kind ("datetime" -> "ns", "datetime:s" -> "s"); None for other kinds."""
    if not isinstance(kind, str) or not kind.startswith("datetime"):
        return None
    unit = kind.partition(":")[2] or "ns"
    return unit if unit in _DT_UNITS else "ns"


def _x_out(x_num: np.ndarray, kind: str):
    unit = _dt_unit(kind)
    if unit:
        from stratabi.core.binder import coarsest_datetimes
        return coarsest_datetimes(np.ascontiguousarray(x_num).view(f"datetime64[{unit}]"))
    return x_num


# ---------------------------------------------------------------------- the zoom: spill + load --
def spill(series: list[dict], owner: str, max_points: int, background: bool | None = None) -> str | None:
    """Keep the full-resolution series for zooms: one directory of .npy files per render, written
    atomically, readable (memory-mapped) by every worker of this task.

    A spill larger than STRATABI_RESAMPLE_SYNC_MB (64) is written in the background: the chart is drawn
    at once, and a zoom that comes before the files are in place keeps the overview (as on a task
    without them). Writing 50M points of two series (1.2 GB) took 18 s of the first render otherwise."""
    if not series:
        return None
    root = spill_dir()
    token = secrets.token_urlsafe(18)
    if background is None:
        size = sum(int(s["y"].nbytes) for s in series) + sum({id(s["x"]): int(s["x"].nbytes) for s in series}.values())
        background = size > _env_int("STRATABI_RESAMPLE_SYNC_MB", 64) * 2**20
    if background:
        threading.Thread(target=_write_spill, args=(root, token, series, owner, max_points),
                         name=f"sbi-spill-{token[:6]}", daemon=True).start()
        return token
    return token if _write_spill(root, token, series, owner, max_points) else None


def _write_spill(root: Path, token: str, series: list[dict], owner: str, max_points: int) -> bool:
    tmp = root / f".{token}.tmp"
    try:
        tmp.mkdir(parents=True, exist_ok=False)
        meta = {"owner": owner or "", "created": time.time_ns(), "max_points": int(max_points), "traces": []}
        written: list = []          # x arrays already saved: traces sharing one x share its file
        for i, s in enumerate(series):
            x_slot = next((j for j, x in written if x is s["x"]), None)
            if x_slot is None:
                np.save(tmp / f"x{i}.npy", s["x"], allow_pickle=False)
                written.append((i, s["x"]))
                x_slot = i
            np.save(tmp / f"y{i}.npy", s["y"], allow_pickle=False)
            meta["traces"].append({"slot": i, "x_slot": x_slot, "index": s["index"], "kind": s["kind"],
                                   "xaxis": s["xaxis"], "n": s["n"]})
        (tmp / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        os.replace(tmp, root / token)
    except OSError as exc:
        log.warning("could not keep the full-resolution series for zooming: %s", exc)
        shutil.rmtree(tmp, ignore_errors=True)
        return False
    prune(keep=token)
    return True


def _created_ns(d: Path) -> int:
    """When a spill was written (from its meta; directory times can tie within a burst)."""
    try:
        return int(json.loads((d / "meta.json").read_text(encoding="utf-8"))["created"])
    except (OSError, ValueError, KeyError, TypeError):
        return int(d.stat().st_mtime * 1e9)


def prune(now: float | None = None, keep: str | None = None) -> None:
    """Drop expired spills, then the oldest, until the directory is under its size cap. `keep`
    (the spill just written) is never dropped by the cap."""
    root = spill_dir()
    if not root.is_dir():
        return
    now = time.time() if now is None else now
    ttl = _env_int("STRATABI_RESAMPLE_TTL_SECONDS", 7200)
    cap = _env_int("STRATABI_RESAMPLE_MAX_MB", 2048) * 2**20
    entries = []
    for d in root.iterdir():
        if not d.is_dir():
            continue
        if d.name.startswith("."):
            # A spill being written (.<token>.tmp). One left by a worker killed mid-write is never
            # renamed: dropped once older than any write takes (an hour, or the TTL if shorter).
            try:
                stale = d.name.endswith(".tmp") and now - d.stat().st_mtime > min(3600, ttl)
            except OSError:
                stale = False
            if stale:
                shutil.rmtree(d, ignore_errors=True)
            continue
        try:
            created = _created_ns(d)
            size = sum(f.stat().st_size for f in d.iterdir())
        except OSError:
            continue
        if now - created / 1e9 > ttl and d.name != keep:
            shutil.rmtree(d, ignore_errors=True)
        else:
            entries.append((created, d.name, size, d))
    total = sum(e[2] for e in entries)
    for created, name, size, d in sorted(entries):
        if total <= cap:
            break
        if name == keep:
            continue
        shutil.rmtree(d, ignore_errors=True)
        total -= size


def load(token: str):
    """(meta, [(x, y), ...]) memory-mapped - or None (unknown, expired, or another task's)."""
    if not isinstance(token, str) or not _TOKEN.match(token):
        return None
    d = spill_dir() / token
    try:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        arrays = [(np.load(d / f"x{t.get('x_slot', t['slot'])}.npy", mmap_mode="r", allow_pickle=False),
                   np.load(d / f"y{t['slot']}.npy", mmap_mode="r", allow_pickle=False)) for t in meta["traces"]]
    except (OSError, ValueError, KeyError):
        return None
    return meta, arrays


def _axis_key(xaxis: str) -> str:
    return "xaxis" + xaxis[1:] if xaxis.startswith("x") else "xaxis"


def _to_num(value, kind: str):
    unit = _dt_unit(kind)
    if unit:
        ns = np.datetime64(str(value).strip().replace(" ", "T"), "ns")
        return (ns if unit == "ns" else ns.astype(f"datetime64[{unit}]")).view(np.int64)
    return float(value)


def window(relayout: dict, xaxis: str, kind: str):
    """The x window a relayout asks for: (lo, hi), "full" for a reset, or None if it does not
    concern this axis (a legend click, a y-only zoom, ...)."""
    key = _axis_key(xaxis)
    if relayout.get(f"{key}.autorange"):
        return "full"
    lo, hi = relayout.get(f"{key}.range[0]"), relayout.get(f"{key}.range[1]")
    if lo is None and isinstance(relayout.get(f"{key}.range"), (list, tuple)) and len(relayout[f"{key}.range"]) == 2:
        lo, hi = relayout[f"{key}.range"]
    if lo is None or hi is None:
        return None
    try:
        lo, hi = _to_num(lo, kind), _to_num(hi, kind)
    except (TypeError, ValueError):
        return None
    return (min(lo, hi), max(lo, hi))


def refine(token: str, relayout: dict, owner: str):
    """New (trace index, x, y) for a zoom, re-downsampled from the full series - or None when
    there is nothing to do (no zoom, unknown token, another user's figure)."""
    if not isinstance(relayout, dict) or not relayout:
        return None
    loaded = load(token)
    if loaded is None:
        return None
    meta, arrays = loaded
    if meta.get("owner", "") != (owner or ""):
        return None
    out = []
    for t, (x, y) in zip(meta["traces"], arrays):
        span = window(relayout, t["xaxis"], t["kind"])
        if span is None:
            continue
        if span == "full":
            lo_i, hi_i = 0, len(x)
        else:
            lo_i = max(0, int(np.searchsorted(x, span[0], side="left")) - 1)    # one point beyond each edge,
            hi_i = min(len(x), int(np.searchsorted(x, span[1], side="right")) + 1)   # so lines reach the frame
        xs, ys = np.asarray(x[lo_i:hi_i]), np.asarray(y[lo_i:hi_i])
        idx = downsample_indices(xs, ys, meta["max_points"]) if len(ys) else np.arange(0)
        out.append((t["index"], _x_out(xs[idx], t["kind"]), ys[idx]))
    return out or None


def current_owner() -> str:
    """Who drew a chart, so only they can zoom into its spilled series. The Developer Edition has
    no sign-in - one developer on their own machine - so every spill belongs to "" (no owner)."""
    return ""


# ------------------------------------------------------------------------------- Dash wiring --
def graph(figure, token: str | None, config: dict, style: dict):
    from dash import dcc

    kwargs = {"figure": figure, "config": config, "style": style}
    if token:
        kwargs["id"] = {"type": GRAPH_TYPE, "token": token}
    return dcc.Graph(**kwargs)


def _register_zoom_callback():
    from dash import MATCH, Input, Output, Patch, callback, ctx
    from dash.exceptions import PreventUpdate

    @callback(
        Output({"type": GRAPH_TYPE, "token": MATCH}, "figure"),
        Input({"type": GRAPH_TYPE, "token": MATCH}, "relayoutData"),
        prevent_initial_call=True,
    )
    def zoom_resampled_graph(relayout):
        token = (ctx.triggered_id or {}).get("token") if isinstance(ctx.triggered_id, dict) else None
        changes = refine(token, relayout, current_owner())
        if not changes:
            raise PreventUpdate
        patch = Patch()
        for index, x, y in changes:
            patch["data"][index]["x"] = x
            patch["data"][index]["y"] = y
        return patch

    return zoom_resampled_graph


try:
    zoom_resampled_graph = _register_zoom_callback()
except Exception:  # noqa: BLE001 - no Dash app context (tools, tests with stand-ins)
    zoom_resampled_graph = None
