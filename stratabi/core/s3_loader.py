# stratabi/core/s3_loader.py

from __future__ import annotations

import io
import json
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta, date
from io import BytesIO, StringIO
from typing import Any
import boto3
import pandas as pd
import base64
from urllib.parse import urlparse

from boto3.dynamodb.conditions import Key
from botocore.config import Config
from dash import html

from stratabi.core import exact
from stratabi.core.config import config


logger = logging.getLogger(__name__)

# Room for the parallel ranged reads of a column read (S3RangeFile.prefetch) from several request
# threads at once; botocore's default pool is 10 connections.
s3 = boto3.client("s3", config=Config(max_pool_connections=32))

# dynamodb resource is created lazily (not at import) with an explicit region so
# importing this module — and anything that imports it, e.g. stratabi.core.runner —
# never raises NoRegionError, and a .env with only AWS_REGION resolves. See N7/N12.
_dynamodb = None


def _get_dynamodb():
    global _dynamodb
    if _dynamodb is None:
        from stratabi.core.config import aws_region
        _dynamodb = boto3.resource("dynamodb", region_name=aws_region())
    return _dynamodb


# ---------------------------------------------------------------------
# Environment / core config
# ---------------------------------------------------------------------

def get_system_bucket() -> str:
    bucket = os.getenv("STRATABI_SYSTEM_BUCKET") or getattr(config, "BUCKET", None)
    if not bucket:
        raise RuntimeError("STRATABI_SYSTEM_BUCKET is not configured.")
    return bucket


def get_dashboard_prefix() -> str:
    return os.getenv(
        "STRATABI_DASHBOARD_PREFIX",
        getattr(config, "DASHBOARD_PREFIX", "analyst/dashboards"),
    ).strip("/")


def get_module_prefix() -> str:
    return os.getenv("STRATABI_MODULE_PREFIX", "analyst/modules").strip("/")


def current_year_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y_%m")

def slugify(name: str) -> str:
    s = name.lower().strip()
    s = re.sub(r"[^a-z0-9]+", "_", s)
    return s.strip("_")


def _get_table(env_var_name: str):
    table_name = os.getenv(env_var_name)
    if not table_name:
        return None
    return _get_dynamodb().Table(table_name)

def parse_s3_location(location: str, default_bucket: str | None = None) -> tuple[str, str]:
    """
    Accept either:
      - s3://bucket/key
      - key/inside/default/bucket

    Returns:
      (bucket, key)
    """

    if not location:
        raise ValueError("S3 location is required.")

    if location.startswith("s3://"):
        parsed = urlparse(location)

        bucket = parsed.netloc
        key = parsed.path.lstrip("/")

        if not bucket or not key:
            raise ValueError(f"Invalid S3 URI: {location}")

        return bucket, key

    bucket = default_bucket or get_system_bucket()
    key = location.lstrip("/")

    if not bucket:
        raise ValueError("No default S3 bucket configured.")

    if not key:
        raise ValueError("S3 key is required.")

    return bucket, key


def s3_uri(bucket: str, key: str) -> str:
    return f"s3://{bucket}/{key.lstrip('/')}"

# ---------------------------------------------------------------------
# Generic S3 loaders
# ---------------------------------------------------------------------

def load_json_from_s3(location: str, bucket: str | None = None) -> dict[str, Any]:
    resolved_bucket, key = parse_s3_location(location, bucket)
    obj = s3.get_object(Bucket=resolved_bucket, Key=key)
    return json.loads(obj["Body"].read().decode("utf-8"))


def load_text_from_s3(location: str, bucket: str | None = None) -> str:
    resolved_bucket, key = parse_s3_location(location, bucket)
    obj = s3.get_object(Bucket=resolved_bucket, Key=key)
    return obj["Body"].read().decode("utf-8")


def load_bytes_from_s3(location: str, bucket: str | None = None) -> bytes:
    resolved_bucket, key = parse_s3_location(location, bucket)
    obj = s3.get_object(Bucket=resolved_bucket, Key=key)
    return obj["Body"].read()


