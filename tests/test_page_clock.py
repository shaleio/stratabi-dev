"""The page clock and the dashboard page's callbacks.

1. The tick gate: an interval tick reaches a tile's server callback only when the tile uses
   ticks right now and has answered its previous one (so a tile slower than the clock renders
   instead of piling up requests whose answers are thrown away).
2. No callback mixes ids that always exist (the app shell) with ids that exist only while the
   dashboard page is mounted — the cause of the "nonexistent object" errors in the console.

Run with pytest or `python tests/test_page_clock.py`."""
import ast
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import pytest  # noqa: E402

import stratabi.pages.dashboard as d  # noqa: E402

NU = d.dash.no_update
ROOT = pathlib.Path(__file__).resolve().parents[1] / "stratabi"
ASYNC = {"type": "athena", "async": True}
SYNC = {"type": "athena"}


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


# --- what the gate knows about a tile ----------------------------------------------------------
def test_meta_says_which_tiles_use_the_clock():
    assert d._tick_meta(tile()) == {"timer": False, "async": False}                       # static
    assert d._tick_meta(tile("always")) == {"timer": False, "async": False}               # nothing to run
    assert d._tick_meta(tile("load_once", SYNC)) == {"timer": False, "async": False}
    assert d._tick_meta(tile("interval", SYNC)) == {"timer": True, "async": False}
    assert d._tick_meta(tile("always", SYNC)) == {"timer": True, "async": False}
    assert d._tick_meta(tile("input", ASYNC)) == {"timer": False, "async": True}
    assert d._tick_meta(tile("interval", ASYNC)) == {"timer": True, "async": True}
    assert d._tick_meta(tile(None, {"type": "lambda"})) == {"timer": False, "async": True}
    assert d._tick_meta(tile(None, {"type": "lambda", "sync": True})) == {"timer": False, "async": False}


def test_meta_agrees_with_what_a_tick_can_make_a_tile_do():
    """The gate may only hold back ticks that would do nothing. For every mode / exec / status,
    if the server would act on a tick, the gate's rule lets that tick through."""
    active = sorted(d.ACTIVE_TILE_STATUSES)[0]
    for mode in ("load_once", "input", "manual", "interval", "always"):
        for exec_cfg in (SYNC, ASYNC, {"type": "cache"}, {"type": "lambda"}, {"type": "lambda", "sync": True}):
            for status in (None, "SUCCEEDED", "FAILED", active):
                t = tile(mode, exec_cfg)
                acts = (d.should_execute_tile(t, "dashboard-interval", tile_status=status)
                        or d.should_check_tile(t, "dashboard-interval", status))
                meta = d._tick_meta(t)
                passes = meta["timer"] or (meta["async"] and status in d.ACTIVE_TILE_STATUSES)
                assert passes or not acts, (mode, exec_cfg, status)


def test_every_tile_carries_its_gate_stores():
    for t in (tile(), tile("interval", ASYNC), tile("load_once", SYNC, card={"visible": False})):
        stores = {c.id["type"]: c for c in walk(d.render_tile_card(t))
                  if isinstance(getattr(c, "id", None), dict) and c.id.get("type", "").startswith("tile-")}
        assert {"tile-meta", "tile-tick", "tile-ack"} <= set(stores)
        assert stores["tile-meta"].data == d._tick_meta(t)
        assert not hasattr(stores["tile-tick"], "data") and not hasattr(stores["tile-ack"], "data")   # start empty


# --- the tile callback -------------------------------------------------------------------------
def test_a_tick_through_the_gate_is_the_interval_trigger():
    _stubs.stub_ctx({"type": "tile-tick", "tile_id": "t"}, {"n": 3, "t": 1})
    assert d._tile_trigger() == "dashboard-interval"
    for other in ("dashboard-run-store", "dashboard-config-store", None, {"type": "tile-run", "tile_id": "t"}):
        _stubs.stub_ctx(other, 1)
        assert d._tile_trigger() == other


def _update(cfg, trigger, exec_result, tick, status_store=None):
    orig_exec, orig_prev = d.execute_tile, d._last_success_result
    d.execute_tile = lambda *a, **k: exec_result
    d._last_success_result = lambda *a, **k: None
    _stubs.stub_ctx(trigger, 1)
    try:
        return d.update_tile(cfg, None, tick, None, None, {}, "k", {"runtime_session_id": "rs"},
                             status_store, {"tile_id": "t"}, "")
    finally:
        d.execute_tile, d._last_success_result = orig_exec, orig_prev


