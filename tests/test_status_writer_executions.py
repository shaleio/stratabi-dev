"""The status writer and core's async Athena Lambda under the execution lock.

- A Lambda failure destination record (a module function's on_failure destination) becomes TIMEOUT for a
  Lambda timeout and FAILED for anything else, with a message StrataBI writes: no event, error or provider
  text reaches the row.
- A report is applied only to the row of its own execution (core's execution_id) and never over that
  execution's final status, except a failure core wrote as a backstop. A late report from an older execution
  is dropped and logged as superseded.
- Writes without an execution_id (modules and cores from before) behave as they always did.
- Core's async Athena Lambda runs once per invocation (no retries), reports failures it cannot catch through
  the status writer, and guards its direct DynamoDB writes the same way.
No AWS. Run with pytest."""
import importlib.util
import json
import logging
import os
import re
import sys
import types

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import pytest  # noqa: E402

import stratabi.core.runner as r  # noqa: E402
from test_lambda_deadline import World, async_tile, inputs  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECRET = "hunter2-password-in-the-query"
KEY = "stratabi#abc#rs1#q"
RUN = "a" * 64


class ConditionFailed(Exception):
    def __init__(self):
        super().__init__("The conditional request failed")
        self.response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class GuardedTable:
    """The status table, evaluating the two condition shapes the writers send (asserted verbatim below)."""

    def __init__(self, rows=None):
        self.rows = {(row["runtime_tile_key"], row["run_id"]): dict(row) for row in (rows or [])}
        self.calls = []

    def put_item(self, Item, ConditionExpression=None, ExpressionAttributeNames=None, ExpressionAttributeValues=None):
        self.calls.append({"condition": ConditionExpression, "names": ExpressionAttributeNames,
                           "values": ExpressionAttributeValues})
        key = (Item["runtime_tile_key"], Item["run_id"])
        row = self.rows.get(key)
        if ConditionExpression and row is not None:
            values = ExpressionAttributeValues
            finals = {v for k, v in values.items() if k.startswith(":f")}
            not_final = row.get("status") not in finals or (":core" in values and row.get("closed_by") == "core")
            ok = (row.get("execution_id") == values[":e"] and not_final) if ":e" in values else not_final
            if not ok:
                raise ConditionFailed()
        self.rows[key] = dict(Item)

    def row(self, run_id=RUN, key=KEY):
        return self.rows[(key, run_id)]


def _load(name, relpath, fakes):
    saved = {k: sys.modules.get(k) for k in fakes}
    sys.modules.update(fakes)
    try:
        spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, *relpath))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    return module


def _fake_boto3(invoked=None):
    return types.SimpleNamespace(
        resource=lambda *a, **k: types.SimpleNamespace(Table=lambda name: None),
        client=lambda *a, **k: types.SimpleNamespace(
            invoke=lambda **kw: (invoked if invoked is not None else []).append(kw)))


@pytest.fixture()
def writer():
    return _load("status_writer_exec", ("infra", "lambda", "status_writer", "status_writer.py"),
                 {"boto3": _fake_boto3()})


def context(execution_id="e1", **extra):
    return {"runtime_tile_key": KEY, "run_id": RUN, "execution_id": execution_id, "module_id": "postgres",
            "system_bucket": "b", "result_s3_key": "runtime/results/x/result.parquet", "exec_type": "lambda",
            "status": "REQUESTED", "message": "Async execution requested.", **extra}


def destination(status_context, error_type="Sandbox.Timedout",
                error_message="2026-12-02T10:00:00Z 1f2e Task timed out after 900.00 seconds",
                condition="RetriesExhausted"):
    return {
        "version": "1.0", "timestamp": "2026-12-02T10:15:00.000Z",
        "requestContext": {"requestId": "1f2e", "functionArn": "arn:aws:lambda:us-east-1:123456789012:function:"
                           "stratabi-postgres-query:$LATEST", "condition": condition, "approximateInvokeCount": 1},
        "requestPayload": {"status_context": status_context, "module": {"module_id": "postgres"},
                           "inputs": {"inputs": {"q": SECRET}}, "resolved_sql": f"SELECT '{SECRET}'"},
        "responseContext": {"statusCode": 200, "executedVersion": "$LATEST", "functionError": "Unhandled"},
        "responsePayload": {"errorType": error_type, "errorMessage": error_message,
                            "stackTrace": [f"  File handler.py, line 9, in run: {SECRET}"]},
    }


