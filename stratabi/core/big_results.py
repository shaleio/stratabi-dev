# stratabi/core/big_results.py
"""Large dataframe results, read straight from S3 with pyarrow.

A module writes a dataframe result in one of two layouts (docs/result-layouts.md):

  single  one object at status_context.result_s3_key, as always. A Parquet object of
          STRATABI_BIG_RESULT_MB (64) or more is read with pyarrow's dataset reader: only the columns
          the block binds, row groups in parallel, and row groups that a chart's filters rule out
          skipped by their statistics. Smaller objects keep the ranged read in s3_loader.
  prefix  Parquet parts under STEM/ (STEM = result_s3_key without its extension) and a manifest,
          STEM/_manifest.json, written last. Core reads the manifest, then only the parts it lists,
          as one dataset. It never lists the prefix: no manifest means the result is not finished.

Before anything big is read, the memory the load takes is estimated (from the manifest's rows and
schema, refined with the first part's footer, or from the Parquet footer of a single object) and
compared with what the task has left. A load that does not fit fails the tile, saying so, instead of
the task running out of memory.

What the blocks get is a pandas DataFrame built from the Arrow table column by column (split blocks,
each column's Arrow buffers released once converted). A numeric column without nulls that is one
chunk is not copied, and the binder hands columns to the charts as NumPy arrays (core/binder.py).

A table whose result has more rows than it sends at once gets a PagedResult instead: nothing is
loaded, and the grid asks for rows as it pages (core/table_pages.py reads only the row groups that
hold them).
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from stratabi.core import exact

log = logging.getLogger("stratabi.big_results")

LAYOUT_SINGLE = "single"
LAYOUT_PREFIX = "prefix"
LAYOUTS = (LAYOUT_SINGLE, LAYOUT_PREFIX)
MANIFEST_NAME = "_manifest.json"
LAYOUT_VERSION = 1
MAX_PARTS = 10_000
MAX_MANIFEST_BYTES = 16 << 20
HELP = "docs/result-layouts.md"


# --------------------------------------------------------------------------------- errors --
class BigResultError(Exception):
    """A dataframe result that cannot be shown. str() is the tile's message, "Title: text"."""


class ResultNotFinished(BigResultError):
    """The manifest is missing, unreadable or incomplete: the module has not finished the result."""


class ResultRefused(BigResultError):
    """The status row or the manifest names something core will not read."""


class ResultTooLarge(BigResultError):
    """Loading the result would take more memory than the task has left."""


class ResultUnreadable(BigResultError):
    """The result is written in a way this build cannot decode: a Parquet compression codec pyarrow
    does not implement (LZO) or was built without."""


READABLE_CODECS = "Snappy, ZSTD, LZ4, gzip or Brotli (or uncompressed)"
# pyarrow's words for a codec it cannot decode: a codec left out of the build, and LZO (never implemented).
_CODEC_ERRORS = (
    re.compile(r"support for codec '([A-Za-z0-9_]+)' not built", re.I),
    re.compile(r"while ([A-Za-z0-9_]+) compression is supported by the parquet format", re.I),
    re.compile(r"(?:unsupported|unknown) (?:compression )?codec:? '?([A-Za-z0-9_]+)", re.I),
)


def unreadable(exc: BaseException) -> ResultUnreadable | None:
    """The tile's message when `exc` is pyarrow refusing the result's compression codec, else None
    (the error is something else and keeps its own message)."""
    if isinstance(exc, BigResultError):
        return None
    text = str(exc)
    codec = next((m.group(1).upper() for m in (p.search(text) for p in _CODEC_ERRORS) if m), None)
    if codec is None:
        lowered = text.lower()
        if not ("codec" in lowered and any(w in lowered for w in ("not built", "not supported", "unsupported"))):
            return None
    try:
        import pyarrow
        build = f"pyarrow {pyarrow.__version__}"
    except Exception:  # noqa: BLE001
        build = "pyarrow"
    what = f"compressed with {codec}" if codec else "compressed with a codec"
    return ResultUnreadable(f"Result unreadable: the result is {what}, which this StrataBI build ({build}) cannot "
                            f"read. Write the Parquet with {READABLE_CODECS}. ({text.strip()[:200]})")


def readable(fn, *args, **kwargs):
    """fn(*args, **kwargs), with a codec pyarrow cannot decode reported as ResultUnreadable."""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        mapped = unreadable(exc)
        if mapped is not None:
            raise mapped from exc
        raise


def _refuse(text: str) -> ResultRefused:
    return ResultRefused(f"Result refused: {text}")


def _unfinished(text: str) -> ResultNotFinished:
    return ResultNotFinished(f"Result not finished: {text}")


# ------------------------------------------------------------------------------- settings --
def _env_int(name: str, default: int) -> int:
    try:
        return int(str(os.getenv(name, "") or default).strip())
    except ValueError:
        return default


def big_result_bytes() -> int:
    """A single Parquet object this large or larger goes through the dataset reader."""
    return max(1, _env_int("STRATABI_BIG_RESULT_MB", 64)) << 20


def result_prefix() -> str:
    return (os.getenv("STRATABI_RESULT_PREFIX") or "runtime/results").strip().strip("/")


def memory_check_enabled() -> bool:
    return str(os.getenv("STRATABI_RESULT_MEMORY_CHECK", "1")).strip().lower() not in ("0", "false", "off", "no")


# ------------------------------------------------------------------------- layout and keys --
def layout_of(status: dict) -> str:
    """The row's result_layout: "single" (also when absent) or "prefix"."""
    raw = status.get("result_layout") if isinstance(status, dict) else None
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return LAYOUT_SINGLE
    value = str(raw).strip().lower()
    if value not in LAYOUTS:
        raise _refuse(f"the module reported result_layout {str(raw)[:40]!r}; core reads \"single\" or "
                      f"\"prefix\" ({HELP}).")
    return value


def safe_key(key: Any) -> bool:
    """An S3 key with no traversal, empty segment, backslash or control character."""
    if not isinstance(key, str) or not key or len(key) > 1024 or key.startswith("/"):
        return False
    if "\\" in key or any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        return False
    return all(seg not in ("", ".", "..") for seg in key.split("/"))


def configured_bucket() -> str | None:
    try:
        from stratabi.core.s3_loader import get_system_bucket
        return get_system_bucket()
    except Exception:  # noqa: BLE001 - not configured (local runs)
        return None


def result_bucket(status: dict) -> str:
    """The bucket a run's result is in: the system bucket. A row naming another one is refused."""
    configured = configured_bucket()
    named = status.get("system_bucket") or None
    if configured and named and named != configured:
        raise _refuse("the status row names a bucket other than StrataBI's system bucket.")
    bucket = named or configured
    if not bucket:
        raise _refuse("no system bucket is configured (STRATABI_SYSTEM_BUCKET).")
    return str(bucket)


_SEGMENTS = (("dash", "dashboard_key_hash"), ("session", "runtime_session_id"), ("tile", "tile_id"),
             ("run", "run_id"))
_EXECUTION_ID = re.compile(r"[0-9a-f]{32}")


def run_stem(status: dict) -> tuple[str, str]:
    """(bucket, STEM) of a run's prefix result. STEM is the run's own result key without its
    extension; the key must be under the results prefix, as dash=/session=/tile=/run=/<name>, and
    each of those segments must be the row's own (when the row names it)."""
    key = status.get("result_s3_key")
    if not safe_key(key):
        raise _refuse("the status row has no usable result_s3_key.")
    if not key.startswith(result_prefix() + "/dash="):
        raise _refuse(f"result_s3_key is outside StrataBI's results prefix ({result_prefix()}/).")
    folder, _, name = key.rpartition("/")
    segments = folder[len(result_prefix()) + 1:].split("/")
    if [seg.partition("=")[0] for seg in segments] != [label for label, _ in _SEGMENTS]:
        raise _refuse("result_s3_key is not a run's result key (dash=…/session=…/tile=…/run=…/<name>).")
    for seg, (label, field) in zip(segments, _SEGMENTS):
        want = status.get(field)
        if want not in (None, "") and seg != f"{label}={want}":
            raise _refuse("result_s3_key is not in this run's own result folder.")
    stem_name = name.rsplit(".", 1)[0] if "." in name else name
    if not stem_name:
        raise _refuse("result_s3_key has no file name.")
    return result_bucket(status), f"{folder}/{stem_name}"


