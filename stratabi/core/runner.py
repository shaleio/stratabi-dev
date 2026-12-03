# stratabi/core/runner.py

import hashlib
import json
import os
import time
from datetime import datetime, timezone
import uuid
import re
import boto3
from botocore.exceptions import ClientError
from stratabi.core.athena_runner import AthenaRunner
from stratabi.core.text_utils import coerce_lines
from stratabi.core.lambda_runner import (
    LambdaTimeout,
    SYNC_TIMEOUT_MAX,
    deadline_fields,
    invoke_lambda_sync,
    invoke_lambda_async,
    resolve_module_for_execution,
    tile_budget_seconds,
)
from stratabi.core import big_results
from stratabi.core.big_results import BigResultError, ResultTooLarge
from stratabi.core.projection import load_options
from stratabi.core.s3_loader import load_result_from_status, load_result_from_s3
from stratabi.core.source_macros import SourceMacroResolver


STATUS_TABLE_NAME = os.getenv("STRATABI_TILE_STATUS_TABLE", "stratabi_tile_status")

# Created lazily (not at import) with an explicit region so `import stratabi.core.runner`
# never raises NoRegionError, and a .env with only AWS_REGION resolves. See N7/N12.
_status_table = None


def _get_status_table():
    global _status_table
    if _status_table is None:
        from stratabi.core.config import aws_region
        _status_table = boto3.resource("dynamodb", region_name=aws_region()).Table(STATUS_TABLE_NAME)
    return _status_table

DEPLOYMENT_ID = os.getenv("STRATABI_DEPLOYMENT_ID", "default")
RESULT_PREFIX = os.getenv("STRATABI_RESULT_PREFIX", "runtime/results").strip("/")
BUCKET = os.getenv("STRATABI_SYSTEM_BUCKET", "")

BLOCK_RESULT_DEFAULTS = {
    "plotly": {
        "result_kind": "dataframe",
        "result_format": "parquet",
        "result_name": "result.parquet",
    },
    "plotly_resampler": {
        "result_kind": "dataframe",
        "result_format": "parquet",
        "result_name": "result.parquet",
    },
    "table": {
        "result_kind": "dataframe",
        "result_format": "parquet",
        "result_name": "result.parquet",
    },
    "markdown": {
        "result_kind": "artifact",
        "result_format": "md",
        "result_name": "result.md",
    },
    "raw_html": {
        "result_kind": "artifact",
        "result_format": "html",
        "result_name": "result.html",
    },
    "image": {
        "result_kind": "artifact",
        "result_format": "png",
        "result_name": "result.png",
    },
    "input_select": {
        "result_kind": "json",
        "result_format": "json",
        "result_name": "result.json",
    },
    "input_range": {
        "result_kind": "json",
        "result_format": "json",
        "result_name": "result.json",
    },
    "input_text": {
        "result_kind": "json",
        "result_format": "json",
        "result_name": "result.json",
    },
    "button": {
        "result_kind": "json",
        "result_format": "json",
        "result_name": "result.json",
    },
}

# What a module reports about where its result is (module Lambda contract, docs/result-layouts.md):
# "single" (one object at result_s3_key, the default) or "prefix" (Parquet parts and a manifest under
# result_s3_key without its extension). A sync answer's are copied to the status row, as the status
# writer stores an async report's.
RESULT_LAYOUT_FIELDS = ("result_layout", "result_manifest_key")
RESULT_CUT_FIELDS = ("truncated", "truncated_reason", "rows")     # a sync answer's cut marker, kept in its row


def _load_kwargs(block) -> dict:
    """The loader's arguments for a tile's block: the columns it reads, and - only when they apply
    - the rows a table takes before it pages and the filters every trace of a chart applies."""
    opts = load_options(block)
    kwargs = {"columns": opts["columns"]}
    for name in ("page_rows", "trace_filters"):
        if opts[name]:
            kwargs[name] = opts[name]
    return kwargs


def load_for_block(status: dict, block):
    """A finished run's result, loaded for `block` (s3_loader.load_result_from_status). A result the
    module cut (truncated: in its manifest or footer, read by the loader, or in the status row) carries
    that for the tile's notice (big_results.cut_of)."""
    result = load_result_from_status(status, **_load_kwargs(block))
    return big_results.mark_cut(result, big_results.cut_from_status(status))


def _ttl_epoch() -> int:
    ttl_seconds = int(os.getenv("STRATABI_STATUS_TTL_SECONDS", "86400"))
    return int(time.time()) + ttl_seconds

def _normalize_runtime_session_id(runtime_session_id: str | None) -> str:
    return runtime_session_id or "shared"

def _dashboard_tile_key(dashboard_key: str, tile_id: str) -> str:
    return f"{DEPLOYMENT_ID}#{_dashboard_key_hash(dashboard_key)}#{tile_id}"

def _runtime_tile_key(
    dashboard_key: str,
    runtime_session_id: str | None,
    tile_id: str,
) -> str:
    session_id = _normalize_runtime_session_id(runtime_session_id)
    return f"{DEPLOYMENT_ID}#{_dashboard_key_hash(dashboard_key)}#{session_id}#{tile_id}"