def handle(writer, table, event):
    writer.TABLE = table
    out = writer.lambda_handler(event, None)
    return out["statusCode"], json.loads(out["body"])


# --- destination records -------------------------------------------------------------------------------
def test_a_lambda_timeout_record_writes_timeout_for_that_run(writer):
    table = GuardedTable([{**context(), "status": "RUNNING"}])
    code, body = handle(writer, table, destination(context()))
    row = table.row()
    assert code == 200 and body["applied"] is True and row["status"] == "TIMEOUT"
    assert row["message"].startswith("The postgres module timed out") and row["error_code"] == "LAMBDA_TIMEOUT"
    assert row["execution_id"] == "e1" and row["traceback"] == ""


def test_a_task_timed_out_message_without_the_error_type_is_a_timeout_too(writer):
    table = GuardedTable([{**context(), "status": "RUNNING"}])
    handle(writer, table, destination(context(), error_type=""))
    assert table.row()["status"] == "TIMEOUT"


def test_a_crash_record_writes_failed(writer):
    table = GuardedTable([{**context(), "status": "RUNNING"}])
    handle(writer, table, destination(context(), error_type="KeyError", error_message=f"'{SECRET}'"))
    row = table.row()
    assert row["status"] == "FAILED" and row["error_code"] == "LAMBDA_ERROR"
    assert row["message"].startswith("The postgres module stopped with an error")


def test_an_expired_event_is_failed_as_not_started(writer):
    table = GuardedTable([{**context(), "status": "RUNNING"}])
    record = destination(context(), condition="EventAgeExceeded")
    record.pop("responsePayload")
    handle(writer, table, record)
    assert table.row()["status"] == "FAILED" and "did not start" in table.row()["message"]


@pytest.mark.parametrize("error_type,error_message", [("Sandbox.Timedout", f"Task timed out after 9 s {SECRET}"),
                                                      ("Runtime.ExitError", SECRET), ("ValueError", SECRET)])
def test_no_event_error_or_provider_text_reaches_the_row(writer, error_type, error_message):
    table = GuardedTable([{**context(), "status": "RUNNING"}])
    _, body = handle(writer, table, destination(context(), error_type, error_message))
    stored = json.dumps(table.row(), default=str)
    assert SECRET not in stored and SECRET not in json.dumps(body)
    for leaked in ("requestPayload", "responsePayload", "resolved_sql", "stackTrace", "errorMessage",
                   "Runtime.ExitError", "ValueError", "1f2e"):
        assert leaked not in stored


def test_an_unsafe_module_id_is_not_echoed(writer):
    table = GuardedTable([{**context(module_id="x' OR 1=1 --"), "status": "RUNNING"}])
    record = destination(context(module_id="x' OR 1=1 --"))
    record["requestPayload"]["module"] = {"module_id": "<script>"}
    handle(writer, table, record)
    assert table.row()["message"].startswith("The module timed out")


def test_a_record_without_a_run_is_refused(writer):
    record = destination(context())
    record["requestPayload"] = {"something": "else"}
    code, body = handle(writer, GuardedTable(), record)
    assert code == 400 and body["ok"] is False and SECRET not in json.dumps(body)