def load_dataframe_from_s3(location: str, bucket: str | None = None, columns: list[str] | None = None, *,
                           page_rows: int | None = None, trace_filters=None, status: dict | None = None):
    """A CSV or parquet result as a DataFrame.

    columns: the columns the caller reads (core/projection.py). From a parquet result only those
    are downloaded and loaded; the rest are skipped. CSV is always read whole (every byte has to
    be parsed to find the columns). STRATABI_COLUMN_PROJECTION=0 reads every column.

    A parquet object of STRATABI_BIG_RESULT_MB (64) or more is read through pyarrow's dataset
    reader after a memory check (core/big_results.py); trace_filters (projection.figure_filters)
    then skip the rows a chart's filters rule out. page_rows (a table): a parquet result with more
    rows than that comes back as a big_results.PagedResult, nothing loaded, for the grid to page.
    A result read whole is checked against the task's free memory first, by its size.
    """
    from stratabi.core import big_results

    resolved_bucket, key = parse_s3_location(location, bucket)
    lower_key = key.lower()
    projection = column_projection_enabled()

    if lower_key.endswith(".parquet") and ((columns and projection) or page_rows):
        try:
            return _read_parquet_result(resolved_bucket, key, columns if projection else None,
                                        page_rows=page_rows, trace_filters=trace_filters, status=status)
        except big_results.BigResultError:
            raise
        except _WholeRead:
            pass
        except Exception as e:  # noqa: BLE001 — the whole-object read below still works
            logger.warning("Column read of %s failed (%s: %s); reading the whole object",
                           s3_uri(resolved_bucket, key), type(e).__name__, e)

    obj = s3.get_object(Bucket=resolved_bucket, Key=key)
    size = obj.get("ContentLength")
    size = size if isinstance(size, int) and not isinstance(size, bool) else 0

    if lower_key.endswith(".parquet") and projection and size >= big_results.big_result_bytes():
        _close(obj)
        return big_results.load_single(resolved_bucket, key, size, None, trace_filters=trace_filters)

    if not lower_key.endswith((".csv", ".parquet")):
        _close(obj)
        raise ValueError(f"Unsupported dataframe format for S3 location: {s3_uri(resolved_bucket, key)}")
    est = big_results.whole_read_estimate(size, "csv" if lower_key.endswith(".csv") else "parquet")
    # A module that cut the result says so in a Parquet footer (strata.truncated, with the reason) and in
    # its status row (runner.load_for_block); an object written in one PUT may also carry S3 user metadata
    # (x-amz-meta-strata-truncated), read here as a fallback. The tile shows the cut.
    cut = big_results.cut_from_metadata(obj.get("Metadata"))
    try:
        with big_results.check_and_reserve(est):   # held until the frame exists: parsing is the peak
            if lower_key.endswith(".csv"):
                text = StringIO(obj["Body"].read().decode("utf-8"))
                return big_results.mark_cut(exact.reread_csv(pd.read_csv(text), text), cut)
            body = obj["Body"].read()
            df = exact.reread_parquet(pd.read_parquet(BytesIO(body)), BytesIO(body), lambda: _arrow_schema(body))
            return big_results.mark_cut(df, _footer_cut(body) or cut)
    except big_results.ResultTooLarge:              # refused before a byte of the body was read
        _close(obj)
        raise


def _arrow_schema(body: bytes):
    import pyarrow.parquet as pq

    return pq.read_schema(BytesIO(body))


def _footer_cut(body: bytes):
    """The cut marker in a Parquet object's footer key-value metadata, or None."""
    from stratabi.core import big_results
    try:
        import pyarrow.parquet as pq
        return big_results.cut_from_metadata(pq.ParquetFile(BytesIO(body)).metadata.metadata)
    except Exception:  # noqa: BLE001 - no readable footer here: the frame already loaded
        return None


class _WholeRead(Exception):
    """No column of the request is in the object: read it whole, as before."""


def _close(obj) -> None:
    try:
        obj["Body"].close()
    except Exception:  # noqa: BLE001
        pass


def _read_parquet_result(bucket: str, key: str, columns, *, page_rows=None, trace_filters=None,
                         status: dict | None = None):
    """A parquet object read by its footer first (the first GET, its last MiB): a PagedResult for a
    table with more rows than it sends, the dataset reader for a big object, else only the bound
    columns' bytes (read_parquet_columns). Raises _WholeRead when the object has none of them."""
    import pyarrow.parquet as pq
    from stratabi.core import big_results

    source = S3RangeFile(s3, bucket, key)
    parquet_file = pq.ParquetFile(source)
    meta, schema = parquet_file.metadata, parquet_file.schema_arrow
    cut = big_results.cut_from_metadata(meta.metadata)       # the module's marker, in the footer
    if page_rows and meta.num_rows > page_rows:
        keep = big_results.projected(schema.names, columns)
        return big_results.mark_cut(big_results.PagedResult(
            big_results.single_source(bucket, key, source.size, meta.num_rows, schema.names, status,
                                      etag=source.etag), keep), cut)
    if source.size >= big_results.big_result_bytes():
        return big_results.load_single(bucket, key, source.size, columns, trace_filters=trace_filters,
                                       metadata=meta, schema=schema)
    if not columns:
        raise _WholeRead()
    df = _read_columns(source, parquet_file, bucket, key, columns)
    if df is None:
        raise _WholeRead()
    return big_results.mark_cut(df, cut)


# ---------------------------------------------------------------------
# Column projection: download only the columns a block reads
# ---------------------------------------------------------------------

_TAIL_BYTES = 1 << 20      # first GET: the object's last 1 MiB - all of a small result, and the
                           # parquet footer (schema + where each column's bytes are) of a big one
_PART_BYTES = 8 << 20      # column bytes come in parallel ranged GETs of at most 8 MiB
_GAP_BYTES = 1 << 16       # column chunks closer than 64 KiB are fetched as one range
_FETCH_THREADS = 4


def column_projection_enabled() -> bool:
    return os.getenv("STRATABI_COLUMN_PROJECTION", "1").strip().lower() not in ("0", "false", "off", "no")


