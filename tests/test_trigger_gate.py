"""The trigger gate: an input change or a finished action reaches only the tiles it concerns.

Before it, every trigger sent a request for every tile; Dash then discarded each tile's first render
still in flight, and tiles the trigger did not concern answered "no update" - so on a dashboard whose
dropdown settled on load, every slider-driven tile stayed on its placeholder for good.
Run with pytest or `python tests/test_trigger_gate.py`."""
import json
import os
import pathlib
import shutil
import subprocess
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import pytest  # noqa: E402

import stratabi.pages.dashboard as d  # noqa: E402

SRC = (pathlib.Path(__file__).resolve().parents[1] / "stratabi" / "pages" / "dashboard.py").read_text(encoding="utf-8")


def test_update_tile_listens_to_its_own_gate_not_the_bus():
    deco = SRC[SRC.index("def update_tile(") - 3000:SRC.index("def update_tile(")]
    assert 'Input({"type": "tile-trigger", "tile_id": MATCH}, "data")' in deco
    assert 'Input("dashboard-trigger-store", "data")' not in deco


def test_meta_lists_the_resolved_triggers_and_mode():
    config = {"layout": [{"id": "rng", "block": {"type": "input_range", "config": {"input_id": "weeks"}}}]}
    tile = d._with_resolved_triggers({"id": "t", "triggered_by": ["rng"], "load": {"mode": "input"}}, config)
    assert d._trigger_meta(tile) == {"triggers": ["rng", "weeks"], "mode": "input"}
    assert d._trigger_meta({"id": "x"}) == {"triggers": [], "mode": "load_once"}


def _gate(cases):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = ("const window = {dash_clientside: {no_update: 'SKIP'}};\nconst gate = (" + d._TRIGGER_GATE + ");\n"
              "console.log(JSON.stringify(JSON.parse(process.argv[1]).map((c) => gate(...c) !== 'SKIP')));")
    done = subprocess.run([node, "-e", script, json.dumps(cases)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_the_gate_forwards_whenever_the_server_could_act():
    triggers = [{"trigger_type": "input", "trigger_tile_id": "weeks"},
                {"trigger_type": "input", "trigger_tile_id": "region"},
                {"trigger_type": "action", "trigger_tile_id": "make_report"},
                {"trigger_type": "input", "trigger_tile_id": None}]
    tiles = [{"id": "a", "triggered_by": ["rng", "weeks"], "load": {"mode": "input"}},
             {"id": "b", "triggered_by": ["make_report"], "load": {"mode": "load_once"}},
             {"id": "c", "load": {"mode": "input"}},
             {"id": "e", "load": {"mode": "always"}},
             {"id": "f", "load": {"mode": "load_once"}}]
    cases, expected = [], []
    for tile in tiles:
        meta = d._trigger_meta(tile)
        for trig in triggers:
            cases.append([trig, meta])
            expected.append(d.should_execute_tile(tile, "dashboard-trigger-store", trig))
    forwarded = _gate(cases)
    for (trig, meta), server, gate in zip(cases, expected, forwarded):
        assert gate == server, (trig, meta)
    # The case that was broken: a dropdown settling on load does not reach a slider-driven tile.
    assert _gate([[triggers[1], d._trigger_meta(tiles[0])]]) == [False]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