def test_every_answer_acknowledges_the_latest_tick():
    cfg = {"_dashboard_key": "k", "layout": [tile("interval", SYNC)]}
    tick = {"n": 7, "t": 123}
    gate = {"type": "tile-tick", "tile_id": "t"}
    out = _update(cfg, gate, "fresh result", tick)
    assert len(out) == 6 and out[4] == tick and out[0] is not NU            # ran, rendered, acknowledged
    # Whatever triggered the call — the tile is free again once it answers.
    assert _update(cfg, "dashboard-run-store", "x", tick)[4] == tick
    assert _update(cfg, "dashboard-config-store", "x", tick)[4] == tick
    # Nothing to do on this tick (a finished load_once tile): still acknowledged, nothing rendered.
    idle = {"_dashboard_key": "k", "layout": [tile("load_once", SYNC)]}
    out = _update(idle, gate, "x", tick, status_store="SUCCEEDED")
    assert out[0] is NU and out[4] == tick
    # Before the first tick there is nothing to acknowledge.
    assert _update(cfg, None, "x", None)[4] is NU


def test_a_tick_still_polls_an_async_run_and_renders_when_it_finishes():
    cfg = {"_dashboard_key": "k", "layout": [tile("input", ASYNC)]}
    gate = {"type": "tile-tick", "tile_id": "t"}
    running = _update(cfg, gate, {"status": "RUNNING"}, {"n": 1, "t": 1}, status_store="RUNNING")
    assert running[1] == "RUNNING"
    done = _update(cfg, gate, "the result", {"n": 2, "t": 2}, status_store="RUNNING")
    assert done[1] == "SUCCEEDED" and done[0] is not NU


