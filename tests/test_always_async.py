"""An async tile in load.mode "always" reports the run it started instead of starting another.

"always" gives every call its own run id, which is what makes a synchronous tile re-read on every
tick. An async tile could therefore never ask about the run a previous tick had started: each
tick started a new one, so the tile ran without end and showed nothing. The tile now remembers
its run in flight (the `tile-run-id` store) and a tick, while that run is in flight, asks the
runner about that run.

Run with pytest or `python tests/test_always_async.py`."""
import json
import os
import re
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import pytest  # noqa: E402

import stratabi.core.runner as r  # noqa: E402
import stratabi.pages.dashboard as d  # noqa: E402

NU = d.dash.no_update
ASYNC = {"type": "athena", "async": True}
SYNC = {"type": "athena"}
ALWAYS = {"id": "t", "exec": {"type": "athena", "async": True, "database": "db"}, "query": {"sql": "SELECT 1"},
          "load": {"mode": "always"}, "block": {"type": "markdown", "config": {"content": "-"}}}


def tile(mode=None, exec_cfg=None, **extra):
    t = {"id": "t", "block": {"type": "markdown", "config": {"content": "x"}}}
    if exec_cfg:
        t["exec"] = exec_cfg
    if mode:
        t["load"] = {"mode": mode}
    t.update(extra)
    return t


def walk(comp):
    if comp is None or isinstance(comp, (str, int, float)):
        return
    if isinstance(comp, (list, tuple)):
        for c in comp:
            yield from walk(c)
        return
    yield comp
    yield from walk(getattr(comp, "children", None))


class StatusTable:
    def __init__(self):
        self.rows, self.gets = {}, []

    def get_item(self, Key):
        self.gets.append(dict(Key))
        row = self.rows.get((Key["runtime_tile_key"], Key["run_id"]))
        return {"Item": dict(row)} if row else {}

    def put_item(self, Item, **_condition):
        self.rows[(Item["runtime_tile_key"], Item["run_id"])] = dict(Item)

    def finish(self, run_id, status="SUCCEEDED"):
        key = next(k for k in self.rows if k[1] == run_id)
        self.rows[key].update(status=status, message="done")


@pytest.fixture()
def runs(monkeypatch):
    table, invoked = StatusTable(), []
    monkeypatch.setattr(r, "_get_status_table", lambda: table)
    monkeypatch.setattr(r, "invoke_lambda_async", lambda arn, payload: invoked.append(payload["run_id"]) or {})
    monkeypatch.setattr(r, "load_result_from_status", lambda status, columns=None, **_: "result of " + status["run_id"][:6])
    monkeypatch.setattr(r, "resolve_module_for_execution",
                        lambda mid, idx: {"module_id": mid, "lambda_index": idx, "lambda_arn": "arn:x"})
    monkeypatch.setenv("STRATABI_ATHENA_ASYNC_LAMBDA_ARN", "arn:athena-async")
    return type("Runs", (), {"table": table, "invoked": invoked})


# --- the runner --------------------------------------------------------------------------------
def test_always_async_asks_about_its_run_instead_of_starting_another(runs):
    first = r.execute_tile(ALWAYS, {}, "k", "rs")
    assert first["status"] == "RUNNING" and re.fullmatch(r"[0-9a-f]{64}", first["run_id"])
    assert runs.invoked == [first["run_id"]]

    # Ticks while it is in flight: the same run is reported, nothing new is started.
    for _ in range(3):
        again = r.execute_tile(ALWAYS, {}, "k", "rs", poll_run_id=first["run_id"])
        assert again == {"status": "RUNNING", "run_id": first["run_id"]}
    assert len(runs.invoked) == 1

    # It finishes: the next tick gets its result.
    runs.table.finish(first["run_id"])
    assert r.execute_tile(ALWAYS, {}, "k", "rs", poll_run_id=first["run_id"]) == "result of " + first["run_id"][:6]
    assert len(runs.invoked) == 1

    # The tick after that is not a check on a run: "always" starts the next one.
    second = r.execute_tile(ALWAYS, {}, "k", "rs")
    assert second["status"] == "RUNNING" and second["run_id"] != first["run_id"] and len(runs.invoked) == 2