def execution_folder(status: dict) -> tuple[str, str]:
    """(bucket, STEM/<execution_id>) of a prefix result: each execution writes its parts and its
    manifest in a folder of its own, so a manifest and its parts never change once written. A rerun
    (same run id, new execution id) writes a new folder; a reader holding the previous row reads the
    previous execution's whole result."""
    bucket, stem = run_stem(status)
    execution_id = str(status.get("execution_id") or "")
    if not _EXECUTION_ID.fullmatch(execution_id):
        raise _refuse("the status row has no execution_id. A prefix result is read from the folder of the "
                      f"execution that wrote it, STEM/<execution_id>/ ({HELP}).")
    return bucket, f"{stem}/{execution_id}"


def manifest_key_for(folder: str) -> str:
    return f"{folder}/{MANIFEST_NAME}"


# ------------------------------------------------------------------------------- manifest --
@dataclass(frozen=True)
class Part:
    key: str
    rows: int
    size: int


# ------------------------------------------------------------------- a result the module cut --
CUT_ATTR = "stratabi_cut"           # DataFrame.attrs key carrying a Cut to the tile
# truncated_reason values a module writes (as the connector modules do), and how the notice says them.
CUT_REASONS = {
    "max_rows": "at its row limit",
    "max_bytes": "at its size limit",
    "engine_max_bytes": "at the database's own response size limit",
    "type": "where a later value did not fit its column's type",
}


@dataclass(frozen=True)
class Cut:
    """A result the module stopped writing before its query's end (truncated): it holds the first
    `rows` rows. The tile shows it with a notice; it never fails the tile."""
    rows: int | None = None
    reason: str = ""
    source: str = ""
    message: str = ""               # the module's own status message, when known (the notice's tooltip)

    def text(self) -> str:
        who = self.source or "the module"
        why = CUT_REASONS.get(self.reason, "")
        tail = (f" {why}" if why else "") + (f" ({self.reason})" if self.reason else "")
        if self.rows is None:
            return f"Showing part of the result: {who} cut it{tail}."
        return f"Showing the first {self.rows:,} rows: {who} cut the result{tail}."

    def merged(self, other: "Cut | None") -> "Cut":
        """This cut, its missing details filled from `other`."""
        if other is None:
            return self
        return Cut(rows=self.rows if self.rows is not None else other.rows, reason=self.reason or other.reason,
                   source=self.source or other.source, message=self.message or other.message)


def _flag(value: Any) -> bool:
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    if isinstance(value, bool):
        return value
    return isinstance(value, str) and value.strip().lower() in ("true", "1", "yes")


def _rows_of(value: Any) -> int | None:
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    if isinstance(value, bool) or value is None:
        return None
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def _label(value: Any, limit: int = 60) -> str:
    """A short, printable label from a module (a reason, a module id): never markup or control text."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    if not isinstance(value, str):
        return ""
    text = "".join(ch for ch in value.strip() if ch.isprintable())
    return text[:limit]


def cut_from_manifest(doc: Any) -> Cut | None:
    """A prefix result's manifest: "truncated": true, "truncated_reason", "rows", "source"."""
    if not isinstance(doc, dict) or not _flag(doc.get("truncated")):
        return None
    return Cut(rows=_rows_of(doc.get("rows")), reason=_label(doc.get("truncated_reason")),
               source=_label(doc.get("source")))


def cut_from_metadata(meta: Any) -> Cut | None:
    """A single object's marker: the Parquet footer's key-value metadata (strata.truncated,
    strata.truncated_reason, strata.rows, strata.connector), or the S3 object's user metadata
    (x-amz-meta-strata-truncated, strata-rows): only an object written in one PUT has it, since a
    multipart upload's metadata is fixed before the result is known to be cut. A CSV's own mark is
    its status row (cut_from_status)."""
    if not isinstance(meta, dict) or not meta:
        return None
    norm = {}
    for key, value in meta.items():
        name = bytes(key).decode("utf-8", "replace") if isinstance(key, (bytes, bytearray)) else str(key)
        norm[name.strip().lower()] = value

    def get(name: str):
        return norm.get(f"strata.{name}", norm.get(f"strata-{name.replace('_', '-')}"))
    if not _flag(get("truncated")):
        return None
    return Cut(rows=_rows_of(get("rows")), reason=_label(get("truncated_reason")), source=_label(get("connector")))


def cut_from_status(status: Any) -> Cut | None:
    """The run's status row (or a sync answer): "truncated": true, with "rows", "truncated_reason"
    and the module's message when it gave them."""
    if not isinstance(status, dict) or not _flag(status.get("truncated")):
        return None
    return Cut(rows=_rows_of(status.get("rows")), reason=_label(status.get("truncated_reason")),
               source=_label(status.get("module_id")), message=_label(status.get("message"), 300))


def mark_cut(result: Any, cut: Cut | None) -> Any:
    """`result` carrying `cut` (merged with any it carries already) for the tile to show: a
    DataFrame's attrs, a PagedResult's attribute. Other results are returned unchanged."""
    if cut is None:
        return result
    if isinstance(result, PagedResult):
        result.cut = result.cut.merged(cut) if result.cut else cut
        return result
    attrs = getattr(result, "attrs", None)
    if isinstance(attrs, dict):
        held = attrs.get(CUT_ATTR)
        attrs[CUT_ATTR] = held.merged(cut) if isinstance(held, Cut) else cut
    return result


def cut_of(result: Any) -> Cut | None:
    """The Cut a loaded result carries, or None."""
    if isinstance(result, PagedResult):
        return result.cut
    attrs = getattr(result, "attrs", None)
    held = attrs.get(CUT_ATTR) if isinstance(attrs, dict) else None
    return held if isinstance(held, Cut) else None


@dataclass(frozen=True)
class Manifest:
    key: str
    rows: int
    size: int
    parts: tuple[Part, ...]
    schema: tuple[tuple[str, str], ...]
    source: str = ""
    cut: Cut | None = None

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.schema]


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def parse_manifest(doc: Any, stem: str, key: str) -> Manifest:
    """Validate a manifest document for the result at STEM. Raises ResultRefused for anything core
    will not read (a key outside STEM/, a format it does not know) and ResultNotFinished for a
    manifest that does not describe a whole result (counts that do not add up, fields missing)."""
    if not isinstance(doc, dict):
        raise _unfinished(f"{key} is not a JSON object.")
    version = doc.get("layout_version")
    if version != LAYOUT_VERSION or isinstance(version, bool):
        raise _refuse(f"the manifest's layout_version is {str(version)[:20]!r}; core reads {LAYOUT_VERSION}.")
    if doc.get("format") != "parquet":
        raise _refuse(f"the manifest's format is {str(doc.get('format'))[:20]!r}; core reads \"parquet\".")
    rows, size, parts = _count(doc.get("rows")), _count(doc.get("bytes")), doc.get("parts")
    if rows is None or size is None or not isinstance(parts, list):
        raise _unfinished("the manifest has no rows, bytes or parts.")
    if len(parts) > MAX_PARTS:
        raise _refuse(f"the manifest lists {len(parts):,} parts (at most {MAX_PARTS:,}).")
    prefix = stem + "/"
    seen: set[str] = set()
    out: list[Part] = []
    for i, part in enumerate(parts):
        if not isinstance(part, dict):
            raise _unfinished(f"part {i} of the manifest is not an object.")
        pkey, prows, psize = part.get("key"), _count(part.get("rows")), _count(part.get("bytes"))
        if not (safe_key(pkey) and pkey.startswith(prefix) and "/" not in pkey[len(prefix):]
                and pkey.endswith(".parquet")):
            raise _refuse(f"the manifest names {str(pkey)[:200]!r}, which is not a .parquet object directly "
                          f"in this execution's result folder ({prefix}).")
        if pkey in seen:
            raise _refuse(f"the manifest names {pkey} twice.")
        if prows is None or not psize:
            raise _unfinished(f"part {pkey} has no rows or bytes.")
        seen.add(pkey)
        out.append(Part(pkey, prows, psize))
    if sum(p.rows for p in out) != rows or sum(p.size for p in out) != size:
        raise _unfinished(f"the manifest's parts add up to {sum(p.rows for p in out):,} rows and "
                          f"{sum(p.size for p in out):,} bytes, not the {rows:,} rows and {size:,} bytes it states.")
    schema = doc.get("schema")
    if not isinstance(schema, list) or not schema:
        raise _unfinished("the manifest has no schema.")
    cols: list[tuple[str, str]] = []
    for col in schema:
        if not (isinstance(col, dict) and isinstance(col.get("name"), str) and isinstance(col.get("type"), str)):
            raise _unfinished("a schema entry of the manifest has no name or type.")
        cols.append((col["name"], col["type"]))
    if len({name for name, _ in cols}) != len(cols):
        raise _refuse("the manifest's schema repeats a column name.")
    return Manifest(key=key, rows=rows, size=size, parts=tuple(out), schema=tuple(cols),
                    source=str(doc.get("source") or "")[:80], cut=cut_from_manifest(doc))