# --- final statuses stay final -------------------------------------------------------------------------
@pytest.mark.parametrize("final", ["SUCCEEDED", "TIMEOUT", "FAILED", "CANCELLED"])
def test_a_failure_record_never_replaces_a_final_status(writer, final, caplog):
    table = GuardedTable([{**context(), "status": final, "message": "the module's own word"}])
    with caplog.at_level(logging.INFO, logger="stratabi.status_writer"):
        code, body = handle(writer, table, destination(context(), error_type="KeyError"))
    assert code == 200 and body["applied"] is False and body["reason"] == "superseded"
    assert table.row()["status"] == final and table.row()["message"] == "the module's own word"
    lines = [rec.getMessage() for rec in caplog.records if rec.name == "stratabi.status_writer"]
    assert len(lines) == 1 and "superseded" in lines[0] and "module=postgres" in lines[0]
    assert SECRET not in lines[0]


def test_a_late_running_report_never_replaces_a_final_status(writer):
    table = GuardedTable([{**context(), "status": "SUCCEEDED"}])
    _, body = handle(writer, table, {"status_context": context(), "status": "RUNNING", "message": "still going"})
    assert body["applied"] is False and table.row()["status"] == "SUCCEEDED"


def test_the_executions_own_report_may_replace_a_failure_core_wrote_as_a_backstop(writer):
    table = GuardedTable([{**context(), "status": "FAILED", "closed_by": "core", "message": "Timed out: ..."}])
    _, body = handle(writer, table, {"status_context": context(), "status": "SUCCEEDED", "message": "done"})
    assert body["applied"] is True and table.row()["status"] == "SUCCEEDED" and "closed_by" not in table.row()


def test_a_late_running_report_does_not_reopen_a_failure_core_wrote_as_a_backstop(writer):
    table = GuardedTable([{**context(), "status": "FAILED", "closed_by": "core", "message": "Timed out: ..."}])
    _, body = handle(writer, table, {"status_context": context(), "status": "RUNNING", "message": "started"})
    assert body["applied"] is False and table.row()["status"] == "FAILED"


# --- RUNNING never replaces a final status (Event invokes arrive in any order) ---------------------------
@pytest.mark.parametrize("execution_id", ["e1", None])
@pytest.mark.parametrize("final", ["SUCCEEDED", "FAILED", "TIMEOUT", "CANCELLED"])
def test_a_late_running_never_replaces_a_final_status(writer, final, execution_id, caplog):
    """The tilekit pattern: RUNNING when work starts, the final status at the end, two Event invokes Lambda
    does not order. The final one lands first; the late RUNNING must not leave the tile showing RUNNING."""
    ctx = context(execution_id) if execution_id else {k: v for k, v in context().items() if k != "execution_id"}
    table = GuardedTable()
    handle(writer, table, {"status_context": ctx, "status": final, "message": "the final word"})
    with caplog.at_level(logging.INFO, logger="stratabi.status_writer"):
        code, body = handle(writer, table, {"status_context": ctx, "status": "RUNNING", "message": "started"})
    assert code == 200 and body["applied"] is False and body["reason"] == "superseded"
    assert table.row()["status"] == final and table.row()["message"] == "the final word"
    assert any("superseded" in rec.getMessage() for rec in caplog.records)


def test_the_athena_sandbox_case_succeeded_then_the_late_query_started(writer):
    """Sandbox, 2026-12-01: four Athena tiles on one page were left RUNNING with their result in S3. The
    async Athena Lambda's "query started" RUNNING reached the status writer after its SUCCEEDED. Those rows
    came from a core without execution ids."""
    legacy = {k: v for k, v in context(exec_type="athena", module_id=None).items()
              if k not in ("execution_id", "module_id")}
    table = GuardedTable([{**legacy, "status": "REQUESTED"}])
    succeeded = {**legacy, "status": "SUCCEEDED", "message": "Async Athena query succeeded.", "rows": 12,
                 "result_s3_uri": "s3://b/runtime/results/x/result.parquet"}
    started = {**legacy, "status": "RUNNING", "message": "Async Athena query started.", "workgroup": "primary"}
    assert handle(writer, table, succeeded)[1]["applied"] is True
    assert handle(writer, table, started)[1]["applied"] is False
    assert table.row()["status"] == "SUCCEEDED" and table.row()["rows"] == 12