class S3RangeFile(io.RawIOBase):
    """A read-only, seekable file over one S3 object that downloads only what is read.

    The first GET takes the object's tail (the whole object when it is small); `prefetch`
    downloads byte ranges ahead, in parallel; any other read is one ranged GET. Every GET after
    the first names the first one's ETag (IfMatch), so an object replaced mid-read fails instead
    of mixing two versions. Needs nothing beyond s3:GetObject.
    """

    def __init__(self, client, bucket: str, key: str, tail_bytes: int = _TAIL_BYTES):
        super().__init__()
        self._client, self._bucket, self._key = client, bucket, key
        resp = client.get_object(Bucket=bucket, Key=key, Range=f"bytes=-{tail_bytes}")
        body = resp["Body"].read()
        content_range = str(resp.get("ContentRange") or "")  # "bytes 1024-2047/2048"
        # A store that ignores Range answers with the whole object and no Content-Range.
        self.size = int(content_range.rsplit("/", 1)[1]) if "/" in content_range else len(body)
        self._etag = resp.get("ETag")
        self.etag = str(self._etag or "")
        self._tail_start = self.size - len(body)
        self._segments: list[tuple[int, bytes]] = [(self._tail_start, body)]  # sorted, disjoint
        self._pos = 0
        self._lock = threading.Lock()
        self.requests, self.bytes_fetched = 1, len(body)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: self.size}[whence]
        self._pos = max(0, base + offset)
        return self._pos

    def read(self, size: int | None = -1) -> bytes:
        end = self.size if size is None or size < 0 else min(self.size, self._pos + size)
        data = self._read(self._pos, end) if end > self._pos else b""
        self._pos += len(data)
        return data

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, buffer) -> int:
        data = self.read(len(buffer))
        memoryview(buffer).cast("B")[:len(data)] = data
        return len(data)

    def prefetch(self, ranges) -> None:
        """Download the byte ranges [start, end) now, in parallel parts, so reading them later
        costs no request."""
        parts = []
        for start, end in _coalesce(ranges, self._tail_start):
            parts.extend((s, min(end, s + _PART_BYTES)) for s in range(start, end, _PART_BYTES))
        if not parts:
            return
        with ThreadPoolExecutor(max_workers=min(_FETCH_THREADS, len(parts))) as pool:
            fetched = list(pool.map(lambda part: (part[0], self._get(*part)), parts))
        self._segments = sorted(self._segments + fetched, key=lambda seg: seg[0])

    def _get(self, start: int, end: int) -> bytes:
        kwargs = {"Bucket": self._bucket, "Key": self._key, "Range": f"bytes={start}-{end - 1}"}
        if self._etag:
            kwargs["IfMatch"] = self._etag
        data = self._client.get_object(**kwargs)["Body"].read()
        if len(data) != end - start:
            raise OSError(f"{s3_uri(self._bucket, self._key)}: asked for bytes {start}-{end - 1}, "
                          f"got {len(data)} bytes")
        with self._lock:
            self.requests += 1
            self.bytes_fetched += len(data)
        return data

    def _read(self, start: int, end: int) -> bytes:
        pieces, pos = [], start
        for seg_start, data in self._segments:
            seg_end = seg_start + len(data)
            if seg_end <= pos:
                continue
            if seg_start >= end:
                break
            if seg_start > pos:
                pieces.append(self._get(pos, seg_start))
                pos = seg_start
            stop = min(end, seg_end)
            pieces.append(memoryview(data)[pos - seg_start:stop - seg_start])
            pos = stop
            if pos >= end:
                break
        if pos < end:
            pieces.append(self._get(pos, end))
        return b"".join(pieces)


def _coalesce(ranges, limit: int) -> list[tuple[int, int]]:
    """Ranges clipped to [0, limit), sorted, with neighbours closer than _GAP_BYTES merged."""
    merged: list[list[int]] = []
    for start, end in sorted((max(0, s), min(e, limit)) for s, e in ranges):
        if start >= end:
            continue
        if merged and start <= merged[-1][1] + _GAP_BYTES:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(s, e) for s, e in merged]


def _leaf_count(arrow_type) -> int:
    """How many parquet leaf columns one arrow field is stored as."""
    import pyarrow as pa

    if isinstance(arrow_type, pa.ExtensionType):
        return _leaf_count(arrow_type.storage_type)
    if pa.types.is_struct(arrow_type):
        return sum(_leaf_count(arrow_type.field(i).type) for i in range(arrow_type.num_fields))
    if pa.types.is_map(arrow_type):
        return _leaf_count(arrow_type.key_type) + _leaf_count(arrow_type.item_type)
    if pa.types.is_list(arrow_type) or pa.types.is_large_list(arrow_type) or pa.types.is_fixed_size_list(arrow_type):
        return _leaf_count(arrow_type.value_type)
    return 1


def _column_chunk_ranges(parquet_file, wanted: set[str]) -> list[tuple[int, int]] | None:
    """Byte ranges of every column chunk of the top-level columns `wanted`, or None when the
    file's layout is not the one expected (pyarrow then fetches what it reads, range by range)."""
    schema, meta = parquet_file.schema_arrow, parquet_file.metadata
    owners: list[str] = []  # leaf column i belongs to top-level column owners[i] (depth-first)
    for field in schema:
        owners.extend([field.name] * _leaf_count(field.type))
    if len(owners) != meta.num_columns:
        return None
    ranges = []
    for g in range(meta.num_row_groups):
        group = meta.row_group(g)
        for i, owner in enumerate(owners):
            if owner not in wanted:
                continue
            chunk = group.column(i)
            start = chunk.data_page_offset
            if chunk.has_dictionary_page and chunk.dictionary_page_offset:
                start = min(start, chunk.dictionary_page_offset)
            ranges.append((start, start + chunk.total_compressed_size))
    return ranges


def read_parquet_columns(client, bucket: str, key: str, columns) -> pd.DataFrame | None:
    """The `columns` of a parquet object that it has (plus its stored index), downloading only
    their bytes. None when it has none of them: the caller reads the whole object, so a missing
    column fails the way it always has (the binder's "Column 'x' not found")."""
    import pyarrow.parquet as pq

    source = S3RangeFile(client, bucket, key)
    return _read_columns(source, pq.ParquetFile(source), bucket, key, columns)


