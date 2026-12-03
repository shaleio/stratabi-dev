# lambda/status_writer/status_writer.py

import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import boto3


dynamodb = boto3.resource("dynamodb")

TABLE_NAME = os.getenv("STRATABI_TILE_STATUS_TABLE", "stratabi_tile_status")
TABLE = dynamodb.Table(TABLE_NAME)

DEFAULT_TTL_SECONDS = int(os.getenv("STRATABI_STATUS_TTL_SECONDS", "86400"))

log = logging.getLogger("stratabi.status_writer")
log.setLevel(logging.INFO)

VALID_STATUSES = {
    "REQUESTED",
    "QUEUED",
    "PENDING",
    "RUNNING",
    "SUCCEEDED",
    "FAILED",
    "CANCELLED",
    # The module stopped at the event's deadline_epoch_ms without a result (module Lambda contract).
    "TIMEOUT",
}

VALID_ACTIONS = {
    "requested": "REQUESTED",
    "queued": "QUEUED",
    "pending": "PENDING",
    "running": "RUNNING",
    "succeeded": "SUCCEEDED",
    "failed": "FAILED",
    "cancelled": "CANCELLED",
    "timeout": "TIMEOUT",
}

# A run's last word. A report never replaces one of these for the same execution, except a failure core
# itself wrote as a backstop (closed_by "core"): the execution's own late report may still replace that.
FINAL_STATUSES = ("SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT")

_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def ttl_epoch() -> int:
    return int(time.time()) + DEFAULT_TTL_SECONDS


def response(status_code: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "body": json.dumps(body, default=str),
    }


def _clean_dynamodb_value(value: Any) -> Any:
    """
    DynamoDB does not accept Python floats.
    Recursively convert floats to Decimal.
    """

    if isinstance(value, float):
        return Decimal(str(value))

    if isinstance(value, dict):
        return {
            key: _clean_dynamodb_value(inner)
            for key, inner in value.items()
            if inner is not None
        }

    if isinstance(value, list):
        return [_clean_dynamodb_value(inner) for inner in value]

    return value


def _parse_body(event: dict[str, Any]) -> dict[str, Any]:
    """
    Support direct Lambda invokes and API Gateway-style invokes.
    """

    body = event.get("body")

    if body is None:
        return event

    if isinstance(body, dict):
        return body

    if isinstance(body, str):
        return json.loads(body)

    raise ValueError("Unsupported event body type.")


# ---------------------------------------------------------------------------
# Lambda failure destination records
# ---------------------------------------------------------------------------
# A module function's async invoke config may name this function as its on_failure destination. When an
# invocation ends in an error or a Lambda timeout, Lambda sends a record:
#   {"version", "timestamp", "requestContext": {"functionArn", "condition", "approximateInvokeCount"},
#    "requestPayload": <the original event>, "responseContext": {"statusCode", "functionError"},
#    "responsePayload": {"errorType", "errorMessage"}}
# The run's status_context comes from the original event. The row becomes TIMEOUT for a Lambda timeout and
# FAILED otherwise, with a message StrataBI writes itself: the event, the error text and the stack trace
# are never copied into the row (they may hold query text, values or provider detail).


def is_destination_record(raw: Any) -> bool:
    return isinstance(raw, dict) and isinstance(raw.get("requestContext"), dict) and "requestPayload" in raw


def _who(request: dict[str, Any], status_context: dict[str, Any]) -> str:
    module = request.get("module") if isinstance(request.get("module"), dict) else {}
    module_id = str(module.get("module_id") or status_context.get("module_id") or "")
    if _SAFE_NAME.match(module_id):
        return f"The {module_id} module"
    if str(status_context.get("exec_type") or "") == "athena":
        return "The Athena query"
    return "The module"