def test_running_still_moves_an_active_row_forward(writer):
    legacy = {k: v for k, v in context().items() if k != "execution_id"}
    table = GuardedTable([{**legacy, "status": "REQUESTED"}])
    _, body = handle(writer, table, {"status_context": legacy, "status": "RUNNING", "message": "40 % done"})
    assert body["applied"] is True and table.row()["status"] == "RUNNING"
    _, body = handle(writer, table, {"status_context": legacy, "status": "RUNNING", "message": "80 % done"})
    assert body["applied"] is True and table.row()["message"] == "80 % done"


def test_a_rerun_starts_again_and_the_old_executions_late_running_is_dropped(writer, monkeypatch):
    """▷ on a finished run: core writes the new execution's RUNNING row itself (not through the status
    writer), which resets the row; the new execution then reports normally, and the old one's late RUNNING
    is dropped."""
    world = World(monkeypatch)
    tile = async_tile()
    world.run(tile, inputs(region="West"))
    old = world.async_calls[0]["status_context"]
    world.table.only().update(status="SUCCEEDED", message="done")
    world.run(tile, inputs(region="West"), trigger_kind="run", rerun="force")
    current = world.table.only()
    assert current["status"] == "RUNNING" and current["execution_id"] != old["execution_id"]

    table = GuardedTable([current])
    new = world.async_calls[1]["status_context"]
    row = lambda: table.row(current["run_id"], current["runtime_tile_key"])  # noqa: E731
    assert handle(writer, table, {"status_context": old, "status": "RUNNING"})[1]["applied"] is False
    assert handle(writer, table, {"status_context": new, "status": "RUNNING", "message": "started"})[1]["applied"]
    assert handle(writer, table, {"status_context": new, "status": "SUCCEEDED", "message": "ok"})[1]["applied"]
    assert handle(writer, table, {"status_context": new, "status": "RUNNING"})[1]["applied"] is False
    assert row()["status"] == "SUCCEEDED" and row()["execution_id"] == new["execution_id"]


# --- newer executions win ------------------------------------------------------------------------------
def test_a_late_record_from_an_older_execution_leaves_the_row_alone(writer, caplog):
    table = GuardedTable([{**context("e2"), "status": "RUNNING", "message": "the rerun"}])
    with caplog.at_level(logging.INFO, logger="stratabi.status_writer"):
        _, failure = handle(writer, table, destination(context("e1")))
        _, report = handle(writer, table, {"status_context": context("e1"), "status": "SUCCEEDED"})
    assert failure["applied"] is False and report["applied"] is False
    assert table.row() == {**context("e2"), "status": "RUNNING", "message": "the rerun"}
    assert sum("superseded" in rec.getMessage() for rec in caplog.records) == 2


def test_a_core_rerun_makes_a_newer_execution_and_the_old_ones_failure_record_is_dropped(writer, monkeypatch):
    world = World(monkeypatch)
    tile = async_tile()
    world.run(tile, inputs(region="West"))
    first_event = world.async_calls[0]
    world.table.only().update(status="SUCCEEDED", message="done")
    world.run(tile, inputs(region="West"), trigger_kind="run", rerun="force")      # ▷: same run id, new execution
    current = world.table.only()
    assert current["execution_id"] != first_event["status_context"]["execution_id"]

    table = GuardedTable([current])
    record = destination(first_event["status_context"])
    record["requestPayload"] = first_event                                        # the old invocation's event
    _, body = handle(writer, table, record)
    assert body["applied"] is False
    assert table.row(current["run_id"], current["runtime_tile_key"]) == current

    record = destination(world.async_calls[1]["status_context"])                  # the current execution's
    _, body = handle(writer, table, record)
    assert body["applied"] is True
    assert table.row(current["run_id"], current["runtime_tile_key"])["status"] == "TIMEOUT"