def _missing(exc: Exception) -> bool:
    code = str(((getattr(exc, "response", None) or {}).get("Error") or {}).get("Code") or "")
    return code in ("NoSuchKey", "404", "NotFound", "AccessDenied", "403") or type(exc).__name__ == "NoSuchKey"


def read_manifest(client, bucket: str, folder: str, declared_key: Any = None) -> Manifest:
    """The execution's manifest, validated. Never lists the prefix."""
    key = manifest_key_for(folder)
    if declared_key not in (None, "") and declared_key != key:
        raise _refuse(f"result_manifest_key must be {key} (the run's result key without its extension, then "
                      f"/<execution_id>/{MANIFEST_NAME}).")
    try:
        obj = client.get_object(Bucket=bucket, Key=key)
    except Exception as exc:  # noqa: BLE001
        if _missing(exc):
            raise _unfinished(f"the module reported SUCCEEDED, but {key} is missing or not readable. A module "
                              f"writes its manifest last and reports SUCCEEDED after it ({HELP}).") from None
        raise
    length = _count(obj.get("ContentLength"))
    if length is not None and length > MAX_MANIFEST_BYTES:
        raise _refuse(f"the manifest is {length:,} bytes (at most {MAX_MANIFEST_BYTES:,}).")
    body = obj["Body"].read(MAX_MANIFEST_BYTES + 1)
    if len(body) > MAX_MANIFEST_BYTES:
        raise _refuse(f"the manifest is larger than {MAX_MANIFEST_BYTES:,} bytes.")
    try:
        doc = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _unfinished(f"{key} is not valid JSON.") from None
    return parse_manifest(doc, folder, key)


# ------------------------------------------------------------------------- result sources --
@dataclass
class ResultSource:
    """Where a dataframe result's Parquet bytes are: one object (single) or a manifest's parts."""
    bucket: str
    parts: tuple[Part, ...]
    layout: str
    rows: int
    names: list[str]
    manifest: Manifest | None = None
    run_id: str = ""
    execution_id: str = ""
    etag: str = ""          # a single object's ETag: a replaced object never serves cached rows

    def cache_tag(self) -> str:
        return (f"{self.layout}:{self.execution_id or self.run_id}:{self.manifest.key if self.manifest else ''}:"
                f"{self.etag}")


def prefix_source(status: dict, client=None) -> ResultSource:
    from stratabi.core import s3_loader

    bucket, folder = execution_folder(status)
    manifest = read_manifest(client or s3_loader.s3, bucket, folder, status.get("result_manifest_key"))
    return ResultSource(bucket=bucket, parts=manifest.parts, layout=LAYOUT_PREFIX, rows=manifest.rows,
                        names=manifest.names, manifest=manifest, run_id=str(status.get("run_id") or ""),
                        execution_id=str(status.get("execution_id") or ""))


def projected(names: list[str], columns, index_columns=()) -> list[str] | None:
    """The columns to read: those of `columns` the result has (plus a stored index), in the
    result's order; None (every column) when `columns` is None or names none of them - the binder
    then reports a missing column the way it always has."""
    if not columns:
        return None
    wanted = set(columns) | set(index_columns)
    keep = [name for name in names if name in wanted]
    return keep if any(name in set(columns) for name in keep) else None


# -------------------------------------------------------------------- the Arrow file system --
_fs_lock = threading.Lock()
_fs_cache: tuple[Any, Any] | None = None   # (credential tag, filesystem)
_session = None
_threads_set = False


def _is_botocore(client) -> bool:
    try:
        from botocore.client import BaseClient
    except Exception:  # noqa: BLE001
        return False
    return isinstance(client, BaseClient)


def effective_cpus() -> float:
    """CPUs this container may use: its cgroup quota (a container's CPU limit), else os.cpu_count()."""
    try:
        with open("/sys/fs/cgroup/cpu.max", encoding="ascii") as fh:     # cgroup v2: "quota period"
            quota, period = fh.read().split()[:2]
        if quota != "max":
            return max(0.1, int(quota) / int(period))
    except (OSError, ValueError):
        pass
    try:
        with open("/sys/fs/cgroup/cpu/cpu.cfs_quota_us", encoding="ascii") as fh:   # cgroup v1
            quota = int(fh.read().strip())
        with open("/sys/fs/cgroup/cpu/cpu.cfs_period_us", encoding="ascii") as fh:
            period = int(fh.read().strip())
        if quota > 0 and period > 0:
            return max(0.1, quota / period)
    except (OSError, ValueError):
        pass
    return float(os.cpu_count() or 1)


def _configure_threads() -> None:
    """Arrow's CPU pool sized to the task's vCPUs (it sees the host's otherwise, and a 0.5 vCPU task
    would run a decode thread per host core), its IO pool to STRATABI_ARROW_IO_THREADS (16): S3 reads
    are latency-bound, so more requests in flight than cores. And Arrow's allocator (jemalloc) gives
    freed memory back at once (STRATABI_ARROW_JEMALLOC_DECAY_MS, 0): by default it keeps it for a while,
    so a task held twice a result's size after converting it to pandas (benchmark, 50M rows: 2.2 GB
    resident instead of 1.3 GB)."""
    global _threads_set
    if _threads_set:
        return
    import pyarrow as pa

    cpus = _env_int("STRATABI_ARROW_CPU_THREADS", 0) or max(1, math.ceil(effective_cpus()))
    pa.set_cpu_count(cpus)
    pa.set_io_thread_count(max(2, _env_int("STRATABI_ARROW_IO_THREADS", 16)))
    try:
        if pa.default_memory_pool().backend_name == "jemalloc":
            pa.jemalloc_set_decay_ms(_env_int("STRATABI_ARROW_JEMALLOC_DECAY_MS", 0))
    except Exception:  # noqa: BLE001 - another allocator: nothing to set
        pass
    _threads_set = True


def fragment_readahead(parts: int) -> int:
    """Parts read at once (STRATABI_ARROW_FRAGMENT_READAHEAD): two per vCPU, 2 to 8. Each part in
    flight holds its pre-buffered column chunks, so more is faster on S3 and costs memory: at 50M rows,
    8 parts in flight held about 0.8 GB more than the result at its peak."""
    configured = _env_int("STRATABI_ARROW_FRAGMENT_READAHEAD", 0)
    ahead = configured or min(8, max(2, 2 * math.ceil(effective_cpus())))
    return max(1, min(parts, ahead))