def from_destination_record(record: dict[str, Any]) -> dict[str, Any]:
    """A failure destination record -> the status update for the failed run (status_context, status,
    message). Raises ValueError when the record does not carry a StrataBI run."""
    request = record.get("requestPayload")
    if isinstance(request, str):
        try:
            request = json.loads(request)
        except ValueError:
            request = None
    if not isinstance(request, dict) or not isinstance(request.get("status_context"), dict):
        raise ValueError("The destination record does not carry a StrataBI run (no status_context).")
    status_context = request["status_context"]
    response = record.get("responsePayload") if isinstance(record.get("responsePayload"), dict) else {}
    condition = str(record["requestContext"].get("condition") or "")
    error_type = str(response.get("errorType") or "")
    error_message = str(response.get("errorMessage") or "")
    who = _who(request, status_context)

    if error_type == "Sandbox.Timedout" or "task timed out after" in error_message.lower():
        status, code = "TIMEOUT", "LAMBDA_TIMEOUT"
        message = (f"{who} timed out: its function reached its Lambda time limit before it reported a result. "
                   "Use ▷ to run it again; if it keeps timing out, narrow the request.")
    elif condition == "EventAgeExceeded":
        status, code = "FAILED", "LAMBDA_EVENT_EXPIRED"
        message = f"{who} did not start: the request waited too long to run. Use ▷ to run it again."
    else:
        status, code = "FAILED", "LAMBDA_ERROR"
        message = (f"{who} stopped with an error before it reported a result. Use ▷ to run it again; "
                   "the function's logs have the details.")
    return {"status_context": status_context, "status": status, "message": message, "traceback": "",
            "error_code": code, "reported_by": "lambda_failure_destination"}


def _normalize_status(raw: dict[str, Any]) -> str:
    """
    Accept either:
      - status: SUCCEEDED
      - status: succeeded
      - action: succeeded
    """

    status = raw.get("status")

    if isinstance(status, str):
        upper_status = status.upper()
        if upper_status in VALID_STATUSES:
            return upper_status

        lower_status = status.lower()
        if lower_status in VALID_ACTIONS:
            return VALID_ACTIONS[lower_status]

    action = raw.get("action")

    if isinstance(action, str) and action.lower() in VALID_ACTIONS:
        return VALID_ACTIONS[action.lower()]

    raise ValueError(
        "Missing or unsupported status/action. "
        f"Valid statuses: {sorted(VALID_STATUSES)}. "
        f"Valid actions: {sorted(VALID_ACTIONS)}."
    )


def _normalize_result_layout(item: dict[str, Any]) -> None:
    """result_layout / result_manifest_key, as a module reports them (module Lambda contract): where its
    dataframe result is. "single" (one object at result_s3_key, also when absent) or "prefix" (Parquet parts
    under result_s3_key without its extension, and the manifest STEM/_manifest.json). Stored as given, the
    layout lower-cased; anything that is not a short string is dropped. Core checks both when it loads the
    result (a manifest key or part outside the run's own result folder is refused there), so a bad value
    fails the tile with a message rather than the report."""
    layout = item.get("result_layout")
    if isinstance(layout, str) and layout.strip() and len(layout) <= 32:
        item["result_layout"] = layout.strip().lower()
    else:
        item.pop("result_layout", None)
    manifest = item.get("result_manifest_key")
    if isinstance(manifest, str) and manifest.strip() and len(manifest) <= 1024:
        item["result_manifest_key"] = manifest.strip()
    else:
        item.pop("result_manifest_key", None)


def _build_item(raw: dict[str, Any]) -> dict[str, Any]:
    """
    New preferred payload:

    {
      "runtime_tile_key": "...",
      "run_id": "...",
      "status": "SUCCEEDED",
      "system_bucket": "...",
      "result_s3_key": "...",
      "result_kind": "dataframe",
      "result_format": "json",
      ...
    }

    Also supports:

    {
      "status_context": {...},
      "status": "SUCCEEDED",
      "message": "..."
    }
    """

    status_context = raw.get("status_context") or {}

    if not isinstance(status_context, dict):
        raise ValueError("status_context must be an object when provided.")

    merged = {
        **status_context,
        **{
            key: value
            for key, value in raw.items()
            if key != "status_context"
        },
    }

    status = _normalize_status(merged)

    runtime_tile_key = merged.get("runtime_tile_key")
    run_id = merged.get("run_id")

    missing = [
        name
        for name, value in {
            "runtime_tile_key": runtime_tile_key,
            "run_id": run_id,
        }.items()
        if not value
    ]

    if missing:
        raise ValueError(f"Missing required fields: {', '.join(missing)}")

    item = dict(merged)
    item["runtime_tile_key"] = runtime_tile_key
    item["run_id"] = run_id
    item["status"] = status
    item["updated_at"] = now_iso()
    item["ttl"] = int(item.get("ttl") or ttl_epoch())

    # Keep created_at if supplied by status_context.
    item.setdefault("created_at", item["updated_at"])

    # Keep empty traceback valid but default it.
    item.setdefault("traceback", "")

    _normalize_result_layout(item)

    # Optional convenience: construct full result URI for humans/debugging.
    system_bucket = item.get("system_bucket")
    result_s3_key = item.get("result_s3_key")

    if system_bucket and result_s3_key and "result_s3_uri" not in item:
        item["result_s3_uri"] = f"s3://{system_bucket}/{result_s3_key}"

    return _clean_dynamodb_value(item)