def test_the_condition_sent_to_dynamodb(writer):
    legacy = {k: v for k, v in context().items() if k != "execution_id"}
    table = GuardedTable([{**context(), "status": "RUNNING"}])
    handle(writer, table, {"status_context": context(), "status": "RUNNING"})
    handle(writer, table, {"status_context": context(), "status": "SUCCEEDED"})
    handle(writer, table, destination(legacy))
    handle(writer, table, {"status_context": legacy, "status": "RUNNING"})
    handle(writer, table, {"status_context": legacy, "status": "SUCCEEDED"})
    running, final, legacy_failure, legacy_running, legacy_final = table.calls
    assert running["condition"] == ("attribute_not_exists(run_id) OR (execution_id = :e AND "
                                    "NOT (#st IN (:f0, :f1, :f2, :f3)))")
    assert final["condition"] == ("attribute_not_exists(run_id) OR (execution_id = :e AND "
                                  "(NOT (#st IN (:f0, :f1, :f2, :f3)) OR closed_by = :core))")
    assert legacy_failure["condition"] == ("attribute_not_exists(run_id) OR "
                                           "(NOT (#st IN (:f0, :f1, :f2, :f3)) OR closed_by = :core)")
    assert legacy_running["condition"] == "attribute_not_exists(run_id) OR NOT (#st IN (:f0, :f1, :f2, :f3))"
    assert legacy_final["condition"] is None                 # a final status without an execution: as before
    for call in table.calls[:4]:                 # every value and name is used (DynamoDB refuses unused ones)
        assert call["names"] == {"#st": "status"}
        assert set(call["values"]) == set(re.findall(r":\w+", call["condition"]))
        assert {call["values"][f":f{i}"] for i in range(4)} == {"SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT"}


# --- writes from before execution ids ------------------------------------------------------------------
def test_a_final_report_without_an_execution_id_works_as_before(writer):
    legacy = {k: v for k, v in context().items() if k != "execution_id"}
    table = GuardedTable([{**legacy, "status": "FAILED"}])
    code, body = handle(writer, table, {"status_context": legacy, "status": "succeeded", "message": "again"})
    assert code == 200 and body["applied"] is True and table.row()["status"] == "SUCCEEDED"  # unprotected
    assert table.calls[-1]["condition"] is None


def test_a_plain_report_with_an_execution_id_is_written(writer):
    table = GuardedTable([{**context(), "status": "RUNNING"}])
    code, body = handle(writer, table, {**context(), "status": "SUCCEEDED", "message": "1,204 rows"})
    assert code == 200 and body == {"ok": True, "applied": True, "runtime_tile_key": KEY, "run_id": RUN,
                                    "status": "SUCCEEDED"}
    assert table.row()["status"] == "SUCCEEDED" and table.row()["result_s3_uri"].startswith("s3://b/")


def test_a_first_report_creates_the_row(writer):
    table = GuardedTable()
    _, body = handle(writer, table, {"status_context": context(), "status": "RUNNING"})
    assert body["applied"] is True and table.row()["status"] == "RUNNING"


def test_an_unexpected_dynamodb_error_is_reported_not_swallowed(writer):
    class Broken:
        def put_item(self, **kw):
            raise RuntimeError("ProvisionedThroughputExceededException")

    code, body = handle(writer, Broken(), {"status_context": context(), "status": "SUCCEEDED"})
    assert code == 400 and body["ok"] is False


# --- core's async Athena Lambda ------------------------------------------------------------------------
@pytest.fixture()
def athena():
    invoked = []
    module = _load("athena_async_exec", ("infra", "lambda", "athena_async", "athena_async.py"),
                   {"boto3": _fake_boto3(invoked), "awswrangler": types.SimpleNamespace()})
    module.invoked = invoked
    return module


def test_athena_statuses_echo_the_execution_id_through_the_status_writer(athena):
    athena.write_status(status_writer_lambda_arn="arn:aws:lambda:us-east-1:1:function:p-status-writer",
                        status_context=context(exec_type="athena"), status="RUNNING", message="started")
    sent = json.loads(athena.invoked[0]["Payload"])
    assert sent["execution_id"] == "e1" and sent["status"] == "RUNNING"
    assert athena.invoked[0]["InvocationType"] == "Event"