def _read_columns(source: "S3RangeFile", parquet_file, bucket: str, key: str, columns) -> pd.DataFrame | None:
    wanted = set(columns)
    keep = [name for name in parquet_file.schema_arrow.names if name in wanted]
    if not keep:
        return None
    index = [c for c in ((parquet_file.schema_arrow.pandas_metadata or {}).get("index_columns") or [])
             if isinstance(c, str)]  # a RangeIndex is stored as metadata, not as a column
    ranges = _column_chunk_ranges(parquet_file, set(keep) | set(index))
    if ranges is not None:
        source.prefetch(ranges)
    # pandas reads it as it reads a whole object (dtypes, index, attrs), from the bytes fetched.
    df = exact.reread_parquet(pd.read_parquet(source, columns=keep), source, lambda: parquet_file.schema_arrow)
    logger.debug("Read %d of %d columns of %s: %d requests, %d of %d bytes", len(keep),
                 len(parquet_file.schema_arrow.names), s3_uri(bucket, key), source.requests,
                 source.bytes_fetched, source.size)
    return df


def load_markdown_from_s3(location: str, bucket: str | None = None) -> str:
    return load_text_from_s3(location, bucket)


def load_html_from_s3(location: str, bucket: str | None = None) -> str:
    return load_text_from_s3(location, bucket)


def load_image_data_uri_from_s3(location: str, bucket: str | None = None) -> str:
    resolved_bucket, key = parse_s3_location(location, bucket)
    raw = load_bytes_from_s3(key, resolved_bucket)

    lower_key = key.lower()

    if lower_key.endswith(".png"):
        mime = "image/png"
    elif lower_key.endswith(".jpg") or lower_key.endswith(".jpeg"):
        mime = "image/jpeg"
    elif lower_key.endswith(".webp"):
        mime = "image/webp"
    elif lower_key.endswith(".svg"):
        mime = "image/svg+xml"
    else:
        mime = "application/octet-stream"

    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{encoded}"

# ---------------------------------------------------------------------
# Main Result Loader
# ---------------------------------------------------------------------

def load_result_from_status(status: dict, columns: list[str] | None = None, *, page_rows: int | None = None,
                            trace_filters=None):
    """columns: for a dataframe result, the columns the block reads (load_dataframe_from_s3).

    result_layout "prefix" (module Lambda contract): the result is the Parquet parts its manifest
    lists, read as one dataset (core/big_results.py). page_rows / trace_filters: see
    load_dataframe_from_s3."""
    from stratabi.core import big_results

    result_kind = status.get("result_kind")
    result_format = status.get("result_format")
    result_s3_key = status.get("result_s3_key")
    layout = big_results.layout_of(status)

    if not result_s3_key:
        return {
            "status": "failed",
            "message": "Status is missing result_s3_key.",
        }

    if layout == big_results.LAYOUT_PREFIX:
        if result_kind != "dataframe":
            raise big_results.ResultRefused(
                f"Result refused: the prefix layout holds rows (result_kind dataframe); this tile's result is "
                f"{result_kind or 'not rows'}.")
        return big_results.readable(big_results.load_prefix, status, columns, page_rows=page_rows,
                                    trace_filters=trace_filters)

    # For status-driven runtime artifacts, default bucket should come from
    # status_context/system_bucket first, then environment system bucket.
    result_bucket = status.get("system_bucket") or get_system_bucket()

    if result_kind == "dataframe":
        return big_results.readable(load_dataframe_from_s3, result_s3_key, bucket=result_bucket, columns=columns,
                                    page_rows=page_rows, trace_filters=trace_filters, status=status)

    if result_format == "json":
        return load_json_from_s3(result_s3_key, bucket=result_bucket)

    if result_format == "md":
        return load_markdown_from_s3(result_s3_key, bucket=result_bucket)

    if result_format == "html":
        return load_html_from_s3(result_s3_key, bucket=result_bucket)

    if result_format in {"png", "jpg", "jpeg", "webp", "svg"}:
        return {
            "status": "succeeded",
            "result_kind": result_kind or "artifact",
            "result_format": result_format,
            "result_s3_key": result_s3_key,
            "system_bucket": result_bucket,
            "data_uri": load_image_data_uri_from_s3(result_s3_key, bucket=result_bucket),
        }

    return {
        "status": "succeeded",
        "result_kind": result_kind,
        "result_format": result_format,
        "result_s3_key": result_s3_key,
        "system_bucket": result_bucket,
    }


def load_result_from_s3(result_s3_location: str, bucket: str | None = None, columns: list[str] | None = None, *,
                        page_rows: int | None = None, trace_filters=None):
    """
    Direct cache loader.

    Accepts:
      - s3://external-bucket/path/file.parquet
      - runtime/test/file.parquet, defaulting to system bucket

    columns: for a dataframe result, the columns the block reads (load_dataframe_from_s3).
    page_rows / trace_filters: see load_dataframe_from_s3.
    """

    resolved_bucket, key = parse_s3_location(result_s3_location, bucket)
    lower_key = key.lower()
    resolved_location = s3_uri(resolved_bucket, key)

    if lower_key.endswith((".parquet", ".csv")):
        from stratabi.core import big_results
        return big_results.readable(load_dataframe_from_s3, key, bucket=resolved_bucket, columns=columns,
                                    page_rows=page_rows, trace_filters=trace_filters)

    if lower_key.endswith(".json"):
        return load_json_from_s3(key, bucket=resolved_bucket)

    if lower_key.endswith((".md", ".markdown")):
        return load_markdown_from_s3(key, bucket=resolved_bucket)

    if lower_key.endswith((".html", ".htm")):
        return load_html_from_s3(key, bucket=resolved_bucket)

    if lower_key.endswith((".png", ".jpg", ".jpeg", ".webp", ".svg")):
        return {
            "status": "succeeded",
            "result_s3_key": key,
            "result_s3_uri": resolved_location,
            "system_bucket": resolved_bucket,
            "data_uri": load_image_data_uri_from_s3(key, bucket=resolved_bucket),
        }

    return {
        "status": "succeeded",
        "result_s3_key": key,
        "result_s3_uri": resolved_location,
        "system_bucket": resolved_bucket,
    }