def _input_hash(inputs: dict | None) -> str:
    raw = json.dumps(inputs or {}, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]

def _dashboard_key_hash(dashboard_key: str) -> str:
    raw = str(dashboard_key or "default").encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def _execution_mode(tile: dict) -> str:
    return (
        tile.get("load", {})
        .get("mode", "load_once")
    )

def _result_s3_key(
    *,
    dashboard_key_hash: str,
    runtime_session_id: str,
    tile_id: str,
    run_id: str,
    result_name: str,
) -> str:
    return (
        f"{RESULT_PREFIX}/"
        f"dash={dashboard_key_hash}/"
        f"session={runtime_session_id}/"
        f"tile={tile_id}/"
        f"run={run_id}/"
        f"{result_name}"
    )

def _prepare_sql(sql: str, params: dict | None, inputs: dict | None) -> str:
    """The tile's SQL with its source macros resolved and its :params replaced by quoted literals.

    Order matters (fixed in 1.9.4): source macros are resolved on the author's SQL first, never on a
    viewer's values, and every :param is replaced in one pass over that SQL. Before, each param was
    substituted over the whole text in turn, values included, so a value containing ':other' had the
    other param's literal inserted inside its quotes (two values could break out of the literal), a
    backslash in a value was read as a regex escape, and a '!parquet("s3://...")' typed into an input
    was resolved as a macro (a Glue table created over that location)."""
    values: dict = {}
    if params:
        raw_inputs = inputs or {}
        input_values = raw_inputs.get("inputs", raw_inputs)

        for sql_param, input_path in params.items():
            value = input_values

            for part in input_path.split("."):
                if not isinstance(value, dict):
                    value = None
                    break

                value = value.get(part)

                if value is None:
                    break

            if value is None:
                raise ValueError(f"Missing input for SQL param: {sql_param}")

            values[sql_param] = value

    resolver = SourceMacroResolver(
        database=os.getenv("STRATABI_CATALOG_DATABASE", "stratabi")
    )

    resolved = resolver.resolve(sql, ensure_tables=True).resolved_sql
    return _replace_sql_params(resolved, values)

def _sql_literal(value):
    if value is None:
        return "NULL"

    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"

    if isinstance(value, (int, float)):
        return str(value)

    if isinstance(value, (list, tuple)):
        return "(" + ", ".join(_sql_literal(v) for v in value) + ")"

    escaped = str(value).replace("'", "''")
    return f"'{escaped}'"