def _boto_session():
    global _session
    if _session is None:
        import boto3
        _session = boto3.session.Session()
    return _session


def _native_filesystem():
    """pyarrow's own S3 client, with the credentials boto3 resolves (task role, profile, SSO), so it
    reads with exactly the permissions every other S3 call of core has."""
    global _fs_cache
    from pyarrow import fs as pafs
    from stratabi.core.config import aws_region

    creds = _boto_session().get_credentials()
    frozen = creds.get_frozen_credentials() if creds is not None else None
    tag = (frozen.access_key, frozen.secret_key, frozen.token) if frozen else None
    with _fs_lock:
        if _fs_cache is not None and _fs_cache[0] == tag:
            return _fs_cache[1]
        kwargs: dict[str, Any] = {"region": aws_region(), "connect_timeout": 5, "request_timeout": 60}
        try:
            kwargs["retry_strategy"] = pafs.AwsStandardS3RetryStrategy(max_attempts=5)
        except Exception:  # noqa: BLE001 - older pyarrow
            pass
        if frozen:
            kwargs.update(access_key=frozen.access_key, secret_key=frozen.secret_key,
                          session_token=frozen.token or None)
        endpoint = os.getenv("AWS_ENDPOINT_URL_S3") or os.getenv("AWS_ENDPOINT_URL")
        if endpoint:   # an S3-compatible store (MinIO, moto): the same variable boto3 follows
            scheme, _, rest = endpoint.partition("://")
            kwargs.update(endpoint_override=rest.rstrip("/") if rest else scheme, scheme=scheme if rest else "https")
        filesystem = pafs.S3FileSystem(**kwargs)
        _fs_cache = (tag, filesystem)
        return filesystem


def _boto_filesystem(client):
    from pyarrow import fs as pafs
    return pafs.PyFileSystem(_boto_handler_class()(client))


def arrow_filesystem():
    """The Arrow file system results are read through: pyarrow's native S3 client (parallel C++
    requests, no GIL) unless STRATABI_ARROW_S3=boto, or core's S3 client is not a botocore client
    (tests); then reads go through core's own client, a ranged GET at a time."""
    from stratabi.core import s3_loader

    _configure_threads()
    client = s3_loader.s3
    if str(os.getenv("STRATABI_ARROW_S3", "native")).strip().lower() == "boto" or not _is_botocore(client):
        return _boto_filesystem(client)
    try:
        return _native_filesystem()
    except Exception as exc:  # noqa: BLE001 - no S3 support in this pyarrow build: core's client
        log.warning("pyarrow's S3 client is not available (%s: %s); reading through boto3", type(exc).__name__, exc)
        return _boto_filesystem(client)


_handler_class = None


def _boto_handler_class():
    """A read-only Arrow file system handler over a boto3-style client ("bucket/key" paths); built on
    first use so importing this module never imports pyarrow."""
    global _handler_class
    if _handler_class is not None:
        return _handler_class
    from pyarrow import fs as pafs

    class BotoHandler(pafs.FileSystemHandler):
        def __init__(self, client):
            self.client = client

        def __eq__(self, other):
            return isinstance(other, BotoHandler) and other.client is self.client

        def __ne__(self, other):
            return not self.__eq__(other)

        def get_type_name(self):
            return "stratabi-boto-s3"

        def normalize_path(self, path):
            return path

        def get_file_info(self, paths):
            out = []
            for path in paths:
                bucket, _, key = path.partition("/")
                try:
                    head = self.client.head_object(Bucket=bucket, Key=key)
                    out.append(pafs.FileInfo(path, pafs.FileType.File, size=int(head["ContentLength"])))
                except Exception:  # noqa: BLE001
                    out.append(pafs.FileInfo(path, pafs.FileType.NotFound))
            return out

        def get_file_info_selector(self, selector):
            raise NotImplementedError("results are never listed")

        def open_input_file(self, path):
            import pyarrow as pa
            from stratabi.core.s3_loader import S3RangeFile
            bucket, _, key = path.partition("/")
            # A 64 KiB first GET: a part's footer (pyarrow reads more if it is bigger), not 1 MiB of it.
            return pa.PythonFile(S3RangeFile(self.client, bucket, key, tail_bytes=64 << 10), mode="r")

        def open_input_stream(self, path):
            return self.open_input_file(path)

        def _read_only(self, *args, **kwargs):
            raise NotImplementedError("read-only")

        create_dir = delete_dir = delete_dir_contents = delete_root_dir_contents = delete_file = _read_only
        move = copy_file = open_output_stream = open_append_stream = _read_only

    _handler_class = BotoHandler
    return BotoHandler


# ----------------------------------------------------------------------------- the reading --
def _format():
    import pyarrow.dataset as ds
    return ds.ParquetFileFormat(default_fragment_scan_options=ds.ParquetFragmentScanOptions(pre_buffer=True))


def fragments(bucket: str, parts, filesystem=None) -> list:
    filesystem = filesystem or arrow_filesystem()
    fmt = _format()
    return [fmt.make_fragment(f"{bucket}/{p.key}", filesystem=filesystem, file_size=p.size) for p in parts]


def index_columns(schema) -> list[str]:
    """The stored pandas index columns of an Arrow schema (a RangeIndex is metadata, not a column)."""
    meta = schema.pandas_metadata if schema is not None and schema.metadata else None
    return [c for c in ((meta or {}).get("index_columns") or []) if isinstance(c, str)]


def read_footers(frags: list) -> list:
    """Every fragment's footer, read in parallel (one ranged GET each); the fragments, now holding them."""
    from concurrent.futures import ThreadPoolExecutor

    if frags:
        with ThreadPoolExecutor(max_workers=min(8, len(frags))) as pool:
            list(pool.map(lambda f: f.ensure_complete_metadata(), frags))
    return frags


def _data_fields(schema) -> list[tuple[str, str]]:
    return [(f.name, str(f.type)) for f in schema if not re.fullmatch(r"__index_level_\d+__", f.name)]


def verified_fragments(source: ResultSource, filesystem=None) -> list:
    """The parts' fragments, footers read, checked against the manifest before anything is
    estimated or read: each part holds the rows the manifest gives it, the manifest's columns in
    its order, of the same kind (a number is a number, text is text), and every part has the first
    part's column types. A manifest that does not describe its parts is refused: the memory check
    and the reader then work from the footers, never from what the manifest claims."""
    frags = read_footers(fragments(source.bucket, source.parts, filesystem))
    claimed = list(source.manifest.schema) if source.manifest else None
    first: list[tuple[str, str]] | None = None
    for part, frag in zip(source.parts, frags):
        _check_part(part, frag, claimed)
        fields = _data_fields(frag.physical_schema)
        if first is None:
            first = fields
        elif fields != first:
            diff = next(((a, b) for a, b in zip(fields, first) if a != b), (fields, first))
            raise _refuse(f"part {part.key} has columns {diff[0]}, the first part {diff[1]}: every part has one "
                          "schema.")
    return frags


def _check_part(part: Part, frag, claimed: list[tuple[str, str]] | None) -> None:
    rows = frag.metadata.num_rows
    if rows != part.rows:
        raise _refuse(f"part {part.key} holds {rows:,} rows; the manifest says {part.rows:,}.")
    if claimed is None:
        return
    fields = _data_fields(frag.physical_schema)
    if [n for n, _ in fields] != [n for n, _ in claimed]:
        raise _refuse(f"part {part.key} has the columns {[n for n, _ in fields][:20]}; the manifest says "
                      f"{[n for n, _ in claimed][:20]}.")
    for (name, actual), (_, stated) in zip(fields, claimed):
        if _type_kind(actual) != _type_kind(stated):
            raise _refuse(f"column {name!r} of part {part.key} is {actual}; the manifest says {stated}.")