# ---------------------------------------------------------------------
# Dashboard identity / paths
# ---------------------------------------------------------------------

def dashboard_id_from_key(key: str) -> str:
    """
    Return filename stem from an S3 dashboard key.

    Example:
      analyst/dashboards/2026_05/users/jdoe/foo__20260505T...json
      -> foo__20260505T...
    """
    return key.rsplit("/", 1)[-1].removesuffix(".json")


def dashboard_key_is_default(key: str | None) -> bool:
    return bool(key) and key.rstrip("/") == default_dashboard_key()


def dashboard_id_from_value(value: str | None) -> str:
    if not value:
        return "default"

    if "/" in value:
        return dashboard_id_from_key(value)

    return value.removesuffix(".json")

def _find_dashboard_key(
    dashboard_id: str,
    user_id: str | None = None,
    *,
    s3_key: str | None = None,
) -> str:
    if s3_key:
        return s3_key

    bucket = get_system_bucket()
    dashboard_id = (dashboard_id or "default").removesuffix(".json")

    if dashboard_id == "default":
        key = default_dashboard_key()
        s3.head_object(Bucket=bucket, Key=key)
        return key

    # Fast path: derive month from filename timestamp.
    meta = parse_dashboard_identifier(dashboard_id)
    ts = meta.get("timestamp")
    months = [ts.strftime("%Y_%m")] if ts else default_dashboard_months(3)

    actor = _coerce_actor(user_id)

    candidate_prefixes = []
    for month in months:
        candidate_prefixes.append(dashboard_prefix_for_month_scope(month, "global"))
        if actor != "anonymous":
            candidate_prefixes.append(dashboard_prefix_for_month_scope(month, f"users/{actor}"))

    filename = f"{dashboard_id}.json"

    for prefix in candidate_prefixes:
        key = f"{prefix}{filename}"
        try:
            s3.head_object(Bucket=bucket, Key=key)
            return key
        except Exception:
            pass

    # Last-resort recursive lookup. Keep this for migration/backward compatibility.
    prefix = f"{get_dashboard_prefix().rstrip('/')}/"
    paginator = s3.get_paginator("list_objects_v2")

    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if key.rsplit("/", 1)[-1] == filename:
                return key

    raise FileNotFoundError(f"Dashboard not found in S3: {dashboard_id}")


def is_global_dashboard_id(dashboard_id: str) -> bool:
    return dashboard_id == "default" or "__g__" in dashboard_id


def dashboard_matches_actor(dashboard_id: str, actor: str | None) -> bool:
    if not actor or actor == "anonymous":
        return False

    return f"__{actor}__" in dashboard_id


def dashboard_visible_to_user(dashboard_id: str, user_id: str | None) -> bool:
    """
    MVP visibility rule.

    Visible:
      - default
      - global dashboards
      - dashboards owned by the current user

    Hidden:
      - dashboards owned by other users
    """
    if dashboard_id == "default":
        return True

    if is_global_dashboard_id(dashboard_id):
        return True

    if user_id and user_id != "anonymous":
        return dashboard_matches_actor(dashboard_id, user_id)

    return False

def parse_slug_and_tags(slug_part: str) -> tuple[str, list[str]]:
    pieces = slug_part.split("--") if slug_part else [""]

    slug = pieces[0]
    tags = [
        slugify(piece)[:24]
        for piece in pieces[1:]
        if slugify(piece)
    ]

    return slug, tags[:5]

def parse_dashboard_identifier(identifier: str) -> dict[str, Any]:
    parts = identifier.split("__") if identifier else []

    slug_part = parts[0] if parts else ""
    slug, tags = parse_slug_and_tags(slug_part)

    is_global = identifier == "default" or "g" in parts

    timestamp = None
    for part in parts:
        try:
            timestamp = datetime.strptime(part, "%Y%m%dT%H%M%SZ")
            break
        except ValueError:
            continue

    display_name = " ".join(
        word.capitalize()
        for word in slug.strip("_").split("_")
        if word
    )

    return {
        "display_name": display_name or identifier,
        "tags": tags,
        "is_global": is_global,
        "timestamp": timestamp,
    }


def label_from_identifier(identifier: str) -> str:
    if not identifier:
        return ""

    base = identifier.split("__", 1)[0]
    slug = base.split("--", 1)[0]

    return " ".join(
        word.capitalize()
        for word in slug.strip("_").split("_")
        if word
    )


def _display_name_from_config(
    dashboard_id: str,
    cfg: dict[str, Any] | None = None,
) -> str:
    if isinstance(cfg, dict):
        name = cfg.get("name") or cfg.get("label")
        if isinstance(name, str) and name.strip():
            return name.strip()

    return label_from_identifier(dashboard_id)


def dashboard_search_text(
    dashboard_id: str,
    cfg: dict[str, Any] | None = None,
) -> str:
    """Search text for dcc.Dropdown: display name, id, global marker, timestamp and tags."""
    meta = parse_dashboard_identifier(dashboard_id)
    display_name = _display_name_from_config(dashboard_id, cfg)

    parts = [display_name, dashboard_id]

    if meta["is_global"]:
        parts.extend(["G", "global"])

    if meta["timestamp"]:
        parts.append(meta["timestamp"].strftime("%Y-%m-%d %H:%M UTC"))

    try:
        tags = meta.get("tags", [])
        parts.extend(tags)
        parts.extend([f"tag:{tag}" for tag in tags])
    except Exception:
        pass

    return " ".join(parts)