def _interval_bucket(tile: dict) -> int:
    interval_ms = tile.get("load", {}).get("interval_ms")

    if interval_ms is None:
        interval_ms = int(os.getenv("STRATABI_DEFAULT_INTERVAL_MS", "60000"))

    interval_seconds = max(int(interval_ms / 1000), 1)
    return int(time.time() // interval_seconds)

def _replace_sql_params(sql: str, values: dict) -> str:
    """Replace every :name of `values` in one pass over `sql`. A value's literal is never scanned
    again, so a value containing ':other' stays text, and it is returned by a function, so re.sub
    never reads its backslashes as escapes. Longer names are tried first (':ab' is not ':a')."""
    if not values:
        return sql
    names = sorted(values, key=len, reverse=True)
    pattern = re.compile(":(" + "|".join(re.escape(n) for n in names) + r")\b")
    literals = {name: _sql_literal(value) for name, value in values.items()}
    return pattern.sub(lambda m: literals[m.group(1)], sql)


def _replace_sql_param(sql: str, name: str, value) -> str:
    """One param (kept for callers and tests that use it); see _replace_sql_params."""
    return _replace_sql_params(sql, {name: value})

def _make_run_id(
    tile: dict,
    inputs: dict | None,
    dashboard_key: str,
    runtime_session_id: str | None,
    runtime_event: dict | None = None,
) -> str:
    mode = _execution_mode(tile)
    runtime_event = runtime_event or {}

    payload = {
        "deployment_id": DEPLOYMENT_ID,
        "dashboard_key": dashboard_key,
        "runtime_session_id": _normalize_runtime_session_id(runtime_session_id),
        "tile_id": tile["id"],
        "exec": tile.get("exec"),
        "query": tile.get("query"),
        "mode": mode,
    }

    if mode == "load_once":
        pass

    elif mode == "input":
        payload["inputs"] = inputs or {}

    elif mode == "manual":
        payload["inputs"] = inputs or {}

    elif mode == "interval":
        payload["inputs"] = inputs or {}
        payload["interval_tick"] = runtime_event.get("interval_tick") or _interval_bucket(tile)

    elif mode == "always":
        payload["inputs"] = inputs or {}
        payload["nonce"] = uuid.uuid4().hex

    else:
        payload["inputs"] = inputs or {}

    if runtime_event.get("sync_nonce"):
        payload["sync_nonce"] = runtime_event["sync_nonce"]  # exec.sync: every call is its own run

    raw = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

def _get_tile_status(runtime_tile_key: str, run_id: str) -> dict | None:
    return _get_status_table().get_item(
        Key={
            "runtime_tile_key": runtime_tile_key,
            "run_id": run_id,
        }
    ).get("Item")

def _status_context(
    *,
    dashboard_key: str,
    tile: dict,
    runtime_session_id: str | None,
    inputs: dict | None,
    run_id: str,
    exec_type: str,
    module_id: str | None = None,
    deadline: dict | None = None,
) -> dict:
    now = _now_iso()
    tile_id = tile["id"]

    dashboard_hash = _dashboard_key_hash(dashboard_key)
    session_id = _normalize_runtime_session_id(runtime_session_id)
    result_defaults = _result_defaults_for_tile(tile)

    result_s3_key = _result_s3_key(
        dashboard_key_hash=dashboard_hash,
        runtime_session_id=session_id,
        tile_id=tile_id,
        run_id=run_id,
        result_name=result_defaults["result_name"],
    )

    context = {
        "deployment_id": DEPLOYMENT_ID,
        "dashboard_key": dashboard_key,
        "dashboard_key_hash": dashboard_hash,
        "runtime_session_id": session_id,
        "runtime_tile_key": _runtime_tile_key(
            dashboard_key=dashboard_key,
            runtime_session_id=runtime_session_id,
            tile_id=tile_id,
        ),
        "dashboard_tile_key": _dashboard_tile_key(dashboard_key, tile_id),
        "tile_id": tile_id,
        "run_id": run_id,
        "input_hash": _input_hash(inputs),
        "exec_type": exec_type,

        # result contract
        "block_type": result_defaults["block_type"],
        "result_kind": result_defaults["result_kind"],
        "result_format": result_defaults["result_format"],
        "result_s3_key": result_s3_key,

        #system_bucket
        "system_bucket": BUCKET,

        # latest state
        "created_at": now,
        "updated_at": now,
        "status": "REQUESTED",
        "message": "Async execution requested.",
        "traceback": "",
        "ttl": _ttl_epoch(),

        # This invocation of the run. A run id repeats when a tile runs again with the same inputs; the
        # execution id never does. The status writer applies a module's report (or a Lambda failure
        # record) only to the row of the same execution, and never over its final status, so a late
        # report from an older execution cannot overwrite a newer one. Modules echo status_context.
        "execution_id": uuid.uuid4().hex,
    }

    if deadline:
        # Lambda tiles: budget_ms and deadline_epoch_ms (lambda_runner.deadline_fields). In the row too,
        # so polling can tell when an async run is past its deadline.
        context.update(deadline)

    if module_id:
        context["module_id"] = module_id
        # Who asked. The module contract carries actor / actor_verified / auth_mode. The
        # Developer Edition has no sign-in, so this is always the unverified shared actor —
        # exactly what a module sees from a deployment without auth. Build modules to treat
        # actor_verified=False as "no individual user".
        context.update(_actor_fields())

    return context


def _actor_fields() -> dict:
    return {"actor": "anonymous", "actor_verified": False, "auth_mode": "none"}


def _put_running_status(
    status_context: dict,
    message: str | None = None,
    replace: dict | None = None,
) -> tuple[dict, bool]:
    """Claim the run (write RUNNING). New run: only if no row exists. Re-run of an existing
    row (`replace`): only if the row is still exactly the one we looked at, so two browsers
    retrying at once can't both invoke."""
    item = dict(status_context)

    exec_type = item.get("exec_type", "unknown")

    item["status"] = "RUNNING"
    item["updated_at"] = _now_iso()
    item["message"] = message or f"Async {exec_type} execution invoked."
    item["traceback"] = ""

    if replace is None:
        cond = {"ConditionExpression": (
            "attribute_not_exists(runtime_tile_key) "
            "AND attribute_not_exists(run_id)"
        )}
    else:
        item["attempt"] = int(replace.get("attempt") or 1) + 1
        cond = {
            "ConditionExpression": "#st = :st AND updated_at = :u",
            "ExpressionAttributeNames": {"#st": "status"},
            "ExpressionAttributeValues": {":st": replace.get("status"), ":u": replace.get("updated_at")},
        }

    try:
        _get_status_table().put_item(Item=item, **cond)
        return item, True

    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return item, False
        raise


# A worker that dies before reporting (crash, missing IAM, timeout) leaves its row RUNNING. A row with
# a deadline (an async Lambda tile that declared exec.timeout_seconds) is failed once the deadline plus
# ASYNC_GRACE_SECONDS has passed: a backstop, since a Lambda failure destination normally reports first.
# A row without one (no declared timeout, async Athena, older rows) keeps the rule it always had: it is
# treated as dead after ASYNC_STALE_SECONDS without any report. That measures silence, not run time:
# a job that reports progress may run for as long as it needs.
ASYNC_STALE_SECONDS = int(os.getenv("STRATABI_ASYNC_STALE_SECONDS", "900"))
ASYNC_GRACE_SECONDS = int(os.getenv("STRATABI_ASYNC_GRACE_SECONDS", "60"))
_ACTIVE = ("QUEUED", "PENDING", "RUNNING", "REQUESTED", "PROCESSING")
# TIMEOUT: the module stopped at its deadline and said so ({"status": "TIMEOUT", "message"}). A failure
# of its own kind in the status row; the tile shows it as a failure titled "Timed out".
_FAILED = ("FAILED", "CANCELLED", "TIMEOUT")


def _deadline_ms(status: dict) -> int | None:
    try:
        value = int(status.get("deadline_epoch_ms"))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _is_stale(status: dict) -> bool:
    if str(status.get("status", "")).upper() not in _ACTIVE:
        return False
    deadline = _deadline_ms(status)
    if deadline is not None:
        return time.time() * 1000 > deadline + ASYNC_GRACE_SECONDS * 1000
    try:
        ts = datetime.fromisoformat(str(status.get("updated_at")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return True  # unparseable timestamp on an active row: treat as dead
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - ts).total_seconds() > ASYNC_STALE_SECONDS


def _budget_text(status: dict) -> str:
    try:
        return f"{int(status.get('budget_ms')) // 1000} s"
    except (TypeError, ValueError):
        return "its time budget"


def _timeout_message(message: str | None, status: dict | None = None) -> str:
    """The tile message for a run that ended TIMEOUT: "Timed out: <what the module said>" (error_panel
    shows "Timed out" as the title)."""
    text = str(message or "").strip()
    if text.lower().startswith("timed out"):
        return text
    if not text:
        text = f"The module stopped at its deadline ({_budget_text(status or {})}) before it had a result."
    return f"Timed out: {text}"


def _mark_timed_out(status: dict) -> dict:
    failed = dict(status)
    failed["status"] = "FAILED"
    failed["updated_at"] = _now_iso()
    # Closed by core's backstop, not by the module: the status writer still lets this execution's own late
    # report replace it (a job that finishes after core gave up on it is shown the next time the tile loads).
    failed["closed_by"] = "core"
    if _deadline_ms(status) is not None:
        failed["message"] = (f"Timed out: no result within {_budget_text(status)} (the tile's deadline), and "
                             f"nothing reported in the {ASYNC_GRACE_SECONDS} s after it. The module may have "
                             "stopped without reporting. Use ▷ to run again.")
    else:
        failed["message"] = (f"No completion reported within {ASYNC_STALE_SECONDS // 60} min — the worker "
                             "stopped without reporting. Use ▷ to run again.")
    try:
        _get_status_table().put_item(
            Item=failed,
            ConditionExpression="#st = :st AND updated_at = :u",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={":st": status.get("status"), ":u": status.get("updated_at")},
        )
    except ClientError:
        pass  # someone else updated it first; their state wins
    return failed


def _resolve_existing(status: dict | None, rerun: str | None) -> tuple[dict | None, dict | None]:
    """Decide what to do with an existing status row. Returns (status_to_report, row_to_replace):
    - (row, None)  -> report the row as-is (cached result / still running / failed)
    - (None, row)  -> re-invoke, overwriting `row`
    rerun: None (poll/normal), "retry_failed" (fresh page load), "force" (explicit ▷ run)."""
    if not status:
        return None, None
    st = str(status.get("status", "")).upper()
    stale = _is_stale(status)
    if rerun == "force" and (st not in _ACTIVE or stale):
        return None, status
    if rerun == "retry_failed" and (st in _FAILED or stale):
        return None, status
    if stale:
        return _mark_timed_out(status), None
    return status, None


def _with_extra(payload: dict, event_extra: dict | None) -> dict:
    """Keys a caller adds to a module's event (an html_app operation's `app: {op, args}`). Never one
    core sets itself."""
    for key, value in (event_extra or {}).items():
        payload.setdefault(key, value)
    return payload


# exec.sync tiles reuse a result the way async tiles do. An async tile's run id is the same for the same
# tile, dashboard, runtime session, load mode and inputs, so a second call finds the first run instead of
# starting another. A sync tile whose load.mode reads data (load_once, input, interval) files its calls
# under that same run id, and a call nothing asked to be new (a page load, an input change, a tick of the
# page clock) reuses that run's SUCCEEDED result, for the same inputs and the same viewer, instead of
# calling the Lambda. Everything else calls it every time: ▷, Refresh, a finished action and an app
# operation (rerun "force" or an explicit trigger), and every manual tile (an action: it runs when asked)
# and always tile (new work on every call), whose calls each get their own run id.
_SYNC_CACHED_MODES = ("load_once", "input", "interval")
_SYNC_PASSIVE_TRIGGERS = ("load", "input", "interval")


def _sync_reuses(tile: dict, trigger_kind: str, rerun: str | None) -> bool:
    """Whether this sync call may answer from the tile's last SUCCEEDED result (see above)."""
    return (_execution_mode(tile) in _SYNC_CACHED_MODES and rerun != "force"
            and trigger_kind in _SYNC_PASSIVE_TRIGGERS)


def _sync_cached(runtime_tile_key: str, run_id: str, inputs: dict, block: dict | None):
    """(row, result) of this run id's last SUCCEEDED call when it was for these inputs and this viewer and
    its result still loads; else None (call the Lambda)."""
    try:
        row = _get_tile_status(runtime_tile_key, run_id)
    except Exception:  # noqa: BLE001 - no cache is fine: the Lambda is called
        return None
    if not isinstance(row, dict) or str(row.get("status", "")).upper() != "SUCCEEDED" \
            or not row.get("result_s3_key") or row.get("input_hash") != _input_hash(inputs):
        return None
    if "actor" in row and row.get("actor") != _actor_fields().get("actor"):
        return None
    try:
        return row, load_for_block(row, block)
    except ResultTooLarge as e:   # calling the Lambda again would make the same result
        return row, {"status": "FAILED", "message": str(e)}
    except Exception:  # noqa: BLE001 - e.g. the artifact or its manifest expired: call the Lambda again
        # A SUCCEEDED row whose manifest is missing is an expired result (or a module that reported before
        # writing it): each execution writes its own folder (STEM/<execution_id>/), so another viewer's run
        # never removes or rewrites this row's parts, and a new call writes a folder of its own.
        return None


def _record_sync(status_context: dict, status: str, message: str, answer: dict | None = None) -> dict:
    """Write a sync call's outcome to the status table (lineage, artifact download, the cache). Best-effort:
    never fails the tile. answer: the module's reply, whose result_layout / result_manifest_key are kept."""
    record = dict(status_context)
    for name in RESULT_LAYOUT_FIELDS:
        value = (answer or {}).get(name)
        if isinstance(value, str) and value.strip():
            record[name] = value.strip().lower() if name == "result_layout" else value.strip()
    for name in RESULT_CUT_FIELDS:
        value = (answer or {}).get(name)
        if isinstance(value, bool) or (isinstance(value, int) and value >= 0) or                 (isinstance(value, str) and 0 < len(value.strip()) <= 60):
            record[name] = value.strip() if isinstance(value, str) else value
    record.update(status=status, updated_at=_now_iso(), invocation="sync", message=message, traceback="")
    try:
        _get_status_table().put_item(Item=record)
    except Exception:  # noqa: BLE001
        pass
    return record


def _sync_failed(status_context: dict, status: str, message: str) -> dict:
    _record_sync(status_context, status, message)
    return {"status": "FAILED", "message": message}


def _run_lambda_sync(tile: dict, exec_cfg: dict, inputs: dict, dashboard_key: str,
                     runtime_session_id: str | None, trigger_kind: str = "load", event_extra: dict | None = None,
                     rerun: str | None = None):
    """exec.sync: call the module Lambda and wait for it (RequestResponse) instead of invoking it
    in the background and polling. Same contract as async — the module writes its artifact to
    status_context.result_s3_key and returns {"status", "message"} — so artifacts stay in S3 and
    inspectable, and a module needs no changes to support it. A tile that reads data answers from its
    last result when nothing asked for a new one (_sync_reuses); action tiles call the Lambda every time.

    The event carries budget_ms and deadline_epoch_ms: the tile's budget (the install's sync timeout,
    which exec.timeout_seconds may lower or raise up to SYNC_TIMEOUT_MAX). The module answers before the
    deadline, {"status": "TIMEOUT", "message"} if it ran out of time; core waits the budget plus a margin,
    then fails the tile with its own "Timed out" message."""
    cached_mode = _execution_mode(tile) in _SYNC_CACHED_MODES
    run_id = _make_run_id(tile=tile, inputs=inputs, dashboard_key=dashboard_key,
                          runtime_session_id=runtime_session_id,
                          runtime_event=None if cached_mode else {"sync_nonce": uuid.uuid4().hex})
    if _sync_reuses(tile, trigger_kind, rerun):
        hit = _sync_cached(_runtime_tile_key(dashboard_key=dashboard_key, runtime_session_id=runtime_session_id,
                                             tile_id=tile["id"]), run_id, inputs, tile.get("block"))
        if hit is not None:
            return hit[1]

    try:
        module = resolve_module_for_execution(exec_cfg["module_id"], exec_cfg["lambda_index"])
    except Exception as e:  # noqa: BLE001
        return {"status": "FAILED", "message": f"Failed to resolve module {exec_cfg.get('module_id')}: {e}"}

    budget = tile_budget_seconds(exec_cfg, sync=True)
    deadline = deadline_fields(budget)
    status_context = _status_context(
        dashboard_key=dashboard_key, tile=tile, runtime_session_id=runtime_session_id,
        inputs=inputs, run_id=run_id, exec_type="lambda", module_id=module["module_id"],
        deadline=deadline,
    )
    payload = {
        "deployment_id": DEPLOYMENT_ID,
        "dashboard_key": dashboard_key,
        "runtime_session_id": _normalize_runtime_session_id(runtime_session_id),
        "runtime_tile_key": status_context["runtime_tile_key"],
        "dashboard_tile_key": status_context["dashboard_tile_key"],
        "tile": tile,
        "tile_id": tile["id"],
        "inputs": inputs,
        "run_id": run_id,
        "invocation": "sync",
        "trigger": trigger_kind,
        # How long the module has: answer before deadline_epoch_ms (ms since the epoch, UTC).
        "budget_ms": deadline["budget_ms"],
        "deadline_epoch_ms": deadline["deadline_epoch_ms"],
        # No status writer: core records the outcome itself once the call returns.
        "status_writer_lambda_arn": None,
        "status_context": status_context,
        "module": {
            "module_id": module["module_id"],
            "version": module.get("version"),
            "lambda_index": module["lambda_index"],
            "lambda_name": module.get("lambda_name"),
        },
    }
    try:
        resp = invoke_lambda_sync(module["lambda_arn"],
                                  _with_extra(payload, event_extra),
                                  budget)
    except LambdaTimeout:
        return _sync_failed(status_context, "TIMEOUT", (
            f"Timed out: the module did not answer within {budget} s, so StrataBI stopped waiting (the module "
            "may still be running). Make the work faster, give the tile more time with exec.timeout_seconds "
            f"(a sync tile waits at most {SYNC_TIMEOUT_MAX} s), or run the tile async."))
    except Exception as e:  # noqa: BLE001 — throttle / permission / network
        return {"status": "FAILED", "message": f"Module Lambda call failed: {e}"}

    body = resp.get("payload") or {}
    if resp.get("function_error"):
        msg = body.get("errorMessage") or body.get("message") or resp["function_error"]
        if "task timed out" in str(msg).lower():
            # The function's own Lambda timeout ended it before it could answer.
            return _sync_failed(status_context, "TIMEOUT", (
                f"Timed out: the function reached its own Lambda timeout before it answered ({msg}). The module "
                f"should stop before deadline_epoch_ms; its Lambda timeout should be longer than the tile's {budget} s."))
        return _sync_failed(status_context, "FAILED", f"Module Lambda error: {msg}")
    status = str(body.get("status") or "SUCCEEDED").upper()
    if status == "TIMEOUT":
        return _sync_failed(status_context, "TIMEOUT", _timeout_message(body.get("message"), status_context))
    if status in _FAILED:
        return _sync_failed(status_context, "FAILED", body.get("message") or "Module reported failure.")
    if status in _ACTIVE:
        return _sync_failed(status_context, "FAILED", (
            f"The module answered {status}, but a sync tile (exec.sync) does not wait for background work. "
            "Answer SUCCEEDED once the result is written, or make the tile async (remove exec.sync)."))

    if isinstance(body.get("inline_html"), str):
        # Ephemeral result (e.g. a one-time launch link): render it in this response only. It is
        # never written to S3, the status table or logs, so nothing can replay or download it.
        return body["inline_html"]

    record = _record_sync(status_context, "SUCCEEDED", body.get("message") or "Completed (sync).", answer=body)
    try:
        return load_for_block(record, tile.get("block"))
    except BigResultError as e:
        return {"status": "FAILED", "message": str(e)}


_RUN_ID = re.compile(r"^[0-9a-f]{64}$")


def tile_run(tile: dict, dashboard_key: str | None, runtime_session_id: str | None, run_id) -> dict | None:
    """The status row of one named run of a tile, or None; never starts anything. What an html_app's
    StrataApp.watch / download follow (core/html_app.py). The run id comes from the browser, so it is
    only the sort key under the partition the server derives itself (deployment + dashboard + runtime
    session + tile), as in _polled_run."""
    if not isinstance(tile, dict) or not tile.get("id"):
        return None
    key = _runtime_tile_key(dashboard_key=dashboard_key or "default", runtime_session_id=runtime_session_id,
                            tile_id=tile["id"])
    return _polled_run(key, run_id)


def _polled_run(runtime_tile_key: str, run_id: str | None) -> dict | None:
    """The status row of one named run of a tile, or None if there is no such run.

    The id comes back from the browser, so it is only ever used as the sort key next to the
    partition key the server derives itself (deployment + dashboard + runtime session + tile):
    it can name a run of this tile or nothing. A run whose worker died is reported as timed out,
    like any other."""
    if not (isinstance(run_id, str) and _RUN_ID.match(run_id)):
        return None
    status = _get_tile_status(runtime_tile_key, run_id)
    if not status:
        return None
    return _resolve_existing(status, None)[0]


def _handle_status_result(status: dict, block: dict | None = None):
    """block: the tile's block; a finished dataframe result loads only the columns it reads."""
    current_status = str(status.get("status", "RUNNING")).upper()

    if current_status in ("QUEUED", "PENDING", "RUNNING", "REQUESTED", "PROCESSING"):
        return {"status": "RUNNING", "run_id": status.get("run_id")}

    if current_status == "SUCCEEDED":
        try:
            return load_for_block(status, block)
        except BigResultError as e:   # its own message: "Too large to load: ...", "Result not finished: ..."
            return {"status": "FAILED", "message": str(e)}
        except Exception as e:
            return {
                "status": "FAILED",
                "message": f"Failed to load result artifact: {e}",
            }

    if current_status == "TIMEOUT":
        return {
            "status": "FAILED",
            "message": _timeout_message(status.get("message"), status),
            "traceback": status.get("traceback", ""),
        }

    if current_status in ("FAILED", "CANCELLED"):
        return {
            "status": "FAILED",
            "message": status.get(
                "message",
                f"Tile execution ended with status {current_status}.",
            ),
            "traceback": status.get("traceback", ""),
        }

    return {
        "status": "FAILED",
        "message": f"Unknown tile execution status: {current_status}",
    }

def _block_type(tile: dict) -> str:
    return str(tile.get("block", {}).get("type", "unknown"))


def _result_defaults_for_tile(tile: dict) -> dict:
    block_type = _block_type(tile)

    defaults = BLOCK_RESULT_DEFAULTS.get(
        block_type,
        {
            "result_kind": "artifact",
            "result_format": "json",
            "result_name": "result.json",
        },
    )

    # A raw_html tile that shows an external block (config.extension) hands the block DATA to
    # draw: its result is rows, like a table's — not an HTML artifact.
    if block_type == "raw_html" and isinstance(
            ((tile.get("block") or {}).get("config") or {}).get("extension"), dict):
        defaults = BLOCK_RESULT_DEFAULTS["table"]
    # A markdown tile with a template (schema 1.12.0) is a KPI / status line filled from rows.
    if block_type == "markdown" and ((tile.get("block") or {}).get("config") or {}).get("template"):
        defaults = BLOCK_RESULT_DEFAULTS["table"]

    # Later escape hatch:
    # tile["exec"]["result_format"] or tile["exec"]["result_name"]
    exec_cfg = tile.get("exec", {}) or {}

    return {
        "block_type": block_type,
        "result_kind": exec_cfg.get("result_kind", defaults["result_kind"]),
        "result_format": exec_cfg.get("result_format", defaults["result_format"]),
        "result_name": exec_cfg.get("result_name", defaults["result_name"]),
    }

def execute_tile(
    tile: dict,
    inputs: dict | None = None,
    dashboard_key: str | None = None,
    runtime_session_id: str | None = None,
    rerun: str | None = None,
    trigger_kind: str = "load",
    poll_run_id: str | None = None,
    event_extra: dict | None = None,
):
    """
    Execute a StrataBI tile.

    event_extra (Lambda tiles): keys added to the module's event that core does not set itself; an
    html_app operation adds `app: {op, args}` (core/html_app.py).

    poll_run_id (async tiles): report THIS run of the tile if it exists, and start nothing. For a
    load.mode "always" tile, whose every call would otherwise be a new run — so the run a previous
    call started could never be asked about. An id that is not a run of this tile (in this
    dashboard and runtime session) is ignored and the call proceeds as usual.

    rerun (async tiles): None = report the existing run; "retry_failed" = re-invoke a failed or
    dead run (fresh page load); "force" = re-invoke any finished or dead run (explicit ▷). For a sync
    Lambda tile, "force" calls the Lambda even when its last result could be reused (_sync_reuses).

    Returns:
      - pandas.DataFrame or renderable result when ready
      - {"status": "RUNNING"} when async work is still running
      - {"status": "FAILED", "message": "..."} when async work failed
    """

    dashboard_key = dashboard_key or "default"

    inputs = inputs or {}

    exec_cfg = tile.get("exec")

    if not exec_cfg:
        return None

    exec_type = exec_cfg.get("type", "athena")

    # ---------------------------------------
    # 1) CACHE ONLY / PRECOMPUTED RESULT
    # ---------------------------------------
    if exec_type == "cache":
        try:
            return load_result_from_s3(exec_cfg["cache_s3_uri"], **_load_kwargs(tile.get("block")))
        except BigResultError as e:
            return {"status": "FAILED", "message": str(e)}

    # ---------------------------------------
    # 2) ATHENA
    # ---------------------------------------
    if exec_type == "athena":
        query_cfg = tile["query"]

        if isinstance(query_cfg["sql"], dict):
            raise ValueError("query.sql source values must be resolved before execute_tile.")
        sql = _prepare_sql(
            sql=coerce_lines(query_cfg["sql"]),
            params=query_cfg.get("params"),
            inputs=inputs,
        )

        # Sync Athena path
        if not exec_cfg.get("async", False):
            runner = AthenaRunner()
            return runner.run_query(
                query=sql,
                database=exec_cfg.get("database"),
            )

        # Async Athena path
        run_id = _make_run_id(
            tile=tile,
            inputs=inputs,
            dashboard_key=dashboard_key,
            runtime_session_id=runtime_session_id,
        )

        status_context = _status_context(
            dashboard_key=dashboard_key,
            tile=tile,
            runtime_session_id=runtime_session_id,
            inputs=inputs,
            run_id=run_id,
            exec_type="athena",
        )

        runtime_tile_key = _runtime_tile_key(
            dashboard_key=dashboard_key,
            runtime_session_id=runtime_session_id,
            tile_id=tile["id"],
        )

        polled = _polled_run(runtime_tile_key, poll_run_id)
        if polled is not None:
            return _handle_status_result(polled, tile.get("block"))

        status, replace = _resolve_existing(_get_tile_status(runtime_tile_key, run_id), rerun)

        if not status:
            # Temporary: async Athena still uses an explicit Lambda ARN.
            # Later, move this to an env var or internal module registry entry.
            lambda_arn = os.getenv("STRATABI_ATHENA_ASYNC_LAMBDA_ARN")
            
            if not lambda_arn:
                return {
                    "status": "FAILED",
                    "message": "STRATABI_ATHENA_ASYNC_LAMBDA_ARN is not configured.",
                }

            status_context, acquired_lock = _put_running_status(
                status_context,
                message="Async Athena Lambda invoked.",
                replace=replace,
            )
            if not acquired_lock:
                return {"status": "RUNNING", "run_id": run_id}

            try:
                invoke_lambda_async(
                    lambda_arn,
                    payload={
                        "deployment_id": DEPLOYMENT_ID,
                        "dashboard_key": dashboard_key,
                        "runtime_session_id": _normalize_runtime_session_id(runtime_session_id),
                        "runtime_tile_key": status_context["runtime_tile_key"],
                        "dashboard_tile_key": status_context["dashboard_tile_key"],
                        "tile_id": tile["id"],
                        "run_id": run_id,
                        "resolved_sql": sql,
                        "status_writer_lambda_arn": os.getenv("STRATABI_STATUS_WRITER_LAMBDA_ARN"),
                        "database": exec_cfg.get("database"),
                        "workgroup": exec_cfg.get("workgroup"),
                        "inputs": inputs,
                        "status_context": status_context,
                    }
                )
            except Exception as e:
                failed = dict(status_context)
                failed["status"] = "FAILED"
                failed["updated_at"] = _now_iso()
                failed["message"] = f"Failed to invoke async {exec_type}: {e}"
                failed["traceback"] = ""
                _get_status_table().put_item(Item=failed)
                return {
                    "status": "FAILED",
                    "message": failed["message"],
                }
            return {"status": "RUNNING", "run_id": run_id}

        return _handle_status_result(status, tile.get("block"))

    # ---------------------------------------
    # 3) CUSTOM REGISTERED MODULE LAMBDA
    # ---------------------------------------
    if exec_type == "lambda":

        if exec_cfg.get("sync"):
            return _run_lambda_sync(tile, exec_cfg, inputs, dashboard_key, runtime_session_id, trigger_kind,
                                    event_extra, rerun=rerun)

        run_id = _make_run_id(
            tile=tile,
            inputs=inputs,
            dashboard_key=dashboard_key,
            runtime_session_id=runtime_session_id,
        )

        runtime_tile_key = _runtime_tile_key(
            dashboard_key=dashboard_key,
            runtime_session_id=runtime_session_id,
            tile_id=tile["id"],
        )

        polled = _polled_run(runtime_tile_key, poll_run_id)
        if polled is not None:
            return _handle_status_result(polled, tile.get("block"))

        status, replace = _resolve_existing(_get_tile_status(runtime_tile_key, run_id), rerun)

        if not status:
            try:
                module = resolve_module_for_execution(
                    exec_cfg["module_id"],
                    exec_cfg["lambda_index"],
                )
            except Exception as e:
                return {
                    "status": "FAILED",
                    "message": f"Failed to resolve module {exec_cfg.get('module_id')}: {e}",
                }

            # A deadline only when the tile declares exec.timeout_seconds (no maximum): then polling fails the
            # run once the deadline plus ASYNC_GRACE_SECONDS has passed (_is_stale). Without one the event has
            # no deadline and nothing is failed for time: async work may run for hours.
            budget = tile_budget_seconds(exec_cfg, sync=False)
            deadline = deadline_fields(budget) if budget else None
            status_context = _status_context(
                dashboard_key=dashboard_key,
                tile=tile,
                runtime_session_id=runtime_session_id,
                inputs=inputs,
                run_id=run_id,
                exec_type="lambda",
                module_id=module["module_id"],
                deadline=deadline,
            )

            status_context, acquired_lock = _put_running_status(
                status_context,
                message=f"Module Lambda invoked: {module['module_id']}",
                replace=replace,
            )

            if not acquired_lock:
                return {"status": "RUNNING", "run_id": run_id}
            
            try:
                invoke_lambda_async(
                    module["lambda_arn"],
                    payload=_with_extra({
                        "deployment_id": DEPLOYMENT_ID,
                        "dashboard_key": dashboard_key,
                        "runtime_session_id": _normalize_runtime_session_id(runtime_session_id),
                        "runtime_tile_key": status_context["runtime_tile_key"],
                        "dashboard_tile_key": status_context["dashboard_tile_key"],
                        "tile": tile,
                        "tile_id": tile["id"],
                        "inputs": inputs,
                        "run_id": run_id,
                        # why this run happened: load | input | run | refresh | interval —
                        # lets a module act only on an explicit ▷ (e.g. send a chat message).
                        "trigger": trigger_kind,
                        # Only with a declared exec.timeout_seconds: report before deadline_epoch_ms.
                        **(deadline or {}),
                        "status_writer_lambda_arn": os.getenv("STRATABI_STATUS_WRITER_LAMBDA_ARN"),
                        "status_context": status_context,
                        "module": {
                            "module_id": module["module_id"],
                            "version": module.get("version"),
                            "lambda_index": module["lambda_index"],
                            "lambda_name": module.get("lambda_name"),
                        },
                    }, event_extra),
                )
            except Exception as e:
                failed = dict(status_context)
                failed["status"] = "FAILED"
                failed["updated_at"] = _now_iso()
                failed["message"] = f"Failed to invoke async {exec_type}: {e}"
                failed["traceback"] = ""
                _get_status_table().put_item(Item=failed)
                return {
                    "status": "FAILED",
                    "message": failed["message"],
                }

            return {"status": "RUNNING", "run_id": run_id}

        return _handle_status_result(status, tile.get("block"))

    raise ValueError(f"Unsupported exec type: {exec_type}")