def test_athena_direct_writes_use_the_same_guard(athena):
    table = GuardedTable([{**context("e2", exec_type="athena"), "status": "RUNNING"}])
    athena.TABLE = table
    athena.write_status(status_writer_lambda_arn=None, status_context=context("e1", exec_type="athena"),
                        status="FAILED", message="late")
    assert table.row()["execution_id"] == "e2" and table.row()["status"] == "RUNNING"       # dropped
    athena.write_status(status_writer_lambda_arn=None, status_context=context("e2", exec_type="athena"),
                        status="SUCCEEDED", message="ok")
    athena.write_status(status_writer_lambda_arn=None, status_context=context("e2", exec_type="athena"),
                        status="RUNNING", message="a late start report")
    assert table.row()["status"] == "SUCCEEDED"                                               # final stays final
    assert table.calls[0]["condition"].startswith("attribute_not_exists(run_id) OR (execution_id = :e")


@pytest.mark.parametrize("execution_id", ["e1", None])
def test_athenas_late_query_started_never_replaces_its_success_in_the_direct_fallback(athena, execution_id):
    ctx = context(execution_id, exec_type="athena")
    if execution_id is None:
        ctx.pop("execution_id")
    table = GuardedTable()
    athena.TABLE = table
    athena.write_status(status_writer_lambda_arn=None, status_context=ctx, status="SUCCEEDED",
                        message="Async Athena query succeeded.", rows=12)
    athena.write_status(status_writer_lambda_arn=None, status_context=ctx, status="RUNNING",
                        message="Async Athena query started.")
    assert table.row()["status"] == "SUCCEEDED" and table.row()["rows"] == 12
    running = table.calls[-1]
    assert set(running["values"]) == set(re.findall(r":\w+", running["condition"]))


def test_an_athena_failure_it_catches_is_reported_with_its_execution(athena):
    def boom(**kw):
        raise RuntimeError("SYNTAX_ERROR: line 1:8")

    athena.wr = types.SimpleNamespace(athena=types.SimpleNamespace(read_sql_query=boom))
    table = GuardedTable([{**context(exec_type="athena", result_kind="dataframe", result_format="parquet"),
                           "status": "RUNNING"}])
    athena.TABLE = table
    event = {"status_context": context(exec_type="athena", result_kind="dataframe", result_format="parquet"),
             "resolved_sql": "SELECT 1", "status_writer_lambda_arn": None}
    out = athena.lambda_handler(event, None)
    assert out["ok"] is False and table.row()["status"] == "FAILED" and table.row()["execution_id"] == "e1"


def test_the_athena_lambda_runs_once_and_reports_failures_to_the_status_writer():
    with open(os.path.join(ROOT, "infra", "main.tf"), encoding="utf-8") as f:
        tf = f.read()
    block = re.search(r'resource "aws_lambda_function_event_invoke_config" "stratabi_athena_async" \{(.*?)\n\}',
                      tf, re.S)
    assert block, "the async Athena Lambda has no event invoke config"
    body = block.group(1)
    assert re.search(r"function_name\s*=\s*aws_lambda_function\.stratabi_athena_async\.function_name", body)
    assert re.search(r"maximum_retry_attempts\s*=\s*0\b", body)
    assert re.search(r"on_failure\s*\{\s*destination\s*=\s*aws_lambda_function\.stratabi_status_writer\.arn", body)
    # The function's role may invoke the status writer, which is what a destination needs.
    assert re.search(r'resource "aws_iam_role_policy" "lambda_invoke_status_writer".*?role\s*=\s*'
                     r'aws_iam_role\.stratabi_lambda_role\.id.*?lambda:InvokeFunction.*?'
                     r'aws_lambda_function\.stratabi_status_writer\.arn', tf, re.S)
    assert re.search(r'resource "aws_lambda_function" "stratabi_athena_async" \{.*?role\s*=\s*'
                     r'aws_iam_role\.stratabi_lambda_role\.arn', tf, re.S)