def test_always_without_a_run_to_ask_about_behaves_as_before(runs):
    a, b = r.execute_tile(ALWAYS, {}, "k", "rs"), r.execute_tile(ALWAYS, {}, "k", "rs")
    assert a["run_id"] != b["run_id"] and len(runs.invoked) == 2      # every call its own run


def test_a_failed_or_dead_run_is_reported_not_restarted(runs):
    first = r.execute_tile(ALWAYS, {}, "k", "rs")
    runs.table.finish(first["run_id"], status="FAILED")
    out = r.execute_tile(ALWAYS, {}, "k", "rs", poll_run_id=first["run_id"])
    assert out["status"] == "FAILED" and len(runs.invoked) == 1
    # A worker that died without reporting: its row is still RUNNING long after it could be.
    second = r.execute_tile(ALWAYS, {}, "k", "rs")
    key = next(k for k in runs.table.rows if k[1] == second["run_id"])
    runs.table.rows[key]["updated_at"] = "2020-01-01T00:00:00+00:00"
    out = r.execute_tile(ALWAYS, {}, "k", "rs", poll_run_id=second["run_id"])
    assert out["status"] == "FAILED" and "No completion reported" in out["message"]


def test_a_run_id_from_the_browser_can_only_name_a_run_of_this_tile(runs):
    mine = r.execute_tile(ALWAYS, {}, "k", "rs")["run_id"]
    theirs = r.execute_tile(dict(ALWAYS, id="other"), {}, "k", "rs")["run_id"]
    other_session = r.execute_tile(ALWAYS, {}, "k", "someone-else")["run_id"]
    runs.table.finish(theirs)
    runs.table.finish(other_session)
    started = len(runs.invoked)
    mine_key = next(k[0] for k in runs.table.rows if k[1] == mine)

    for foreign in (theirs, other_session, "f" * 64):
        before = len(runs.table.gets)
        out = r.execute_tile(ALWAYS, {}, "k", "rs", poll_run_id=foreign)
        # Not a run of this tile: no result comes back for it and the id is not adopted — the
        # call simply proceeds as an ordinary one (for "always", a new run with its own id).
        assert out["status"] == "RUNNING" and out["run_id"] not in (foreign, mine)
        assert {g["runtime_tile_key"] for g in runs.table.gets[before:]} == {mine_key}   # this tile's partition only
    assert len(runs.invoked) == started + 3

    for junk in ("../../etc", "abc", "", 123, None, "G" * 64, "a" * 63):
        before = len(runs.table.gets)
        r.execute_tile(ALWAYS, {}, "k", "rs", poll_run_id=junk)
        assert len(runs.table.gets) == before + 1                     # the ordinary lookup only


def test_module_lambda_tiles_work_the_same_way(runs):
    lam = {"id": "t", "exec": {"type": "lambda", "module_id": "m", "lambda_index": 0},
           "load": {"mode": "always"}, "block": {"type": "markdown", "config": {"content": "-"}}}
    first = r.execute_tile(lam, {}, "k", "rs")
    assert first["status"] == "RUNNING" and runs.invoked == [first["run_id"]]
    assert r.execute_tile(lam, {}, "k", "rs", poll_run_id=first["run_id"])["run_id"] == first["run_id"]
    runs.table.finish(first["run_id"])
    assert r.execute_tile(lam, {}, "k", "rs", poll_run_id=first["run_id"]) == "result of " + first["run_id"][:6]
    assert len(runs.invoked) == 1


