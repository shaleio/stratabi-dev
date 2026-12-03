"""Lambda tiles for data-source connectors: a sync event always carries the call's deadline and an async
event carries one only when the tile declares exec.timeout_seconds (core sets no limit on async work), a
module may answer TIMEOUT, core stops waiting on a sync call with its own message, an async run past its
declared deadline is failed, every invocation gets its own execution id, and a sync tile that reads data
reuses its last result the way async tiles do, while action tiles always call the Lambda. No AWS.

Run with pytest or `python -m pytest tests/test_lambda_deadline.py`."""
import importlib.util
import os
import sys
import time
import types

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import pytest  # noqa: E402

import stratabi.core.lambda_runner as lr  # noqa: E402
import stratabi.core.runner as r  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACTOR = {"actor": "ana", "actor_verified": True, "auth_mode": "oidc"}


def sync_tile(mode="load_once", tile_id="q", **exec_extra):
    return {"id": tile_id, "exec": {"type": "lambda", "module_id": "pg", "lambda_index": 0, "sync": True, **exec_extra},
            "load": {"mode": mode}, "block": {"type": "table", "config": {}}}


def async_tile(tile_id="q", **exec_extra):
    return {"id": tile_id, "exec": {"type": "lambda", "module_id": "pg", "lambda_index": 0, **exec_extra},
            "load": {"mode": "input"}, "block": {"type": "table", "config": {}}}


def inputs(**values):
    return {"inputs": values}


class StatusTable:
    def __init__(self):
        self.rows, self.puts = {}, []

    def get_item(self, Key):
        row = self.rows.get((Key["runtime_tile_key"], Key["run_id"]))
        return {"Item": dict(row)} if row else {}

    def put_item(self, Item, **_condition):
        self.puts.append(dict(Item))
        self.rows[(Item["runtime_tile_key"], Item["run_id"])] = dict(Item)

    def only(self):
        assert len(self.rows) == 1, self.rows
        return next(iter(self.rows.values()))


class World:
    """The runner with a fake status table, a fake module Lambda and a result loader that names the run."""

    def __init__(self, monkeypatch):
        self.table, self.calls, self.async_calls = StatusTable(), [], []
        self.answer = {"status": "SUCCEEDED", "message": "ok"}
        self.load_fails = False
        monkeypatch.setattr(r, "_get_status_table", lambda: self.table)
        monkeypatch.setattr(r, "resolve_module_for_execution",
                            lambda mid, idx: {"module_id": mid, "lambda_index": idx, "lambda_arn": "stratabi-pg-query"})
        monkeypatch.setattr(r, "_actor_fields", lambda: dict(ACTOR))
        monkeypatch.setattr(r, "invoke_lambda_sync", self._invoke_sync)
        monkeypatch.setattr(r, "invoke_lambda_async", lambda arn, payload: self.async_calls.append(payload) or {})
        monkeypatch.setattr(r, "load_result_from_status", self._load)
        monkeypatch.delenv("STRATABI_SYNC_LAMBDA_TIMEOUT", raising=False)

    def _invoke_sync(self, arn, payload, timeout):
        self.calls.append((payload, timeout))
        answer = self.answer(payload) if callable(self.answer) else self.answer
        if isinstance(answer, BaseException):
            raise answer
        return answer if "payload" in answer else {"payload": answer, "function_error": None}

    def _load(self, status, columns=None, **_):
        if self.load_fails:
            raise RuntimeError("NoSuchKey")
        return f"result of {status['run_id'][:8]} ({status['message']})"

    def run(self, tile, inp=None, trigger_kind="load", rerun=None, session="rs1"):
        return r.execute_tile(tile, inp if inp is not None else inputs(), dashboard_key="k", runtime_session_id=session,
                              rerun=rerun, trigger_kind=trigger_kind)


@pytest.fixture()
def world(monkeypatch):
    return World(monkeypatch)