def dashboard_dropdown_label(
    dashboard_id: str,
    cfg: dict[str, Any] | None = None,
):
    """
    Rich Dash dropdown label.

    value remains dashboard_id.
    label becomes a component with visual badges (global, tags, saved timestamp).
    search should be provided separately.
    """
    meta = parse_dashboard_identifier(dashboard_id)
    display_name = _display_name_from_config(dashboard_id, cfg)

    children: list[Any] = [html.Span(display_name, className="me-2")]

    if meta["is_global"]:
        children.append(
            html.Span(
                "G",
                className="badge rounded-pill bg-info text-dark me-1",
                title="Global dashboard",
            )
        )

    for tag in meta.get("tags", []):
        children.append(
            html.Span(
                tag,
                className="badge rounded-pill bg-secondary text-light me-1",
                title=f"Tag: {tag}",
            )
        )

    if meta["timestamp"]:
        children.append(
            html.Span(
                meta["timestamp"].strftime("%Y-%m-%d %H:%M UTC"),
                className="badge rounded-pill bg-light text-dark",
                title="Saved timestamp",
            )
        )

    return html.Span(
        children,
        className="d-inline-flex align-items-center gap-1",
    )


def _coerce_actor(user_id: str | None = None) -> str:
    actor = user_id or resolve_actor_token()
    actor = slugify(str(actor or "anonymous"))[:32]
    return actor or "anonymous"


def _scope_prefix_for_save(*, global_dashboard: bool, user_id: str | None = None) -> str:
    if global_dashboard:
        return "global"

    actor = _coerce_actor(user_id)
    if actor == "anonymous":
        return "global"

    return f"users/{actor}"


def dashboard_month_from_dt(dt: datetime | None = None) -> str:
    dt = dt or datetime.now(timezone.utc)
    return dt.strftime("%Y_%m")


def dashboard_prefix_for_month_scope(month: str, scope_prefix: str) -> str:
    return f"{get_dashboard_prefix()}/{month}/{scope_prefix}/"


def default_dashboard_key() -> str:
    return f"{get_dashboard_prefix()}/default.json"


def _dashboard_key_for_new_save(
    dashboard_id: str,
    *,
    user_id: str | None = None,
    global_dashboard: bool = False,
) -> str:
    filename = dashboard_id if dashboard_id.endswith(".json") else f"{dashboard_id}.json"
    month = dashboard_month_from_dt()
    scope_prefix = _scope_prefix_for_save(
        global_dashboard=global_dashboard,
        user_id=user_id,
    )
    return f"{dashboard_prefix_for_month_scope(month, scope_prefix)}{filename}"

# ---------------------------------------------------------------------
# Overlay Helper
# ---------------------------------------------------------------------


# ---------------------------------------------------------------------
# Actor / identity
# ---------------------------------------------------------------------

def resolve_actor_token() -> str:
    """
    Best-effort actor identifier for dashboard save filenames.

    Not guaranteed to be a human user unless auth is configured.
    """
    try:
        from flask_login import current_user

        if current_user and getattr(current_user, "is_authenticated", False):
            value = (
                getattr(current_user, "username", None)
                or getattr(current_user, "email", None)
                or getattr(current_user, "id", None)
            )
            if value:
                return slugify(str(value))[:32]
    except Exception:
        pass

    try:
        from flask import request

        for header in [
            "X-Forwarded-User",
            "X-Authenticated-User",
            "X-User",
            "X-Email",
        ]:
            value = request.headers.get(header)
            if value:
                return slugify(value)[:32]

        ip = request.headers.get("X-Forwarded-For", request.remote_addr or "anonymous")
        ip = ip.split(",")[0].strip()
        return slugify(ip)[:32]

    except Exception:
        return "anonymous"
    
# ---------------------------------------------------------------------
# Date Helpers
# ---------------------------------------------------------------------
    
def dashboard_in_date_range(
    dashboard_id: str,
    *,
    start: date | None,
    end: date | None,
) -> bool:
    """
    Return True if the dashboard_id timestamp falls within the date range.

    Uses the timestamp encoded in the dashboard filename, not S3 LastModified.
    If no timestamp can be parsed, allow the dashboard through so older/default
    artifacts do not disappear unexpectedly.
    """
    if not start or not end:
        return True

    meta = parse_dashboard_identifier(dashboard_id)
    ts = meta.get("timestamp")

    if not ts:
        return True

    ts_date = ts.date()
    lo, hi = (start, end) if start <= end else (end, start)

    return lo <= ts_date <= hi
    

def parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def months_between(start: date, end: date) -> list[str]:
    if start > end:
        start, end = end, start

    months: list[str] = []
    cursor = date(start.year, start.month, 1)
    end_month = date(end.year, end.month, 1)

    while cursor <= end_month:
        months.append(cursor.strftime("%Y_%m"))

        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)

    return months

def months_for_previous_days(days: int = 90) -> list[str]:
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=days)
    return months_between(start, end)

def dashboard_prefixes_for_user_months(
    *,
    user_id: str | None,
    months: list[str],
) -> list[str]:
    actor = _coerce_actor(user_id)

    prefixes: list[str] = []

    for month in months:
        prefixes.append(dashboard_prefix_for_month_scope(month, "global"))

        if actor != "anonymous":
            prefixes.append(dashboard_prefix_for_month_scope(month, f"users/{actor}"))

    return prefixes

def default_dashboard_months(window_months: int = 3) -> list[str]:
    today = datetime.now(timezone.utc).date()
    cursor = date(today.year, today.month, 1)

    months: list[str] = []
    for _ in range(window_months):
        months.append(cursor.strftime("%Y_%m"))

        if cursor.month == 1:
            cursor = date(cursor.year - 1, 12, 1)
        else:
            cursor = date(cursor.year, cursor.month - 1, 1)

    return months