def write_item(table, item: dict[str, Any], *, destination: bool = False) -> bool:
    """Put a status item, guarded by its execution. Returns False when the write was not applied.

    - An active status (RUNNING, REQUESTED...) never replaces a final one, with or without an execution_id.
      Modules report RUNNING and then their final status as two Event invokes, which Lambda does not
      order (a throttled one is retried for hours), so a RUNNING that reaches a final row is always late.
      A new execution is unaffected: core writes its own RUNNING row directly, which resets the row.
    - With an execution_id (core stamps one on every Lambda invocation, in status_context): applied only
      if the row does not exist yet, or belongs to the same execution and has no final status. A final
      status may replace a failure core wrote as a backstop (closed_by core); an active one may not. A
      late report from an older execution, or anything after this execution's own final status, is dropped.
    - Without one (modules and cores from before execution ids): a final status is a plain put, as always
      (not protected), except that a failure destination record never replaces a final status."""
    execution_id = item.get("execution_id")
    active = str(item.get("status") or "").upper() not in FINAL_STATUSES
    names = {"#st": "status"}
    finals = {f":f{i}": status for i, status in enumerate(FINAL_STATUSES)}
    values: dict[str, Any] = dict(finals)
    not_final = f"NOT (#st IN ({', '.join(finals)}))"
    if not active:
        values[":core"] = "core"
        not_final = f"({not_final} OR closed_by = :core)"
    if execution_id:
        values[":e"] = execution_id
        condition = f"attribute_not_exists(run_id) OR (execution_id = :e AND {not_final})"
    elif destination or active:
        condition = f"attribute_not_exists(run_id) OR {not_final}"
    else:
        table.put_item(Item=item)
        return True
    try:
        table.put_item(Item=item, ConditionExpression=condition, ExpressionAttributeNames=names,
                       ExpressionAttributeValues=values)
        return True
    except Exception as exc:  # noqa: BLE001 - botocore's ClientError; only a failed condition is expected
        code = ((getattr(exc, "response", None) or {}).get("Error") or {}).get("Code")
        if code != "ConditionalCheckFailedException":
            raise
    module_id = str(item.get("module_id") or "")
    log.info("status_writer superseded module=%s run=%s status=%s: the row belongs to a newer execution "
             "or already has its final status; not written",
             module_id if _SAFE_NAME.match(module_id) else "-", str(item.get("run_id") or "")[:16],
             item.get("status"))
    return False


def lambda_handler(event, context):
    """
    StrataBI status writer.

    Preferred usage:
      Module Lambda receives event["status_context"], writes artifact, then invokes
      this writer with a full status item or status_context + status.

    Also: a Lambda failure destination record (a module function's on_failure destination), written as
    TIMEOUT or FAILED for that run's execution.

    Required final DynamoDB key fields:
      runtime_tile_key
      run_id
    """

    try:
        raw = _parse_body(event)
        destination = is_destination_record(raw)
        item = _build_item(from_destination_record(raw) if destination else raw)

        applied = write_item(TABLE, item, destination=destination)

        return response(
            200,
            {
                "ok": True,
                "applied": applied,
                **({} if applied else {"reason": "superseded"}),
                "runtime_tile_key": item["runtime_tile_key"],
                "run_id": item["run_id"],
                "status": item["status"],
            },
        )

    except Exception as e:
        return response(
            400,
            {
                "ok": False,
                "error": str(e),
            },
        )