# --- 1. the deadline is in the event ------------------------------------------------------------------
def test_a_sync_event_carries_its_budget_and_deadline(world):
    before = int(time.time() * 1000)
    world.run(sync_tile())
    after = int(time.time() * 1000)
    payload, timeout = world.calls[0]
    assert payload["budget_ms"] == 25_000 and timeout == 25          # the install default, 25 s
    assert before + 25_000 <= payload["deadline_epoch_ms"] <= after + 25_000
    # The status context (and so the status row) carries them too.
    assert payload["status_context"]["deadline_epoch_ms"] == payload["deadline_epoch_ms"]
    assert world.table.only()["budget_ms"] == 25_000


def test_an_async_event_carries_its_budget_and_deadline_and_the_row_keeps_it(world):
    before = int(time.time() * 1000)
    out = world.run(async_tile(timeout_seconds=120), inputs(region="West"))
    assert out["status"] == "RUNNING"
    payload = world.async_calls[0]
    assert payload["budget_ms"] == 120_000 and payload["deadline_epoch_ms"] >= before + 120_000
    row = world.table.only()
    assert row["status"] == "RUNNING" and row["deadline_epoch_ms"] == payload["deadline_epoch_ms"]


def test_an_async_tile_without_a_declared_timeout_gets_no_deadline(world):
    world.run(async_tile())
    payload = world.async_calls[0]
    assert "budget_ms" not in payload and "deadline_epoch_ms" not in payload
    assert "deadline_epoch_ms" not in payload["status_context"] and "deadline_epoch_ms" not in world.table.only()


def test_an_async_deadline_has_no_maximum(world):
    world.run(async_tile(timeout_seconds=6 * 3600))                      # a six-hour job behind a module
    assert world.async_calls[0]["budget_ms"] == 6 * 3600 * 1000


# --- 2. timeouts: the install default, tile overrides, the caps ----------------------------------------
@pytest.mark.parametrize("env,expected", [(None, 25), ("40", 40), ("120", 120), ("500", 120), ("0", 25),
                                          ("abc", 25), ("", 25)])
def test_the_install_default(monkeypatch, env, expected):
    if env is None:
        monkeypatch.delenv("STRATABI_SYNC_LAMBDA_TIMEOUT", raising=False)
    else:
        monkeypatch.setenv("STRATABI_SYNC_LAMBDA_TIMEOUT", env)
    assert lr.sync_timeout_default() == expected


@pytest.mark.parametrize("requested,sync,expected", [
    (None, True, 40),        # the install's (set to 40 below)
    (10, True, 10),          # a tile may lower it
    (90, True, 90),          # or raise it
    (500, True, 120),        # up to the sync maximum
    (None, False, None),     # async: no deadline unless the tile declares one
    (300, False, 300),
    (5000, False, 5000),     # and no maximum
    (86400, False, 86400),
    (0, False, None),
    ("abc", True, 40),
])
def test_tile_overrides_and_caps(monkeypatch, requested, sync, expected):
    monkeypatch.setenv("STRATABI_SYNC_LAMBDA_TIMEOUT", "40")
    exec_cfg = {} if requested is None else {"timeout_seconds": requested}
    assert lr.tile_budget_seconds(exec_cfg, sync=sync) == expected


def test_the_tiles_budget_reaches_the_event_and_the_wait(world, monkeypatch):
    world.run(sync_tile(timeout_seconds=10))
    world.run(sync_tile(tile_id="big", timeout_seconds=600))
    monkeypatch.setenv("STRATABI_SYNC_LAMBDA_TIMEOUT", "50")
    world.run(sync_tile(tile_id="plain"))
    assert [(p["budget_ms"], t) for p, t in world.calls] == [(10_000, 10), (120_000, 120), (50_000, 50)]


def test_an_embedded_apps_sync_operation_uses_the_install_default_and_the_cap(monkeypatch):
    from stratabi.core import html_app

    monkeypatch.setenv("STRATABI_SYNC_LAMBDA_TIMEOUT", "33")
    module = {"lambdas": [{"function_id": "a"}, {"function_id": "b", "timeout_seconds": 900},
                          {"function_id": "c", "timeout_seconds": 15}]}
    assert [html_app._timeout(module, f) for f in ("a", "b", "c", "missing")] == [33, 120, 15, 33]


class FakeConfig:
    def __init__(self, **kw):
        self.kw = kw


