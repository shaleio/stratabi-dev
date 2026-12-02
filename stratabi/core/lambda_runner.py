# stratabi/core/lambda_runner.py

import json
import os
import time
from typing import Any

import boto3


MODULE_REGISTRY_TABLE_NAME = os.getenv(
    "STRATABI_MODULE_REGISTRY_TABLE",
    "stratabi_module_registry",
)

# AWS clients are created lazily, not at import time: a module-level
# boto3.client("lambda") raises NoRegionError when imported without a region
# configured, which breaks `import stratabi.core.runner` for tests and tooling.
_lambda_client = None
_module_registry_table = None


def _get_lambda_client():
    global _lambda_client
    if _lambda_client is None:
        from stratabi.core.config import aws_region
        _lambda_client = boto3.client("lambda", region_name=aws_region())
    return _lambda_client


def _get_module_registry_table():
    global _module_registry_table
    if _module_registry_table is None:
        from stratabi.core.config import aws_region
        _module_registry_table = boto3.resource(
            "dynamodb", region_name=aws_region()
        ).Table(MODULE_REGISTRY_TABLE_NAME)
    return _module_registry_table


def invoke_lambda_async(lambda_arn: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not lambda_arn:
        raise ValueError("lambda_arn is required")

    response = _get_lambda_client().invoke(
        FunctionName=lambda_arn,
        InvocationType="Event",
        Payload=json.dumps(payload, default=str).encode("utf-8"),
    )

    return {
        "status_code": response.get("StatusCode"),
        "request_id": response.get("ResponseMetadata", {}).get("RequestId"),
    }


# -------------------------------------------------------
# How long a tile's Lambda call may take
# -------------------------------------------------------
# A Lambda tile event with a deadline carries budget_ms (what the call may take) and deadline_epoch_ms
# (when it must have answered); a module stops before the deadline and returns {"status": "TIMEOUT", ...}.
#   sync:  always. STRATABI_SYNC_LAMBDA_TIMEOUT (default 25 s), which a tile's exec.timeout_seconds may
#          lower or raise up to SYNC_TIMEOUT_MAX. Core waits the budget plus SYNC_MARGIN_SECONDS, then fails
#          the tile itself.
#   async: only when the tile declares exec.timeout_seconds, with no maximum: core sets no time limit on
#          async work (a module may run a job for hours). With a declared deadline, polling fails a run not
#          finished by the deadline plus a grace period (runner.py); without one, nothing is failed for time.
# SYNC_TIMEOUT_MAX: a sync call holds the page's request for as long as it waits. 120 s + the margin is the
# longest sync call a module should make; longer work is async.
SYNC_TIMEOUT_DEFAULT = 25
SYNC_TIMEOUT_MAX = 120
SYNC_MARGIN_SECONDS = 5


class LambdaTimeout(TimeoutError):
    """A RequestResponse call that was not answered within its budget plus the margin. The function
    may still be running: core stopped waiting, nothing stopped the function."""

    def __init__(self, function: str, budget_seconds: int):
        self.function = function
        self.budget_seconds = budget_seconds
        super().__init__(f"{function} did not answer within {budget_seconds} s")


def _seconds(value, default: int, ceiling: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        number = default
    if number <= 0:
        number = default
    return max(1, min(number, ceiling))


def sync_timeout_default() -> int:
    """The timeout for a sync call, in seconds: STRATABI_SYNC_LAMBDA_TIMEOUT (default 25),
    at most SYNC_TIMEOUT_MAX."""
    return _seconds(os.getenv("STRATABI_SYNC_LAMBDA_TIMEOUT"), SYNC_TIMEOUT_DEFAULT, SYNC_TIMEOUT_MAX)


def tile_budget_seconds(exec_cfg: dict | None, sync: bool) -> int | None:
    """What a Lambda tile's call may take, in seconds. Sync: exec.timeout_seconds when set (it may lower or
    raise the default), within 1..SYNC_TIMEOUT_MAX; else the default. Async: the tile's declared
    exec.timeout_seconds (any whole number of seconds from 1, no maximum), or None: no deadline."""
    requested = (exec_cfg or {}).get("timeout_seconds")
    if sync:
        return _seconds(requested, sync_timeout_default(), SYNC_TIMEOUT_MAX)
    try:
        declared = int(float(requested))
    except (TypeError, ValueError):
        return None
    return declared if declared >= 1 else None


def deadline_fields(budget_seconds: int, now_ms: int | None = None) -> dict[str, int]:
    """The event fields that tell a module how long it has: budget_ms and deadline_epoch_ms (wall clock,
    milliseconds since the epoch, UTC)."""
    budget_ms = int(budget_seconds) * 1000
    start = int(time.time() * 1000) if now_ms is None else int(now_ms)
    return {"budget_ms": budget_ms, "deadline_epoch_ms": start + budget_ms}


def _is_read_timeout(exc: BaseException) -> bool:
    """botocore's ReadTimeoutError (by name: tests stub botocore), or any TimeoutError."""
    if isinstance(exc, TimeoutError):
        return True
    return any(cls.__name__ in ("ReadTimeoutError", "ReadTimeout") for cls in type(exc).__mro__)


_sync_clients: dict[int, Any] = {}


def invoke_lambda_sync(lambda_arn: str, payload: dict[str, Any], timeout_seconds: int | None = None) -> dict[str, Any]:
    """RequestResponse invoke (`exec.sync` tiles, and core's own short calls). No retries (a retried
    action tile could act twice). Waits `timeout_seconds` (default: STRATABI_SYNC_LAMBDA_TIMEOUT; at most
    SYNC_TIMEOUT_MAX) plus SYNC_MARGIN_SECONDS for the answer, then raises LambdaTimeout."""
    if not lambda_arn:
        raise ValueError("lambda_arn is required")
    timeout = _seconds(timeout_seconds, sync_timeout_default(), SYNC_TIMEOUT_MAX)
    client = _sync_clients.get(timeout)
    if client is None:
        from botocore.config import Config
        from stratabi.core.config import aws_region
        client = boto3.client(
            "lambda",
            region_name=aws_region(),
            config=Config(read_timeout=timeout + SYNC_MARGIN_SECONDS, connect_timeout=5,
                          retries={"max_attempts": 0}),
        )
        _sync_clients[timeout] = client

    try:
        response = client.invoke(
            FunctionName=lambda_arn,
            InvocationType="RequestResponse",
            Payload=json.dumps(payload, default=str).encode("utf-8"),
        )
    except Exception as exc:  # noqa: BLE001 - only a read timeout is translated; the rest propagate
        if _is_read_timeout(exc):
            raise LambdaTimeout(str(lambda_arn).rsplit(":function:", 1)[-1], timeout) from exc
        raise
    raw = response["Payload"].read() if response.get("Payload") is not None else b""
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        body = {"raw": raw.decode("utf-8", errors="replace")}
    return {
        "status_code": response.get("StatusCode"),
        "function_error": response.get("FunctionError"),
        "payload": body if isinstance(body, dict) else {"result": body},
    }


def resolve_module_for_execution(module_id: str, lambda_index: int) -> dict[str, Any]:
    """
    Resolve a module_id + lambda_index into a concrete Lambda config.

    list shape:
    {
      "module_id": "sales_demo",
      "status": "active",
      "version": "0.1.0",
      "lambda_arns": [
        "arn:aws:lambda:..."
      ],
      "lambda_function_names": [
        "stratabi-sales_demo-sales_summary"
      ]
    }
    """

    if not module_id:
        raise ValueError("module_id is required")

    if lambda_index is None:
        raise ValueError("lambda_index is required")

    try:
        lambda_index = int(lambda_index)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"lambda_index must be an integer: {lambda_index}") from exc

    if lambda_index < 0:
        raise ValueError(f"lambda_index must be >= 0: {lambda_index}")

    response = _get_module_registry_table().get_item(
        Key={"module_id": module_id}
    )

    module = response.get("Item")

    if not module:
        raise ValueError(f"Module not found in registry: {module_id}")

    if module.get("status", "active") != "active":
        raise ValueError(f"Module is not active: {module_id}")

    if module.get("module_type") in ("standalone_service", "service", "background_service"):
        raise ValueError(f"Module {module_id} is a {module.get('module_type')}: dashboard tiles cannot call it "
                         "(module schema 1.5.0 - only app, multi_page_app, single_lambda and microservices modules serve tiles).")

    version = module.get("version")

    # -------------------------------------------------------
    # Registry top-level lambda_arns list format
    # -------------------------------------------------------
    lambda_arns = module.get("lambda_arns")

    if lambda_arns is not None:
        if not isinstance(lambda_arns, list):
            raise ValueError(f"Module lambda_arns must be a list: {module_id}")

        if lambda_index >= len(lambda_arns):
            raise ValueError(
                f"lambda_index {lambda_index} out of range for module {module_id}; "
                f"module defines {len(lambda_arns)} lambda ARN(s)"
            )

        lambda_arn = lambda_arns[lambda_index]

        if not lambda_arn:
            raise ValueError(
                f"Module {module_id} lambda_index {lambda_index} missing lambda ARN"
            )

        lambda_function_names = module.get("lambda_function_names") or []

        lambda_name = None
        if (
            isinstance(lambda_function_names, list)
            and lambda_index < len(lambda_function_names)
        ):
            lambda_name = lambda_function_names[lambda_index]

        return {
            "module_id": module_id,
            "version": version,
            "lambda_index": lambda_index,
            "lambda_name": lambda_name,
            "lambda_arn": lambda_arn,
            "module": module,
            "lambda": {
                "name": lambda_name,
                "lambda_arn": lambda_arn,
            },
        }