# ---------------------------------------------------------------------
# Dashboard JSON load/save
# ---------------------------------------------------------------------

def load_dashboard_json(
    dashboard_key: str | None = None,
    user: str | None = None,
) -> dict[str, Any]:
    """
    Load dashboard JSON from S3.

    New behavior:
      - dashboard_key is normally the full S3 key from the dropdown.
      - None/default loads analyst/dashboards/default.json.
      - old dashboard_id values still resolve through _find_dashboard_key.
    """
    value = dashboard_key or "default"

    # Local mode: resolve from the on-disk dashboard directory instead of S3. The
    # dropdown value is a bare name (see list_dashboard_options); "default"/None picks
    # the first available dashboard.
    if config.MODE != "aws":
        from stratabi.core import loader
        dashboards = loader.load_dashboards_local()
        if not dashboards:
            return {}
        if value == "default":
            return next(iter(dashboards.values()))
        name = value.split("/")[-1]
        if name.endswith(".json"):
            name = name[: -len(".json")]
        if name in dashboards:
            return dashboards[name]
        raise KeyError(f"Dashboard '{name}' not found in local dashboard dir.")

    bucket = get_system_bucket()

    if value == "default":
        key = default_dashboard_key()
    elif "/" in value:
        key = value
    else:
        # Migration fallback.
        key = _find_dashboard_key(value, user)

    response = s3.get_object(Bucket=bucket, Key=key)
    body = response["Body"].read().decode("utf-8")

    return json.loads(body)


def save_dashboard_json(
    dashboard_id: str,
    dashboard_config: dict[str, Any],
    user_id: str | None = None,
    *,
    global_dashboard: bool = False,
    existing_key: str | None = None,
) -> str:
    bucket = get_system_bucket()

    # Every save is a new artifact (timestamped key). `existing_key` is accepted for the Builder's
    # sake and not used: keeping a saved dashboard's key stable is what git-registered dashboards
    # (StrataBI Platform) do.
    key = _dashboard_key_for_new_save(
        dashboard_id,
        user_id=user_id,
        global_dashboard=global_dashboard,
    )

    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(dashboard_config, indent=2).encode("utf-8"),
        ContentType="application/json",
    )

    return key

# ---------------------------------------------------------------------
# Module JSON
# ---------------------------------------------------------------------

def load_module_json(module_id: str) -> dict[str, Any]:
    bucket = get_system_bucket()
    key = f"{get_module_prefix()}/{module_id}/module.json"

    obj = s3.get_object(Bucket=bucket, Key=key)
    return json.loads(obj["Body"].read().decode("utf-8"))


# ---------------------------------------------------------------------
# S3 dashboard listing
# ---------------------------------------------------------------------

def _try_load_dashboard_name(bucket: str, key: str) -> dict[str, Any] | None:
    """
    Lightweight metadata load for dropdown labels.

    For MVP this reads the JSON object and extracts name/label.
    If this gets slow later, replace with S3 object metadata or a registry table.
    """
    try:
        obj = s3.get_object(Bucket=bucket, Key=key)
        cfg = json.loads(obj["Body"].read().decode("utf-8"))

        return {
            "name": cfg.get("name"),
            "label": cfg.get("label"),
        }
    except Exception:
        return None


def _list_s3_dashboard_options_for_prefix(
    bucket: str,
    prefix: str,
    *,
    nested: bool = True,
) -> list[dict[str, Any]]:
    """
    List dashboard JSON files for a single S3 prefix (nested=False: not in its subfolders).

    Dropdown value is the S3 key. The filename stem remains dashboard_id
    for parsing labels/tags/timestamps.
    """
    paginator = s3.get_paginator("list_objects_v2")
    objects = [
        obj
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix, **({} if nested else {"Delimiter": "/"}))
        for obj in page.get("Contents", [])
        if obj["Key"].endswith(".json")
    ]
    if not objects:
        return []

    # Each name is in its own file. The month prefixes are listed on threads already; the top level is one prefix.
    if nested:
        metas = [_try_load_dashboard_name(bucket, obj["Key"]) for obj in objects]
    else:
        with ThreadPoolExecutor(max_workers=min(16, len(objects))) as executor:
            metas = list(executor.map(lambda obj: _try_load_dashboard_name(bucket, obj["Key"]), objects))

    options: list[dict[str, Any]] = []
    for obj, cfg_meta in zip(objects, metas):
        key = obj["Key"]
        dashboard_id = dashboard_id_from_key(key)
        options.append(
            {
                "label": _display_name_from_config(dashboard_id, cfg_meta),
                "value": key,  # canonical artifact identity
                "dashboard_id": dashboard_id,
                "search": dashboard_search_text(dashboard_id, cfg_meta),
                "s3_key": key,
                "last_modified": obj.get("LastModified"),
                "cfg_meta": cfg_meta,
            }
        )

    return options









# ---------------------------------------------------------------------
# Public dashboard list APIs
# ---------------------------------------------------------------------