class ReadTimeoutError(Exception):
    """Named like botocore's: core recognises it by name (tests stub botocore)."""


def _sync_client(monkeypatch, behaviour):
    made = []

    class Client:
        def __init__(self, config):
            self.config = config

        def invoke(self, **kw):
            return behaviour(kw)

    def client(service, region_name=None, config=None):
        made.append(config.kw)
        return Client(config)

    monkeypatch.setattr(lr, "boto3", types.SimpleNamespace(client=client))
    monkeypatch.setitem(sys.modules, "botocore.config", types.SimpleNamespace(Config=FakeConfig))
    monkeypatch.setattr(lr, "_sync_clients", {})
    monkeypatch.setenv("STRATABI_DEPLOYMENT_ID", "stratabi")
    return made


def test_core_waits_the_budget_plus_a_margin_and_never_retries(monkeypatch):
    class Body:
        def read(self):
            return b'{"status": "SUCCEEDED"}'

    made = _sync_client(monkeypatch, lambda kw: {"StatusCode": 200, "Payload": Body()})
    out = lr.invoke_lambda_sync("stratabi-pg-query", {"x": 1}, 25)
    assert out["payload"] == {"status": "SUCCEEDED"}
    assert made == [{"read_timeout": 25 + lr.SYNC_MARGIN_SECONDS, "connect_timeout": 5, "retries": {"max_attempts": 0}}]
    lr.invoke_lambda_sync("stratabi-pg-query", {}, 999)
    assert made[-1]["read_timeout"] == lr.SYNC_TIMEOUT_MAX + lr.SYNC_MARGIN_SECONDS


def test_a_read_timeout_becomes_cores_own_timeout(monkeypatch):
    def slow(kw):
        raise ReadTimeoutError("Read timeout on endpoint URL: https://lambda.us-east-1.amazonaws.com/...")

    _sync_client(monkeypatch, slow)
    with pytest.raises(lr.LambdaTimeout) as caught:
        lr.invoke_lambda_sync("stratabi-pg-query", {}, 25)
    assert caught.value.budget_seconds == 25 and caught.value.function == "stratabi-pg-query"


def test_other_invoke_errors_are_not_called_timeouts(monkeypatch):
    def denied(kw):
        raise PermissionError("AccessDeniedException")

    _sync_client(monkeypatch, denied)
    with pytest.raises(PermissionError):
        lr.invoke_lambda_sync("stratabi-pg-query", {}, 25)


# --- 3. core's own timeout message ---------------------------------------------------------------------
def test_a_sync_call_core_gave_up_on_fails_the_tile_with_cores_message(world):
    world.answer = lr.LambdaTimeout("stratabi-pg-query", 25)
    out = world.run(sync_tile())
    assert out["status"] == "FAILED" and out["message"].startswith("Timed out: ")
    assert "within 25 s" in out["message"] and "exec.timeout_seconds" in out["message"]
    assert "Read timeout" not in out["message"] and "botocore" not in out["message"]
    row = world.table.only()
    assert row["status"] == "TIMEOUT" and row["message"] == out["message"]


def test_the_functions_own_lambda_timeout_is_a_timeout_too(world):
    world.answer = {"payload": {"errorMessage": "2026-12-02T10:00:00Z abc Task timed out after 15.02 seconds"},
                    "function_error": "Unhandled"}
    out = world.run(sync_tile())
    assert out["status"] == "FAILED" and out["message"].startswith("Timed out: the function reached its own")
    assert world.table.only()["status"] == "TIMEOUT"


# --- 4. the module's TIMEOUT is shown ------------------------------------------------------------------
def test_a_sync_module_that_answers_timeout(world):
    world.answer = {"status": "TIMEOUT", "message": "The query was cancelled at its deadline (24 s)."}
    out = world.run(sync_tile())
    assert out == {"status": "FAILED", "message": "Timed out: The query was cancelled at its deadline (24 s)."}
    assert world.table.only()["status"] == "TIMEOUT"