# --- the gate itself (JavaScript, run with node when it is available) --------------------------
def _gate(cases):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = ("const window = {dash_clientside: {no_update: 'SKIP'}};\nconst gate = (" + d._TICK_GATE + ");\n"
              "const out = JSON.parse(process.argv[1]).map((c) => { const r = gate(...c); return r === 'SKIP' ? 'SKIP' : r.n; });\n"
              "console.log(JSON.stringify(out));")
    done = subprocess.run([node, "-e", script, json.dumps(cases)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_gate_passes_ticks_only_to_tiles_that_use_them_and_are_free():
    import time
    now = int(time.time() * 1000)
    timer, idle, async_ = {"timer": True, "async": False}, {"timer": False, "async": False}, {"timer": False, "async": True}
    sent = {"n": 4, "t": now - 2000}
    cases = [
        # n, clock period, meta, status, sent, ack
        [5, 1000, idle, "SUCCEEDED", None, None],             # 0 a finished load_once / static tile: never
        [5, 1000, timer, "SUCCEEDED", None, None],            # 1 interval / always, first tick
        [5, 1000, timer, "SUCCEEDED", sent, {"n": 4, "t": 1}],  # 2 answered the last one
        [5, 1000, timer, "SUCCEEDED", sent, {"n": 3, "t": 1}],  # 3 still working on tick 4: wait
        [5, 1000, timer, "SUCCEEDED", sent, None],            # 4 same, nothing answered yet
        [5, 1000, async_, "RUNNING", None, None],             # 5 async run in flight: poll
        [5, 1000, async_, "running", None, None],             # 6 (status in any case)
        [5, 1000, async_, "SUCCEEDED", None, None],           # 7 async, nothing in flight: never
        [5, 1000, async_, None, None, None],                  # 8
        [5, 1000, timer, None, {"n": 4, "t": now - 61000}, None],   # 9 no answer for over a minute: carry on
        [5, 60000, timer, None, {"n": 4, "t": now - 61000}, None],  # 10 a 60 s clock waits up to 300 s
        [5, 60000, timer, None, {"n": 4, "t": now - 301000}, None],  # 11 …and no longer
        [0, 1000, timer, None, None, None],                   # 12 the clock has not ticked
        [5, 1000, None, "RUNNING", None, None],               # 13 a tile with no meta (being replaced)
    ]
    assert _gate(cases) == ["SKIP", 5, 5, "SKIP", "SKIP", 5, 5, "SKIP", "SKIP", 5, "SKIP", 5, "SKIP", "SKIP"]


# --- the module controls and the app shell -----------------------------------------------------
def test_dashboard_config_is_not_loaded_off_the_dashboard_page(monkeypatch):
    called = []
    monkeypatch.setattr(d, "_load_dashboard_config", lambda *a, **k: called.append(a) or ({"layout": []}, "controls"))
    for path in ("/", "/builder", "/admin", None, ""):
        assert d.load_dashboard_config(path, "some-key", None, "", None, "u", {}, {}) == (NU, None)
    assert not called
    for path in ("/dashboard", "/dashboard/board__g__1__x", "/dashboard/apps/stratamail"):
        assert d.load_dashboard_config(path, "k", None, "", None, "u", {}, {}) == ({"layout": []}, "controls")
    assert len(called) == 3


def test_the_controls_row_shows_what_the_loader_produced():
    assert d.render_module_controls_row("an app's tabs") == "an app's tabs"
    hidden = d.render_module_controls_row(None)
    ids = {getattr(c, "id", None) for c in walk(hidden)}
    assert {"module-tabs", "module-pagination", "module-prev-btn", "module-next-btn"} <= ids   # ids stay mounted


def test_module_page_switching_is_skipped_while_the_controls_are_not_mounted(monkeypatch):
    monkeypatch.setattr(d, "load_module_json", lambda module_id: {"pages": [{"page_id": "a"}, {"page_id": "b"}]})
    _stubs.stub_ctx("url", "/dashboard/apps/m")
    with pytest.raises(_stubs.PreventUpdate):                       # controls absent: all four are None
        d.update_module_page("/dashboard/apps/m", None, None, None, None, None)
    # Mounted (the pagination and buttons always have a value): behaves as before.
    assert d.update_module_page("/dashboard/apps/m", None, 1, 0, 0, None) == "a"
    assert d.update_module_page("/dashboard", None, 1, 0, 0, "a") is None
    _stubs.stub_ctx("module-tabs", "b")
    assert d.update_module_page("/dashboard/apps/m", "b", 1, 0, 0, "a") == "b"
    _stubs.stub_ctx("module-next-btn", 1)
    assert d.update_module_page("/dashboard/apps/m", "a", 1, 0, 1, "a") == "b"


def _callbacks(source):
    """(function name, [(kind, id or None for a pattern id, optional)]) for each @callback."""
    out = []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, ast.FunctionDef):
            continue
        for deco in fn.decorator_list:
            if isinstance(deco, ast.Call) and getattr(deco.func, "id", getattr(deco.func, "attr", "")) == "callback":
                deps = []
                for node in ast.walk(deco):
                    if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("Output", "Input", "State"):
                        first = node.args[0]
                        optional = any(k.arg == "allow_optional" and getattr(k.value, "value", False) for k in node.keywords)
                        deps.append((node.func.id, first.value if isinstance(first, ast.Constant) else None, optional))
                out.append((fn.name, deps))
    return out


def test_no_dashboard_callback_mixes_shell_ids_with_page_only_ids():
    """Dash reports "A nonexistent object was used in an Input / Output of a Dash callback" when a
    callback is triggered while only some of its ids are in the layout. The app shell's ids
    (`url`, the stores) are always there; the dashboard page's are not. So a callback that writes
    to the shell, or is triggered from it, must not need a page-only id unless it is optional —
    and one that is triggered from the shell may write only to the shell or only to the page."""
    shell = set(re.findall(r'id\s*=\s*["\']([A-Za-z0-9_-]+)["\']', (ROOT / "app.py").read_text(encoding="utf-8")))
    problems = []
    for name, deps in _callbacks((ROOT / "pages" / "dashboard.py").read_text(encoding="utf-8")):
        named = [(kind, ident, opt) for kind, ident, opt in deps if ident is not None]
        outs_shell = [i for k, i, _ in named if k == "Output" and i in shell]
        outs_page = [i for k, i, _ in named if k == "Output" and i not in shell]
        ins_shell = [i for k, i, _ in named if k == "Input" and i in shell]
        need_page = [i for k, i, opt in named if k in ("Input", "State") and i not in shell and not opt]
        if outs_shell and outs_page:
            problems.append(f"{name}: writes to the shell ({outs_shell[0]}) and to the page ({outs_page[0]})")
        if ins_shell and outs_shell and need_page:
            problems.append(f"{name}: triggered from the shell, writes to the shell, but needs page id {need_page[0]}")
    assert not problems, problems


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