def test_other_modes_are_untouched(runs):
    """Their run ids are worked out again on every call, so they never needed telling."""
    interval = dict(ALWAYS, load={"mode": "interval", "interval_ms": 60000})
    first = r.execute_tile(interval, {}, "k", "rs")
    assert r.execute_tile(interval, {}, "k", "rs") == {"status": "RUNNING", "run_id": first["run_id"]}
    assert len(runs.invoked) == 1


# --- the tile callback -------------------------------------------------------------------------
def _calls(cfg, trigger, status_store, tile_run, exec_result=None):
    """Run the tile callback; return (what execute_tile was asked, the callback's outputs)."""
    seen = {}

    def fake(tile_, inputs, **kwargs):
        seen.update(kwargs)
        return exec_result if exec_result is not None else {"status": "RUNNING", "run_id": "b" * 64}

    orig_exec, orig_prev = d.execute_tile, d._last_success_result
    d.execute_tile, d._last_success_result = fake, (lambda *a, **k: None)
    _stubs.stub_ctx(trigger, 1)
    try:
        out = d.update_tile(cfg, None, {"n": 1, "t": 1}, None, None, {}, "k", {"runtime_session_id": "rs"},
                            status_store, {"tile_id": "t"}, "", tile_run)
    finally:
        d.execute_tile, d._last_success_result = orig_exec, orig_prev
    return seen, out


def test_the_tile_names_its_run_only_when_checking_on_an_always_tile():
    gate = {"type": "tile-tick", "tile_id": "t"}
    mine = "a" * 64
    always = {"_dashboard_key": "k", "layout": [tile("always", ASYNC)]}
    # A tick while its run is in flight: ask about that run.
    assert _calls(always, gate, "RUNNING", mine)[0]["poll_run_id"] == mine
    # A tick when nothing is in flight: start the next run — never "ask about" the finished one.
    assert _calls(always, gate, "SUCCEEDED", mine)[0]["poll_run_id"] is None
    # The run button and a first load are not checks either.
    assert _calls(always, "dashboard-run-store", "RUNNING", mine)[0].get("poll_run_id") is None
    assert _calls(always, None, None, mine)[0]["poll_run_id"] is None
    # Every other mode works its run id out again, exactly as before.
    for mode in ("interval", "input", "load_once"):
        other = {"_dashboard_key": "k", "layout": [tile(mode, ASYNC)]}
        assert _calls(other, gate, "RUNNING", mine)[0]["poll_run_id"] is None


def test_the_tile_remembers_the_run_it_has_in_flight():
    gate = {"type": "tile-tick", "tile_id": "t"}
    always = {"_dashboard_key": "k", "layout": [tile("always", ASYNC)]}
    _, out = _calls(always, None, None, None)                          # a first load starts a run
    assert len(out) == 6 and out[1] == "RUNNING" and out[5] == "b" * 64
    _, out = _calls(always, gate, "RUNNING", "b" * 64, exec_result="the finished result")
    assert out[1] == "SUCCEEDED" and out[0] is not NU and out[5] is NU  # shown; nothing new in flight
    sync = {"_dashboard_key": "k", "layout": [tile("always", SYNC)]}
    assert _calls(sync, gate, None, None, exec_result="fresh")[1][5] is NU


def test_no_two_components_of_a_tile_share_an_id():
    """A store named like the run button would be a duplicate id, and a second match for the
    button's callback."""
    for t in (tile(), tile("always", ASYNC),
              tile("interval", SYNC, controls={"run_button": True, "run_position": "right"})):
        ids = [json.dumps(c.id, sort_keys=True) for c in walk(d.render_tile_card(t)) if getattr(c, "id", None)]
        assert len(ids) == len(set(ids)), sorted(i for i in ids if ids.count(i) > 1)
    stores = {c.id["type"] for c in walk(d.render_tile_card(tile("always", ASYNC)))
              if isinstance(getattr(c, "id", None), dict)}
    assert {"tile-run", "tile-run-id"} <= stores                      # the button, and the store


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