def test_a_timeout_without_a_message_still_says_what_happened(world):
    world.answer = {"status": "timeout"}
    out = world.run(sync_tile(timeout_seconds=12))
    assert out["message"] == "Timed out: The module stopped at its deadline (12 s) before it had a result."


def test_an_async_run_that_reported_timeout(world):
    world.run(async_tile(), inputs(region="West"))
    row = world.table.only()
    row.update(status="TIMEOUT", message="The query was cancelled at its deadline (899 s).")
    out = world.run(async_tile(), inputs(region="West"))
    assert out["status"] == "FAILED" and out["message"] == "Timed out: The query was cancelled at its deadline (899 s)."
    assert len(world.async_calls) == 1                                   # reported, not restarted
    # A fresh page load retries it, as it does a failed run.
    assert world.run(async_tile(), inputs(region="West"), rerun="retry_failed")["status"] == "RUNNING"
    assert len(world.async_calls) == 2


def test_the_tile_shows_timed_out_as_its_title():
    import stratabi.pages.dashboard as d

    panel = d.error_panel("Timed out: The query was cancelled at its deadline (24 s).")
    assert panel.children[0].children == "Timed out"
    assert panel.children[1].children == "The query was cancelled at its deadline (24 s)."


def test_the_status_writer_accepts_timeout(monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(resource=lambda *a, **k: types.SimpleNamespace(
        Table=lambda name: None)))
    path = os.path.join(ROOT, "infra", "lambda", "status_writer", "status_writer.py")
    spec = importlib.util.spec_from_file_location("status_writer_under_test", path)
    writer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(writer)
    assert writer._normalize_status({"status": "TIMEOUT"}) == "TIMEOUT"
    assert writer._normalize_status({"action": "timeout"}) == "TIMEOUT"
    item = writer._build_item({"status_context": {"runtime_tile_key": "a#b", "run_id": "r"}, "status": "TIMEOUT",
                               "message": "cancelled at the deadline"})
    assert item["status"] == "TIMEOUT" and item["message"] == "cancelled at the deadline"


# --- 5. an async run past its deadline + grace becomes FAILED ------------------------------------------
def _age(row, past_deadline_seconds):
    row["deadline_epoch_ms"] = int(time.time() * 1000) - past_deadline_seconds * 1000


def test_an_async_run_past_its_deadline_and_grace_is_failed_as_timed_out(world):
    world.run(async_tile(timeout_seconds=60), inputs(region="West"))
    row = world.table.only()
    _age(row, r.ASYNC_GRACE_SECONDS + 5)
    out = world.run(async_tile(timeout_seconds=60), inputs(region="West"))
    assert out["status"] == "FAILED" and "timed out" in out["message"].lower() and "60 s" in out["message"]
    assert world.table.only()["status"] == "FAILED"                       # written back
    assert len(world.async_calls) == 1


def test_within_the_grace_period_the_run_is_still_running(world):
    world.run(async_tile(timeout_seconds=60), inputs(region="West"))
    _age(world.table.only(), r.ASYNC_GRACE_SECONDS - 20)
    assert world.run(async_tile(timeout_seconds=60), inputs(region="West"))["status"] == "RUNNING"


def test_a_declared_deadline_decides_not_the_last_update(world):
    """A long run that has not reported for a while, but whose declared deadline is still ahead, keeps running."""
    world.run(async_tile(timeout_seconds=7200), inputs(region="West"))
    world.table.only()["updated_at"] = "2020-01-01T00:00:00+00:00"
    assert world.run(async_tile(timeout_seconds=7200), inputs(region="West"))["status"] == "RUNNING"


def test_a_long_running_async_module_with_no_declared_timeout_is_never_failed_by_core(world):
    """A scientific job behind a module: started hours ago, no exec.timeout_seconds, still reporting progress
    through the status writer. Core passes no deadline and fails nothing for time; the result shows when the
    module reports it."""
    tile = async_tile()
    world.run(tile, inputs(region="West"))
    payload = world.async_calls[0]
    assert "deadline_epoch_ms" not in payload
    row = world.table.only()
    row["created_at"] = "2026-12-02T00:00:00+00:00"                       # hours before "now"
    for hour in range(1, 13):                                             # twelve hours of progress reports
        row.update(status="RUNNING", message=f"Simulating: {hour * 8} % done", updated_at=r._now_iso())
        assert world.run(tile, inputs(region="West")) == {"status": "RUNNING", "run_id": payload["run_id"]}
    assert all(put.get("status") != "FAILED" for put in world.table.puts)
    row.update(status="SUCCEEDED", message="done", updated_at=r._now_iso())
    assert world.run(tile, inputs(region="West")).startswith("result of")
    assert len(world.async_calls) == 1