def read_table(bucket: str, parts, columns=None, trace_filters=None, *, keep_pandas_metadata=True, frags=None):
    """The result as one Arrow table: the parts in order, only `columns` (None: all), rows a chart's
    filters rule out skipped (row groups whose statistics exclude them are never fetched). `frags`:
    the parts' fragments with their footers already read (verified_fragments)."""
    import pyarrow as pa
    import pyarrow.dataset as ds

    if frags is None:
        frags = fragments(bucket, parts, arrow_filesystem())
    if not frags:
        return None
    filesystem = frags[0].filesystem
    schema = frags[0].physical_schema                 # the first part's footer
    if not keep_pandas_metadata:
        schema = schema.remove_metadata()
    keep = projected(schema.names, columns, index_columns(schema))
    expression = filter_expression(trace_filters, schema, keep)
    frags = chunk_fragments(frags, keep)
    dataset = ds.FileSystemDataset(frags, schema=schema, format=_format(), filesystem=filesystem)
    t0 = time.perf_counter()
    table = dataset.to_table(columns=keep, filter=expression, use_threads=True,
                             fragment_readahead=fragment_readahead(len(frags)))
    log.info("read %d rows x %d columns from %d part(s) of s3://%s in %.2f s (%d bytes in memory)%s",
             table.num_rows, table.num_columns, len(frags), bucket, time.perf_counter() - t0, table.nbytes,
             " with a pushed-down filter" if expression is not None else "")
    return table if isinstance(table, pa.Table) else pa.table(table)


def chunk_bytes() -> int:
    return max(1, _env_int("STRATABI_ARROW_CHUNK_MB", 64)) << 20


def chunk_fragments(frags: list, columns) -> list:
    """Each part as fragments of consecutive row groups holding about STRATABI_ARROW_CHUNK_MB (64) of
    the columns read, in order. pyarrow pre-buffers a whole fragment's column chunks before decoding
    it, so a 1 GB single object read as one fragment held its compressed bytes and the decoded table
    at once (benchmark, 50M rows: +0.8 GB at the peak); in chunks, fragment_readahead bounds what is
    in flight. The footers are read in parallel (one ranged GET each) unless already read."""
    if not frags:
        return frags
    read_footers(frags)
    target = chunk_bytes()
    out = []
    for frag in frags:
        meta = frag.metadata
        if meta.num_row_groups <= 1:
            out.append(frag)
            continue
        wanted = set(columns) if columns else None
        ids, size = [], 0
        for g in range(meta.num_row_groups):
            group = meta.row_group(g)
            size += sum(group.column(i).total_compressed_size for i in range(group.num_columns)
                        if wanted is None or group.column(i).path_in_schema.split(".")[0] in wanted)
            ids.append(g)
            if size >= target:
                out.append(frag.subset(row_group_ids=ids))
                ids, size = [], 0
        if ids:
            out.append(frag.subset(row_group_ids=ids))
    return out


def to_frame(table):
    """pandas from Arrow without holding both copies: split blocks (no consolidation), and each
    column's Arrow buffers released as soon as it is converted."""
    return exact.frame(table, split_blocks=True, self_destruct=True)


def empty_frame(schema: tuple[tuple[str, str], ...], columns=None):
    import pandas as pd
    names = [name for name, _ in schema]
    keep = projected(names, columns) or names
    return pd.DataFrame({name: pd.Series([], dtype=_pandas_dtype(dict(schema)[name])) for name in keep})


def _pandas_dtype(type_name: str):
    kind = _type_kind(type_name)
    return {"float": "float64", "int": "float64", "bool": "bool", "time": "datetime64[ns]"}.get(kind, "object")


# ---------------------------------------------------------------- filters pushed to the read --
def filter_expression(trace_filters, schema, names=None):
    """An Arrow filter for the rows every trace of a chart keeps, or None. `trace_filters` comes
    from projection.figure_filters: per trace, the filter transforms it applies before anything
    else changes its rows. Only filters shared by every trace are pushed down, and only those whose
    Arrow meaning is exactly pandas' (the binder still applies every filter afterwards)."""
    if not trace_filters or schema is None:
        return None
    names = list(names or schema.names)      # what the binder will see: the columns read
    per_trace = []
    for filters in trace_filters:
        canon = set()
        for f in filters:
            col = _resolve(f.get("target", "x"), f.get("attrs") or {}, names)
            if col is not None:
                canon.add((col, str(f.get("operation", "=")), json.dumps(f.get("value"), sort_keys=True, default=str)))
        per_trace.append(canon)
    common = set.intersection(*per_trace) if per_trace else set()
    expressions = [e for e in (_expression(col, op, json.loads(value), schema) for col, op, value in sorted(common))
                   if e is not None]
    if not expressions:
        return None
    out = expressions[0]
    for e in expressions[1:]:
        out = out & e
    return out


def _resolve(ref, attrs: dict, names) -> str | None:
    if not isinstance(ref, str) or not ref:
        return None
    name = ref[1:] if ref.startswith("@") else ref
    if name in names:
        return name
    attr = attrs.get(name)
    return attr if isinstance(attr, str) and attr in names else None


def _type_kind(type_name: str) -> str:
    t = str(type_name).strip().lower()
    if t in ("double", "float", "float64", "float32", "halffloat", "float16"):
        return "float"
    if re.fullmatch(r"u?int(8|16|32|64)", t):
        return "int"
    if t in ("bool", "boolean"):
        return "bool"
    if t in ("string", "large_string", "utf8", "large_utf8"):
        return "text"
    if t in ("binary", "large_binary") or t.startswith("fixed_size_binary"):
        return "binary"
    if t.startswith("timestamp"):
        return "time"
    if t.startswith("date"):
        return "date"
    if t.startswith("dictionary"):
        return "dict"
    if t.startswith("decimal"):
        return "decimal"
    if t.startswith(("time32", "time64", "duration")):
        return "duration"
    if t == "null":
        return "null"
    return "nested"


