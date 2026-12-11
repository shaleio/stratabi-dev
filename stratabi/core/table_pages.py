# stratabi/core/table_pages.py
"""Tables over results too long to send to the browser at once.

AG Grid keeps every row it is given in the browser; a million rows was 97 MB on the wire and +0.8 GiB on
the server in StrataBI's own stress test. A table whose result has more rows than its
max_rows (STRATABI_TABLE_MAX_ROWS, 100,000) is therefore not loaded at all: the runner hands the block a
big_results.PagedResult, the block draws AG Grid with its infinite row model, and the grid asks for the
rows it shows as the viewer pages. Each request is answered here, from S3: the parts and row groups that
hold those rows, only the columns the table shows (core/big_results.read_rows; row groups and footers are
cached per process, STRATABI_TABLE_PAGE_CACHE_MB, 256).

Sorting and filtering are off in this mode: they would need every row. Sort and filter in the query.

Who may read what: the request names the tile and the run. The tile comes from the dashboard config the
browser holds, as for any tile call (the SDK has no sign-in or RBAC and serves 127.0.0.1 only);
the run id is only ever the sort key under the partition the server derives itself (deployment, dashboard,
runtime session, tile), as for a poll (runner.tile_run). A cache tile reads its own cache_s3_uri.
"""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict

log = logging.getLogger("stratabi.table_pages")

GRID_TYPE = "sbi-paged-table"
MAX_PAGE_ROWS = 5_000


class PageError(Exception):
    """The rows cannot be served (no such run any more, not allowed): the grid shows none."""


def grid_id(tile_id: str, run_id: str) -> dict:
    return {"type": GRID_TYPE, "tile_id": str(tile_id), "run": str(run_id or "")}


_sources: OrderedDict = OrderedDict()
_sources_lock = threading.Lock()


def _remember(key, make):
    with _sources_lock:
        hit = _sources.get(key)
        if hit is not None:
            _sources.move_to_end(key)
            return hit
    value = make()
    with _sources_lock:
        _sources[key] = value
        while len(_sources) > 256:
            _sources.popitem(last=False)
    return value


def _single(bucket: str, key: str, status: dict | None = None):
    import pyarrow.parquet as pq
    from stratabi.core import big_results, s3_loader

    source = s3_loader.S3RangeFile(s3_loader.s3, bucket, key)
    parquet_file = pq.ParquetFile(source)
    return big_results.single_source(bucket, key, source.size, parquet_file.metadata.num_rows,
                                     parquet_file.schema_arrow.names, status)


def source_for(tile: dict, dashboard_key: str, runtime_session_id: str | None, run: str):
    """Where the rows of this tile's run are (a big_results.ResultSource)."""
    from stratabi.core import big_results, runner, s3_loader

    exec_cfg = tile.get("exec") or {}
    if exec_cfg.get("type") == "cache":
        bucket, key = s3_loader.parse_s3_location(exec_cfg.get("cache_s3_uri") or "")
        return _single(bucket, key)
    row = runner.tile_run(tile, dashboard_key, runtime_session_id, run)
    if not isinstance(row, dict) or str(row.get("status") or "").upper() != "SUCCEEDED" or not row.get("result_s3_key"):
        raise PageError("This run's rows are no longer available: reload the tile.")
    tag = (dashboard_key, runtime_session_id, tile.get("id"), run, row.get("execution_id"), row.get("updated_at"))
    if big_results.layout_of(row) == big_results.LAYOUT_PREFIX:
        return _remember(tag, lambda: big_results.prefix_source(row))
    bucket = row.get("system_bucket") or s3_loader.get_system_bucket()
    return _remember(tag, lambda: _single(bucket, str(row["result_s3_key"]), row))


def rows_for_grid(table, column_defs) -> list[dict]:
    """Arrow rows as the table block sends them: dates written in their column's format."""
    from stratabi.blocks.table import _format_dates, date_formats
    from stratabi.core import exact

    if table is None:
        return []
    # Dates first: a column of nanoseconds formatted as a date is long, and no id.
    df, _ = exact.for_browser(_format_dates(exact.frame(table), date_formats(column_defs)))
    return df.to_dict("records")


def serve(tile: dict, dashboard_key: str, runtime_session_id: str | None, run: str, start, end) -> dict:
    """AG Grid's answer for rows [start, end) of the tile's run: {"rowData", "rowCount"}."""
    from stratabi.core import big_results
    from stratabi.core.projection import columns_for_block

    try:
        start = max(0, int(start or 0))
        end = int(end if end is not None else start + 100)
    except (TypeError, ValueError):
        raise PageError("Bad row request.") from None
    end = min(max(start, end), start + MAX_PAGE_ROWS)
    source = source_for(tile, dashboard_key, runtime_session_id, run)
    block = tile.get("block") or {}
    columns = big_results.projected(source.names, columns_for_block(block))
    table = big_results.read_rows(source, columns, start, end)
    return {"rowData": rows_for_grid(table, ((block.get("config") or {}).get("column_defs"))),
            "rowCount": source.rows}


def _tile(config: dict | None, tile_id: str) -> dict | None:
    for tile in (config or {}).get("layout") or []:
        if isinstance(tile, dict) and tile.get("id") == tile_id:
            return tile
    return None


def _register_callback():
    from dash import MATCH, Input, Output, State, callback, ctx

    @callback(
        Output({"type": GRID_TYPE, "tile_id": MATCH, "run": MATCH}, "getRowsResponse"),
        Input({"type": GRID_TYPE, "tile_id": MATCH, "run": MATCH}, "getRowsRequest"),
        State("dashboard-config-store", "data"),
        State("active-dashboard-key-store", "data"),
        State("dashboard-runtime-session-store", "data"),
        prevent_initial_call=True,
    )
    def paged_table_rows(request, config, active_dashboard, runtime_session):
        ident = ctx.triggered_id if isinstance(ctx.triggered_id, dict) else {}
        tile = _tile(config, ident.get("tile_id"))
        request = request if isinstance(request, dict) else {}
        if tile is None:
            return {"rowData": [], "rowCount": 0}
        dashboard_key = (config or {}).get("_dashboard_key") or active_dashboard or "default"
        session = (runtime_session or {}).get("runtime_session_id") if isinstance(runtime_session, dict) else None
        try:
            return serve(tile, dashboard_key, session, ident.get("run") or "", request.get("startRow"),
                         request.get("endRow"))
        except Exception as exc:  # noqa: BLE001 - never a 500: the grid shows no rows, the log says why
            log.warning("paged table %s: %s: %s", ident.get("tile_id"), type(exc).__name__, exc)
            return {"rowData": [], "rowCount": 0}

    return paged_table_rows


try:
    paged_table_rows = _register_callback()
except Exception:  # noqa: BLE001 - no Dash (tools, tests with stand-ins)
    paged_table_rows = None