def test_a_silent_worker_without_a_declared_timeout_keeps_todays_rule(world):
    """Unchanged: a run with no deadline that has reported nothing for STRATABI_ASYNC_STALE_SECONDS (15 min) is
    treated as a dead worker. It measures silence, not run time, and its own late report still replaces it."""
    world.run(async_tile(), inputs(region="West"))
    world.table.only()["updated_at"] = "2020-01-01T00:00:00+00:00"
    out = world.run(async_tile(), inputs(region="West"))
    assert out["status"] == "FAILED" and "No completion reported" in out["message"]
    assert world.table.only()["closed_by"] == "core"


# --- execution ids --------------------------------------------------------------------------------------
def test_every_invocation_gets_its_own_execution_id(world):
    world.run(sync_tile("manual"), trigger_kind="run", rerun="force")
    world.run(sync_tile("manual"), trigger_kind="run", rerun="force")
    first, second = (p["status_context"]["execution_id"] for p, _ in world.calls)
    assert first != second and len(first) == 32
    assert {row["execution_id"] for row in world.table.rows.values()} == {first, second}


def test_an_async_rerun_is_a_new_execution_of_the_same_run(world):
    tile = async_tile()
    world.run(tile, inputs(region="West"))
    row = world.table.only()
    first = row["execution_id"]
    assert world.async_calls[0]["status_context"]["execution_id"] == first
    row.update(status="SUCCEEDED", message="done")
    world.run(tile, inputs(region="West"), trigger_kind="run", rerun="force")
    again = world.table.only()
    assert again["run_id"] == row["run_id"] and again["status"] == "RUNNING" and again["execution_id"] != first
    assert world.async_calls[1]["status_context"]["execution_id"] == again["execution_id"]


# --- 6. a cache hit skips the invoke -------------------------------------------------------------------
@pytest.mark.parametrize("mode,trigger", [("load_once", "load"), ("input", "input"), ("input", "load"),
                                          ("interval", "interval")])
def test_a_sync_tile_that_reads_reuses_its_last_result(world, mode, trigger):
    first = world.run(sync_tile(mode), inputs(region="West"), trigger_kind=trigger)
    again = world.run(sync_tile(mode), inputs(region="West"), trigger_kind=trigger, rerun="retry_failed")
    assert again == first and len(world.calls) == 1


def test_other_inputs_dashboards_or_sessions_are_not_a_hit(world):
    world.run(sync_tile("input"), inputs(region="West"), trigger_kind="input")
    world.run(sync_tile("input"), inputs(region="East"), trigger_kind="input")
    world.run(sync_tile("load_once"), inputs(region="West"))
    world.run(sync_tile("load_once"), inputs(region="East"))              # load_once: still the same inputs only
    world.run(sync_tile("input"), inputs(region="West"), trigger_kind="input", session="rs2")
    r.execute_tile(sync_tile("input"), inputs(region="West"), dashboard_key="other", runtime_session_id="rs1",
                   trigger_kind="input")
    assert len(world.calls) == 6


def test_another_viewer_is_not_a_hit(world, monkeypatch):
    world.run(sync_tile(), inputs(region="West"))
    monkeypatch.setattr(r, "_actor_fields", lambda: {**ACTOR, "actor": "bo"})
    world.run(sync_tile(), inputs(region="West"))
    assert len(world.calls) == 2


def test_a_failed_or_timed_out_result_is_never_reused(world):
    world.answer = {"status": "FAILED", "message": "relation does not exist"}
    world.run(sync_tile(), inputs(region="West"))
    world.answer = {"status": "TIMEOUT", "message": "cancelled"}
    world.run(sync_tile(), inputs(region="West"))
    world.answer = {"status": "SUCCEEDED", "message": "ok"}
    assert world.run(sync_tile(), inputs(region="West")).startswith("result of")
    assert len(world.calls) == 3