def _scalar(value, arrow_type):
    """`value` as an Arrow scalar of the column's own type, where pandas compares the same way, or
    None (not pushed down; the binder still filters). A number is pushed only when the column's type
    holds it exactly: 2.5 against an integer column, 300 against uint8 or 1e40 against float32 are
    left to the binder, never rounded or wrapped into another value."""
    import pyarrow as pa

    kind = _type_kind(str(arrow_type))
    if kind in ("float", "int"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if kind == "int":
            if isinstance(value, float):
                if not value.is_integer():
                    return None
                value = int(value)
            try:
                return pa.scalar(value, type=arrow_type)        # out of the type's range: raises
            except (pa.ArrowInvalid, OverflowError, TypeError, ValueError):
                return None
        try:
            scalar = pa.scalar(value, type=arrow_type)          # numpy compares in the column's float type too
        except (pa.ArrowInvalid, OverflowError, TypeError, ValueError):
            return None
        if not math.isfinite(scalar.as_py()):                   # overflowed the column's float type
            return None
        return scalar
    if kind == "text":
        return pa.scalar(value, type=arrow_type) if isinstance(value, str) else None
    if kind == "bool":
        return pa.scalar(value, type=arrow_type) if isinstance(value, bool) else None
    if kind == "time" and isinstance(value, str) and getattr(arrow_type, "tz", None) is None:
        import pandas as pd
        try:
            ts = pd.Timestamp(value)
        except (ValueError, TypeError):
            return None
        if ts.tzinfo is not None or ts is pd.NaT:
            return None
        try:
            return pa.scalar(ts.to_datetime64().astype("datetime64[ns]"), type=pa.timestamp("ns")).cast(arrow_type)
        except Exception:  # noqa: BLE001 - would lose precision: not pushed
            return None
    return None


def _expression(col: str, op: str, value, schema):
    import pyarrow.dataset as ds

    try:
        arrow_type = schema.field(col).type
    except KeyError:
        return None
    f = ds.field(col)
    if op in ("{}",):
        values = value if isinstance(value, list) else [value]
        # pandas' isin on a float32 column compares in float64 (0.1 never matches), Arrow in float32:
        # not pushed. Every value must be exactly the column's type, so the set is never rounded.
        if not values or str(arrow_type) in ("float", "halffloat"):
            return None
        scalars = [_scalar(v, arrow_type) for v in values]
        if any(s is None for s in scalars):
            return None
        try:
            import pyarrow as pa
            return f.isin(pa.array([s.as_py() for s in scalars], type=arrow_type))
        except Exception:  # noqa: BLE001
            return None
    if op in ("[]", "()", "[)", "(]"):
        if not (isinstance(value, list) and len(value) == 2):
            return None
        lo, hi = (_scalar(v, arrow_type) for v in value)
        if lo is None or hi is None:
            return None
        lower = (f >= lo) if op[0] == "[" else (f > lo)
        upper = (f <= hi) if op[1] == "]" else (f < hi)
        return lower & upper
    compare = {"=": lambda s: f == s, "<": lambda s: f < s, "<=": lambda s: f <= s,
               ">": lambda s: f > s, ">=": lambda s: f >= s}
    # "!=" and "}{" are not pushed: pandas keeps missing values for them, Arrow would drop them.
    if op not in compare or isinstance(value, list):
        return None
    scalar = _scalar(value, arrow_type)
    return None if scalar is None else compare[op](scalar)


# ----------------------------------------------------------------------- memory estimates --
@dataclass
class Estimate:
    rows: int
    columns: int
    arrow_bytes: int
    pandas_bytes: int
    peak_bytes: int
    label: str = ""

    def describe(self) -> str:
        if self.label:
            return self.label
        return f"{self.rows:,} rows x {self.columns} column{'s' if self.columns != 1 else ''}"


# Bytes per value: (in Arrow, in pandas). Integers count 8 in pandas: with a missing value they
# become float64.
_FIXED = {"float": None, "int": None, "bool": (1, 1), "time": (8, 8), "duration": (8, 8), "date": (4, 48),
          "null": (0, 8), "decimal": (16, 104), "nested": (32, 160)}
DEFAULT_TEXT_BYTES = 24
PEAK_FACTOR_DEFAULT = 1.0
MIN_PEAK_FACTOR = 0.75     # measured peaks were about 0.7 of the estimate: lower would let loads run out


def _fixed_widths(type_name: str) -> tuple[int, int]:
    t = str(type_name).strip().lower()
    kind = _type_kind(t)
    if kind == "float":
        return (2 if "16" in t or t == "halffloat" else 4 if t in ("float", "float32") else 8), 8
    if kind == "int":
        bits = int(re.sub(r"\D", "", t) or 64)
        return bits // 8, 8
    return _FIXED.get(kind) or (32, 160)


def column_cost(type_name: str, rows: int, text_bytes: float | None = None, low_cardinality: bool = False):
    """(Arrow bytes, pandas bytes) of one column of `rows` values."""
    kind = _type_kind(type_name)
    if kind in ("text", "binary", "dict"):
        avg = DEFAULT_TEXT_BYTES if text_bytes is None else max(1.0, float(text_bytes))
        arrow = rows * (4 + avg)
        # pandas: an object pointer per row, plus a Python str per distinct value (pyarrow shares
        # repeated values); unknown cardinality counts every value as distinct.
        distinct = min(rows, max(1, int((1 << 20) / avg))) if low_cardinality or kind == "dict" else rows
        pandas = rows * 8 + distinct * (49 + avg)
        return int(arrow), int(pandas)
    a, p = _fixed_widths(type_name)
    return rows * a, rows * p


def peak_factor() -> float:
    try:
        return max(MIN_PEAK_FACTOR, float(os.getenv("STRATABI_RESULT_MEMORY_FACTOR", "") or PEAK_FACTOR_DEFAULT))
    except ValueError:
        return PEAK_FACTOR_DEFAULT


def estimate(rows: int, columns: list[tuple[str, str, float | None, bool]]) -> Estimate:
    """What loading `rows` rows of `columns` [(name, arrow type, average text bytes or None,
    low cardinality)] takes. Peak: the Arrow table and the pandas frame both held (conversion
    releases each Arrow column as it goes, so this over-counts; the benchmark's peaks are below it,
    docs/result-layouts.md), times STRATABI_RESULT_MEMORY_FACTOR (1.0)."""
    arrow = pandas = 0
    for _, type_name, text_bytes, low in columns:
        a, p = column_cost(type_name, rows, text_bytes, low)
        arrow += a
        pandas += p
    return Estimate(rows=rows, columns=len(columns), arrow_bytes=arrow, pandas_bytes=pandas,
                    peak_bytes=int((arrow + pandas) * peak_factor()) + (16 << 20))


def footer_columns(metadata, schema, names: list[str] | None, scale_rows: int | None = None):
    """[(name, type, average text bytes, low cardinality)] for `names` (None: all) from a Parquet
    footer: text sizes from the column chunks' uncompressed bytes and their min/max lengths."""
    wanted = list(schema.names) if names is None else [n for n in schema.names if n in set(names)]
    stats: dict[str, list] = {n: [0, 0, 0, False] for n in wanted}   # bytes, rows, max len, dictionary
    try:
        for g in range(metadata.num_row_groups):
            group = metadata.row_group(g)
            for i in range(group.num_columns):
                chunk = group.column(i)
                top = chunk.path_in_schema.split(".")[0]
                if top not in stats:
                    continue
                entry = stats[top]
                entry[0] += chunk.total_uncompressed_size
                entry[1] += chunk.num_values
                entry[3] = entry[3] or bool(chunk.has_dictionary_page)
                st = chunk.statistics
                if st is not None and st.has_min_max and isinstance(st.max, (str, bytes)):
                    entry[2] = max(entry[2], len(st.max), len(st.min))
    except Exception:  # noqa: BLE001 - no usable statistics: type sizes only
        pass
    out = []
    for name in wanted:
        type_name = str(schema.field(name).type)
        bytes_, values, longest, dictionary = stats[name]
        text = None
        low = False
        if _type_kind(type_name) in ("text", "binary", "dict"):
            per_row = bytes_ / values if values else None
            text = max(float(longest or 0) * 0.75, per_row or 0.0, 1.0) if (longest or per_row) else None
            low = dictionary and per_row is not None and per_row < 4
        out.append((name, type_name, text, low))
    return out


# --------------------------------------------------------------------- memory of this task --
def _read_int(path: str) -> int | None:
    try:
        with open(path, encoding="ascii") as fh:
            raw = fh.read().strip()
    except OSError:
        return None
    return None if raw in ("", "max") else int(raw) if raw.isdigit() else None


def _stat_value(path: str, name: str) -> int:
    try:
        with open(path, encoding="ascii") as fh:
            for line in fh:
                key, _, value = line.partition(" ")
                if key == name:
                    return int(value.strip())
    except (OSError, ValueError):
        pass
    return 0


def memory_status() -> tuple[int, int, str] | None:
    """(limit, in use, where from) for this container: its cgroup (a container's memory limit; page
    cache that can be dropped is not counted as in use), else the machine's. None when unknown."""
    limit = _read_int("/sys/fs/cgroup/memory.max")
    if limit is not None:
        current = _read_int("/sys/fs/cgroup/memory.current") or 0
        return limit, max(0, current - _stat_value("/sys/fs/cgroup/memory.stat", "inactive_file")), "cgroup v2"
    limit = _read_int("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    if limit is not None and limit < (1 << 60):
        usage = _read_int("/sys/fs/cgroup/memory/memory.usage_in_bytes") or 0
        inactive = _stat_value("/sys/fs/cgroup/memory/memory.stat", "total_inactive_file")
        return limit, max(0, usage - inactive), "cgroup v1"
    try:
        info = {}
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                info[key] = int(rest.strip().split()[0]) * 1024
        return info["MemTotal"], info["MemTotal"] - info["MemAvailable"], "meminfo"
    except (OSError, KeyError, ValueError, IndexError):
        return None


_reserved = 0                       # this process's reservations, when no shared ledger is available
_reserved_lock = threading.Lock()
LEDGER_NAME = "stratabi-memory-reservations.json"


def _ledger_path() -> str | None:
    """The reservations of every worker of this task, one small JSON file in /dev/shm (else the
    temp directory) that gunicorn's workers share. STRATABI_RESULT_MEMORY_LEDGER names another;
    "off" keeps reservations per process."""
    raw = os.getenv("STRATABI_RESULT_MEMORY_LEDGER", "").strip()
    if raw.lower() == "off":
        return None
    if raw:
        return raw
    import tempfile
    base = "/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir()
    return os.path.join(base, LEDGER_NAME)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True
    return True


@contextmanager
def _ledger():
    """The task's reservations under an exclusive lock: a list to read and change, written back on
    exit. Entries of workers that are gone, or older than STRATABI_RESULT_MEMORY_LEDGER_TTL (1800 s),
    are dropped. Yields None where there is no shared ledger (no fcntl: not Linux; or turned off)."""
    path = _ledger_path()
    try:
        import fcntl
    except ImportError:
        fcntl = None
    if fcntl is None or path is None:
        yield None
        return
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        log.warning("memory reservations stay per process: %s", exc)
        yield None
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with os.fdopen(os.dup(fd), "r", encoding="utf-8") as fh:
            raw = fh.read()
        try:
            entries = json.loads(raw) if raw.strip() else []
        except ValueError:
            entries = []
        ttl = max(60, _env_int("STRATABI_RESULT_MEMORY_LEDGER_TTL", 1800))
        now = time.time()
        entries = [e for e in entries if isinstance(e, dict) and isinstance(e.get("pid"), int)
                   and isinstance(e.get("bytes"), int) and now - float(e.get("at") or 0) < ttl and _alive(e["pid"])]
        yield entries
        body = json.dumps(entries).encode("utf-8")
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, body)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _committed(entries: list[dict] | None, used: int) -> int:
    """Memory the reservations still claim beyond what the task already uses. A load counts from the
    usage when it reserved (`base`) up to base + its estimate; what it has allocated so far is in
    `used` already, so a reservation is never counted twice."""
    if entries is None:
        return _reserved
    if not entries:
        return 0
    base = min(int(e.get("base") or used) for e in entries)
    return max(0, base + sum(e["bytes"] for e in entries) - used)


def _gb(n: float) -> str:
    return f"{n / 2**30:.1f} GB" if n >= 2**30 * 0.95 else f"{max(1, round(n / 2**20)):,} MB"


def refusal(est: Estimate, what: str = "this result", reserved_bytes: int = 0) -> str | None:
    """Why loading `est` does not fit, or None when it does: more than the task has left (less a
    reserve for the rest of the app, STRATABI_RESULT_MEMORY_RESERVE_MB, 256, at most a tenth of the
    task), or more than STRATABI_RESULT_MEMORY_MB when that is set."""
    if not memory_check_enabled():
        return None
    advice = ("Bind fewer columns, filter or aggregate in the query, or run StrataBI where it has more memory "
              f"(sizing: {HELP}).")
    cap_mb = _env_int("STRATABI_RESULT_MEMORY_MB", 0)
    if cap_mb and est.peak_bytes > cap_mb << 20:
        return (f"Too large to load: {what} needs about {_gb(est.peak_bytes)} of memory to show "
                f"({est.describe()}), more than this deployment allows for one result "
                f"(STRATABI_RESULT_MEMORY_MB = {cap_mb:,}). {advice}")
    status = memory_status()
    if status is None:
        return None
    limit, used, _ = status
    reserve = min(_env_int("STRATABI_RESULT_MEMORY_RESERVE_MB", 256) << 20, limit // 10)
    free = limit - used - reserved_bytes - reserve
    if est.peak_bytes > free:
        return (f"Too large to load: {what} needs about {_gb(est.peak_bytes)} of memory to show "
                f"({est.describe()}), and this StrataBI task has about {_gb(max(0, free))} free of "
                f"{_gb(limit)}. {advice}")
    return None


def check_fits(est: Estimate, what: str = "this result") -> None:
    with check_and_reserve(est, what):
        pass


@contextmanager
def check_and_reserve(est: Estimate, what: str = "this result"):
    """Check that `est` fits, then count it as in use until the block ends (hold it until the frame
    exists), so loads running at the same time - in this worker or another worker of the task - do
    not each see the same free memory. Reservations of every worker are in one ledger file
    (_ledger); without one (not Linux) they are per process."""
    global _reserved
    if not memory_check_enabled():
        yield
        return
    token = f"{os.getpid()}-{threading.get_ident()}-{time.monotonic_ns()}"
    status = memory_status()
    used = status[1] if status else 0
    with _reserved_lock:
        with _ledger() as entries:
            reason = refusal(est, what, _committed(entries, used))
            if reason:
                raise ResultTooLarge(reason)
            if entries is None:
                _reserved += est.peak_bytes
            else:
                entries.append({"pid": os.getpid(), "id": token, "bytes": int(est.peak_bytes), "base": int(used),
                                "at": time.time()})
            shared = entries is not None
    try:
        yield
    finally:
        with _reserved_lock:
            if shared:
                with _ledger() as entries:
                    if entries is not None:
                        entries[:] = [e for e in entries if e.get("id") != token]
            else:
                _reserved -= est.peak_bytes


# ---------------------------------------------------------------------- loading, end to end --
def load_prefix(status: dict, columns=None, *, page_rows: int | None = None, trace_filters=None):
    """A prefix-layout result: a DataFrame, or a PagedResult for a table with more rows than it
    sends at once."""
    source = prefix_source(status)
    manifest = source.manifest
    if page_rows and source.rows > page_rows:
        return mark_cut(PagedResult(source, projected(source.names, columns)), manifest.cut)
    if not source.parts:
        return mark_cut(empty_frame(manifest.schema, columns), manifest.cut)
    filesystem = arrow_filesystem()
    frags = verified_fragments(source, filesystem)
    keep = projected(manifest.names, columns)
    est = footer_estimate(frags, keep)
    with check_and_reserve(est):           # held until the frame exists: pandas conversion is the peak
        table = read_table(source.bucket, source.parts, columns, trace_filters,
                           keep_pandas_metadata=len(source.parts) == 1, frags=frags)
        return mark_cut(to_frame(table), manifest.cut)


def footer_estimate(frags: list, keep: list[str] | None) -> Estimate:
    """What loading `keep` (None: every column) of these fragments takes, from their footers: the
    rows they hold, the column types they store, text sized from every part's statistics (the
    largest per column)."""
    rows, per_column = 0, {}
    for frag in frags:
        meta = frag.metadata
        rows += meta.num_rows
        for name, type_name, text, low in footer_columns(meta, frag.physical_schema, keep):
            seen = per_column.get(name)
            if seen is None:
                per_column[name] = [type_name, text, low]
            else:
                if text is not None:
                    seen[1] = max(seen[1] or 0.0, text)
                seen[2] = seen[2] and low
    return estimate(rows, [(n, t, text, low) for n, (t, text, low) in per_column.items()])


def single_source(bucket: str, key: str, size: int, rows: int, names: list[str], status: dict | None = None,
                  etag: str | None = None):
    status = status or {}
    return ResultSource(bucket=bucket, parts=(Part(key, rows, size),), layout=LAYOUT_SINGLE, rows=rows,
                        names=names, run_id=str(status.get("run_id") or ""),
                        execution_id=str(status.get("execution_id") or ""), etag=str(etag or ""))


def load_single(bucket: str, key: str, size: int, columns=None, *, trace_filters=None, metadata=None,
                schema=None):
    """A large single Parquet object through the dataset reader, after the memory check."""
    if metadata is None or schema is None:
        frag = fragments(bucket, [Part(key, 0, size)])[0]
        frag.ensure_complete_metadata()
        metadata, schema = frag.metadata, frag.physical_schema
    keep = projected(schema.names, columns, index_columns(schema))
    est = estimate(metadata.num_rows, footer_columns(metadata, schema, keep))
    with check_and_reserve(est):           # held until the frame exists: pandas conversion is the peak
        table = read_table(bucket, [Part(key, metadata.num_rows, size)], columns, trace_filters)
        return mark_cut(to_frame(table), cut_from_metadata(metadata.metadata))


def whole_read_estimate(size: int, kind: str) -> Estimate:
    """A result read whole (CSV, or Parquet with projection off): its bytes, the parsed frame
    (about 3x the bytes for CSV text, 4x for compressed Parquet)."""
    factor = 3 if kind == "csv" else 4
    return Estimate(rows=0, columns=0, arrow_bytes=size, pandas_bytes=size * factor,
                    peak_bytes=int(size * (factor + 1) * peak_factor()),
                    label=f"a {_gb(size)} {kind.upper()} object read whole")


# ---------------------------------------------------------------------- paged table results --
class PagedResult:
    """A table result with more rows than the grid takes at once. Nothing is loaded: the grid asks
    for rows as it pages (core/table_pages.py), and only the row groups holding them are read."""

    def __init__(self, source: ResultSource, columns: list[str] | None):
        self.source = source
        self.columns_read = columns
        self.names = list(columns) if columns else list(source.names)
        self.cut: Cut | None = None

    @property
    def rows(self) -> int:
        return self.source.rows

    def __len__(self) -> int:
        return self.source.rows

    def read_rows(self, start: int, end: int):
        return readable(read_rows, self.source, self.columns_read, start, end)


_frag_cache: OrderedDict = OrderedDict()           # (tag, bucket, key) -> fragment with metadata
_group_cache: OrderedDict = OrderedDict()          # (tag, bucket, key, group, columns) -> Arrow table
_page_lock = threading.Lock()
_group_cache_bytes = 0


_decoding: dict = {}                               # row-group key -> lock: one decode per group at a time
STREAM_BATCH_ROWS = 65_536


def _page_cache_cap() -> int:
    return max(0, _env_int("STRATABI_TABLE_PAGE_CACHE_MB", 256)) << 20


def _page_group_cap() -> int:
    """A row group whose decoded columns are larger than this is never decoded whole for a page: its
    rows are streamed batch by batch (STRATABI_TABLE_PAGE_GROUP_MB, 128)."""
    return max(1, _env_int("STRATABI_TABLE_PAGE_GROUP_MB", 128)) << 20


def _fragment(source: ResultSource, part: Part):
    key = (source.cache_tag(), source.bucket, part.key, part.size)
    with _page_lock:
        frag = _frag_cache.get(key)
        if frag is not None:
            _frag_cache.move_to_end(key)
            return frag
    frag = fragments(source.bucket, [part])[0]
    frag.ensure_complete_metadata()
    if source.manifest is not None:
        _check_part(part, frag, list(source.manifest.schema))
    with _page_lock:
        _frag_cache[key] = frag
        while len(_frag_cache) > 512:
            _frag_cache.popitem(last=False)
    return frag


def group_estimate(frag, group: int, keep: list[str] | None) -> Estimate:
    """What decoding row group `group` of `keep` takes in Arrow, from the footer."""
    meta = frag.metadata
    one = meta.row_group(group)
    cols = footer_columns(meta, frag.physical_schema, keep)
    est = estimate(one.num_rows, cols)
    return Estimate(rows=one.num_rows, columns=len(cols), arrow_bytes=est.arrow_bytes, pandas_bytes=0,
                    peak_bytes=est.arrow_bytes + (16 << 20), label=f"a row group of {one.num_rows:,} rows")


def _row_group(source: ResultSource, part: Part, frag, group: int, columns):
    """Row group `group`, decoded whole: cached (STRATABI_TABLE_PAGE_CACHE_MB), checked against the
    task's memory first, and decoded once however many viewers ask for it at the same moment."""
    global _group_cache_bytes
    key = (source.cache_tag(), source.bucket, part.key, part.size, group, tuple(columns or ()))
    with _page_lock:
        hit = _group_cache.get(key)
        if hit is not None:
            _group_cache.move_to_end(key)
            return hit
        slot = _decoding.setdefault(key, [threading.Lock(), 0])
        slot[1] += 1
    try:
        with slot[0]:                              # a second request for the group waits for the first
            with _page_lock:
                hit = _group_cache.get(key)
                if hit is not None:
                    _group_cache.move_to_end(key)
                    return hit
            keep = projected(frag.physical_schema.names, columns)
            with check_and_reserve(group_estimate(frag, group, keep), "this page of the table"):
                table = frag.subset(row_group_ids=[group]).to_table(columns=keep)
            cap = _page_cache_cap()
            with _page_lock:
                if table.nbytes <= cap:
                    _group_cache[key] = table
                    _group_cache_bytes += table.nbytes
                    while _group_cache_bytes > cap and _group_cache:
                        _, old = _group_cache.popitem(last=False)
                        _group_cache_bytes -= old.nbytes
            return table
    finally:
        with _page_lock:
            slot[1] -= 1
            if slot[1] <= 0:
                _decoding.pop(key, None)


def _streamed_rows(frag, group: int, columns, lo: int, hi: int):
    """Rows [lo, hi) of a row group too large to decode whole: read batch by batch, column chunks not
    pre-buffered, nothing kept past `hi`. Memory stays at about one batch; time grows with `hi`."""
    import pyarrow as pa
    import pyarrow.dataset as ds

    keep = projected(frag.physical_schema.names, columns)
    options = ds.ParquetFragmentScanOptions(pre_buffer=False)
    pieces, offset = [], 0
    for batch in frag.subset(row_group_ids=[group]).to_batches(
            columns=keep, batch_size=STREAM_BATCH_ROWS, fragment_scan_options=options, use_threads=False,
            batch_readahead=0, fragment_readahead=0):
        n = batch.num_rows
        if offset + n > lo:
            start = max(lo, offset) - offset
            pieces.append(batch.slice(start, min(hi, offset + n) - offset - start))
        offset += n
        if offset >= hi:
            break
    if not pieces:
        return None
    return pa.Table.from_batches(pieces)


def read_rows(source: ResultSource, columns, start: int, end: int):
    """Rows [start, end) of the result as an Arrow table: the parts and row groups that hold them,
    found from the manifest's part rows and each part's footer (cached per process)."""
    import pyarrow as pa

    start, end = max(0, int(start)), min(int(end), source.rows)
    pieces = []
    offset = 0
    for part in source.parts:
        part_end = offset + part.rows
        if part.rows and part_end > start and offset < end:
            frag = _fragment(source, part)
            meta = frag.metadata
            g_offset = offset
            for g in range(meta.num_row_groups):
                g_rows = meta.row_group(g).num_rows
                g_end = g_offset + g_rows
                if g_rows and g_end > start and g_offset < end:
                    lo, hi = max(start, g_offset) - g_offset, min(end, g_end) - g_offset
                    keep = projected(frag.physical_schema.names, columns)
                    if group_estimate(frag, g, keep).arrow_bytes > _page_group_cap():
                        table = _streamed_rows(frag, g, columns, lo, hi)
                        if table is not None:
                            pieces.append(table)
                    else:
                        table = _row_group(source, part, frag, g, columns)
                        pieces.append(table.slice(lo, hi - lo))
                g_offset = g_end
                if g_offset >= end:
                    break
        offset = part_end
        if offset >= end:
            break
    if not pieces:
        return None
    return pa.concat_tables([p.replace_schema_metadata(None) for p in pieces])