def _list_dashboard_options_for_prefixes(
    bucket: str,
    prefixes: list[str],
    max_workers: int = 8,
) -> list[dict[str, Any]]:
    if not prefixes:
        return []

    worker_count = min(max_workers, len(prefixes))

    all_options: list[dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = [
            executor.submit(_list_s3_dashboard_options_for_prefix, bucket, prefix)
            for prefix in prefixes
        ]

        for future in as_completed(futures):
            all_options.extend(future.result())

    return all_options

def list_dashboards_from_s3(
    user_id: str | None = None,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    max_options: int = 1000,
) -> list[dict[str, Any]]:
    """
    Return Dash dropdown options for dashboards, straight from S3 (value = S3 key).

    Default mode (no date range): the previous 90 days of global + current-user dashboards.
    Date-search mode (both start_date and end_date): dashboards from the matching month
    prefixes, filtered by their parsed filename timestamp.
    Always: the default dashboard, and the pushed ones. `stratabi dashboards push` and the demo keep one key per
    dashboard at the top of the prefix, with no month, owner or timestamp in it: they are everybody's.
    """
    effective_user_id = user_id or resolve_actor_token()
    bucket = get_system_bucket()

    start = parse_iso_date(start_date)
    end = parse_iso_date(end_date)
    explicit_date_range = bool(start and end)

    months = months_between(start, end) if explicit_date_range else months_for_previous_days(90)
    prefixes = dashboard_prefixes_for_user_months(user_id=effective_user_id, months=months)

    dashboards = _list_dashboard_options_for_prefixes(
        bucket=bucket,
        prefixes=prefixes,
        max_workers=int(os.getenv("STRATABI_DASHBOARD_LIST_WORKERS", "8")),
    )

    pushed = _list_s3_dashboard_options_for_prefix(bucket, f"{get_dashboard_prefix().rstrip('/')}/", nested=False)
    pushed_keys = {item["value"] for item in pushed}
    dashboards.extend(item for item in pushed if item["dashboard_id"] != "default")

    # The default dashboard lives outside the month prefixes.
    try:
        default_key = default_dashboard_key()
        default_cfg_meta = _try_load_dashboard_name(bucket, default_key)
        dashboards.append(
            {
                "label": _display_name_from_config("default", default_cfg_meta),
                "value": default_key,
                "dashboard_id": "default",
                "s3_key": default_key,
                "last_modified": None,
                "cfg_meta": default_cfg_meta,
            }
        )
    except Exception:
        pass

    # De-dupe by S3 key, keeping the most recently modified listing.
    by_value: dict[str, dict[str, Any]] = {}
    for item in dashboards:
        existing = by_value.get(item["value"])
        if existing is None or (item.get("last_modified") and existing.get("last_modified")
                                and item["last_modified"] > existing["last_modified"]):
            by_value[item["value"]] = item
    dashboards = list(by_value.values())

    # Visibility is based on parsed filename stem, not the full S3 key.
    dashboards = [
        item for item in dashboards
        if item["value"] in pushed_keys or dashboard_visible_to_user(
            item.get("dashboard_id") or dashboard_id_from_value(item["value"]),
            effective_user_id,
        )
    ]

    if explicit_date_range:
        dashboards = [
            item for item in dashboards
            if dashboard_in_date_range(
                item.get("dashboard_id") or dashboard_id_from_value(item["value"]),
                start=start,
                end=end,
            )
        ]

    dashboards.sort(key=lambda item: str(item.get("label") or "").lower())

    options: list[dict[str, Any]] = []
    for item in dashboards[:max_options]:
        value = item["value"]
        dashboard_id = item.get("dashboard_id") or dashboard_id_from_value(value)
        cfg_meta = item.get("cfg_meta")
        options.append(
            {
                "label": dashboard_dropdown_label(dashboard_id, cfg_meta),
                "value": value,
                "search": dashboard_search_text(dashboard_id, cfg_meta),
            }
        )

    if len(dashboards) > max_options:
        options.append(
            {
                "label": f"Showing first {max_options:,} dashboards — use date search for older dashboards",
                "value": "__STRATABI_DASHBOARD_LIMIT__",
                "disabled": True,
            }
        )

    return options


def list_dashboard_options(
    user_id: str | None = None,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
) -> list[dict[str, Any]]:
    # Local mode (e.g. `stratabi demo quick`, STRATABI_MODE=local): dashboards live on
    # disk, not S3. Build the same {label, value} options from the local directory so
    # the no-AWS demo can populate the Dashboard/Builder pickers. value = bare name.
    if config.MODE != "aws":
        from stratabi.core import loader
        return [
            {"label": name, "value": name}
            for name in sorted(loader.load_dashboards_local().keys())
        ]
    return list_dashboards_from_s3(
        user_id=user_id,
        start_date=start_date,
        end_date=end_date,
    )


def list_dashboard_keys(user_id: str | None = None) -> list[str]:
    return [opt["value"] for opt in list_dashboards_from_s3(user_id=user_id)]


def _query_registry_items(
    table,
    pk_value: str,
    sk_prefix: str = "DASHBOARD#",
    limit: int = 500,
) -> list[dict[str, Any]]:
    if table is None:
        return []

    items: list[dict[str, Any]] = []
    last_key = None

    while True:
        kwargs = {
            "KeyConditionExpression": Key("pk").eq(pk_value)
            & Key("sk").begins_with(sk_prefix),
            "Limit": limit,
        }

        if last_key:
            kwargs["ExclusiveStartKey"] = last_key

        response = table.query(**kwargs)

        for item in response.get("Items", []):
            dashboard_key = item.get("dashboard_key") or item.get("s3_key")
            dashboard_id = item.get("dashboard_id")

            if not dashboard_key:
                sk = item.get("sk", "")
                raw = sk.removeprefix(sk_prefix)
                dashboard_key = raw or None

            if dashboard_key and not dashboard_id:
                dashboard_id = dashboard_id_from_value(dashboard_key)

            if dashboard_key or dashboard_id:
                enriched = dict(item)
                if dashboard_key:
                    enriched["dashboard_key"] = dashboard_key
                    enriched["s3_key"] = dashboard_key
                if dashboard_id:
                    enriched["dashboard_id"] = dashboard_id
                items.append(enriched)

        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break

    return items