def test_a_result_that_no_longer_loads_is_fetched_again(world):
    world.run(sync_tile(), inputs(region="West"))
    world.load_fails = True
    with pytest.raises(RuntimeError):
        world.run(sync_tile(), inputs(region="West"))                   # the fresh result fails to load too
    assert len(world.calls) == 2


# --- 7. action tiles are never cached ------------------------------------------------------------------
@pytest.mark.parametrize("mode,trigger,rerun", [
    ("manual", "run", "force"),          # ▷ on an action tile
    ("manual", "input", None),           # an action triggered_by an input
    ("manual", "load", "retry_failed"),
    ("always", "interval", None),        # new work on every call
    ("always", "load", None),
])
def test_action_and_always_tiles_call_the_lambda_every_time(world, mode, trigger, rerun):
    a = world.run(sync_tile(mode), inputs(region="West"), trigger_kind=trigger, rerun=rerun)
    b = world.run(sync_tile(mode), inputs(region="West"), trigger_kind=trigger, rerun=rerun)
    assert len(world.calls) == 2
    run_ids = [p["run_id"] for p, _ in world.calls]
    assert run_ids[0] != run_ids[1] and a != b                          # each call is its own run


@pytest.mark.parametrize("trigger,rerun", [("run", "force"), ("action", "force"), ("refresh", None),
                                           ("app", "force")])
def test_an_explicit_request_always_calls_the_lambda(world, trigger, rerun):
    world.run(sync_tile("input"), inputs(region="West"), trigger_kind="input")
    world.run(sync_tile("input"), inputs(region="West"), trigger_kind=trigger, rerun=rerun)
    assert len(world.calls) == 2


def test_an_explicit_run_refreshes_what_the_next_page_load_reuses(world):
    world.answer = {"status": "SUCCEEDED", "message": "v1"}
    world.run(sync_tile("input"), inputs(region="West"), trigger_kind="input")
    world.answer = {"status": "SUCCEEDED", "message": "v2"}
    world.run(sync_tile("input"), inputs(region="West"), trigger_kind="run", rerun="force")
    out = world.run(sync_tile("input"), inputs(region="West"), trigger_kind="load", rerun="retry_failed")
    assert out.endswith("(v2)") and len(world.calls) == 2


def test_an_embedded_apps_operation_is_never_answered_from_cache(world):
    from stratabi.core import html_app

    operation = {"op": "state", "function_id": "ui", "mode": "sync", "lambda_index": 0, "timeout": 15}
    op_tile = html_app._op_tile({"id": "mail"}, "pg", operation)
    for _ in range(2):
        r.execute_tile(op_tile, {"inputs": {}}, dashboard_key="k", runtime_session_id="rs1", rerun="force",
                       trigger_kind="app")
    assert len(world.calls) == 2 and world.calls[0][1] == 15


# --- the rest of the status payload --------------------------------------------------------------------
def test_a_sync_module_that_answers_running_gets_a_clear_failure(world):
    world.answer = {"status": "RUNNING", "message": "started"}
    out = world.run(sync_tile())
    assert out["status"] == "FAILED" and "does not wait for background work" in out["message"]


def test_succeeded_pulls_the_result_from_the_status_context(world):
    world.answer = {"status": "SUCCEEDED", "message": "12 rows"}
    out = world.run(sync_tile())
    row = world.table.only()
    assert out == f"result of {row['run_id'][:8]} (12 rows)" and row["status"] == "SUCCEEDED"
    assert row["result_s3_key"].endswith("/result.parquet") and row["invocation"] == "sync"


def test_inline_html_is_still_never_recorded(world):
    world.answer = {"status": "SUCCEEDED", "inline_html": "<a href='https://one-time'>open</a>"}
    assert world.run(sync_tile("manual"), trigger_kind="run", rerun="force") == "<a href='https://one-time'>open</a>"
    assert world.table.puts == []
