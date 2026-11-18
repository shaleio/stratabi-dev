"""tile.card.timestamp (dashboard schema 1.10.0): an optional "Updated <time>" in faint print at
the foot of a card. Off unless asked for; it marks results, not placeholders.
Run with pytest or `python tests/test_card_timestamp.py`."""
import json
import os
import shutil
import subprocess
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import pytest  # noqa: E402

import stratabi.pages.dashboard as d  # noqa: E402

SCHEMA = os.path.join(os.path.dirname(os.path.dirname(__file__)), "stratabi", "data", "schemas",
                      "dashboard.schema.json")


def walk(comp):
    if comp is None or isinstance(comp, (str, int, float)):
        return
    if isinstance(comp, (list, tuple)):
        for c in comp:
            yield from walk(c)
        return
    yield comp
    yield from walk(getattr(comp, "children", None))


def by_type(tree, kind):
    return [c for c in walk(tree) if isinstance(getattr(c, "id", None), dict) and c.id.get("type") == kind]


def classes(comp):
    return (getattr(comp, "className", "") or "").split()


def tile(card=None, **extra):
    t = {"id": "t", "exec": {"type": "athena"}, "controls": {"run_button": False},
         "block": {"type": "markdown", "config": {"content": "x"}}}
    if card is not None:
        t["card"] = card
    t.update(extra)
    return t


def test_no_timestamp_unless_the_tile_asks_for_one():
    for card in (None, {}, {"timestamp": False}, {"timestamp": "yes"}, {"timestamp": 1}, {"color": "info"}):
        assert not by_type(d.render_tile_card(tile(card)), "tile-stamp")


def test_a_static_tile_has_no_timestamp():
    """Nothing ever updates it, so there is no time to show (and no empty line under it)."""
    static = {"id": "t", "card": {"timestamp": True}, "block": {"type": "markdown", "config": {"content": "x"}}}
    assert not by_type(d.render_tile_card(static), "tile-stamp")


def test_timestamp_sits_at_the_foot_of_the_card():
    out = d.render_tile_card(tile({"timestamp": True}))
    (stamp,) = by_type(out, "tile-stamp")
    assert classes(stamp) == ["sbi-tile-stamp"] and stamp.id == {"type": "tile-stamp", "tile_id": "t"}
    body = next(c for c in walk(out) if type(c).__name__ == "CardBody")
    foot = body.children[-1]                                           # last thing in the card
    assert stamp in list(walk(foot))


def test_timestamp_shares_the_row_with_the_tiles_buttons():
    ticking = tile({"timestamp": True}, exec={"type": "cache", "cache_s3_uri": "k.csv"}, controls={})   # run + download buttons
    out = d.render_tile_card(ticking)
    (stamp,) = by_type(out, "tile-stamp")
    (run,), (download,) = by_type(out, "tile-run"), by_type(out, "tile-artifact-download")
    foot = next(c for c in walk(out) if "justify-content-between" in classes(c))
    assert foot.children[0] is stamp                                   # time on the left…
    assert run in list(walk(foot.children[1])) and download in list(walk(foot.children[1]))   # …buttons on the right
    # Without the option the buttons' row is exactly what it was.
    plain = d.render_tile_card(tile(exec={"type": "cache", "cache_s3_uri": "k.csv"}, controls={}))
    assert any(classes(c) == ["mt-2", "d-flex", "justify-content-end", "gap-1"] for c in walk(plain))
    assert not any("justify-content-between" in classes(c) for c in walk(plain))


def test_timestamp_works_on_an_invisible_card_and_beside_an_inline_run_button():
    out = d.render_tile_card(tile({"visible": False, "timestamp": True},
                                  exec={"type": "athena"}, controls={"run_button": True, "run_position": "right"}))
    assert type(out).__name__ == "Container" and len(by_type(out, "tile-stamp")) == 1
    assert len(by_type(out, "tile-run")) == 1


def _stamp(values):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = ("const window = {dash_clientside: {no_update: 'SKIP'}};\nconst stamp = (" + d._TILE_STAMP + ");\n"
              "console.log(JSON.stringify(JSON.parse(process.argv[1]).map((c) => stamp(c))));")
    done = subprocess.run([node, "-e", script, json.dumps(values)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_only_a_result_counts_as_an_update():
    result = {"props": {"children": "## Fuel", "className": "stratabi-md"}, "type": "Markdown", "namespace": "dash_core_components"}
    frame = {"props": {"srcDoc": "<p>x</p>"}, "type": "Iframe", "namespace": "dash_html_components"}
    working = {"props": {"className": "sbi-building", "children": []}, "type": "Div", "namespace": "dash_html_components"}
    placeholder = {"props": {"className": "text-muted small mb-0 stratabi-placeholder", "children": "Press run"},
                   "type": "Markdown", "namespace": "dash_core_components"}
    several = [result, frame]
    out = _stamp([result, frame, several, "plain text", working, placeholder, None])
    for shown in out[:4]:
        text, title = shown
        assert text.startswith("Updated ") and len(text) > len("Updated ") and title
    assert out[4:] == [["SKIP", "SKIP"]] * 3
    # The two markers are the ones the renderer really uses.
    assert "sbi-building" in classes(d.building_indicator({"id": "t"}))
    waiting = d._initial_tile_content({"id": "t", "exec": {"type": "athena"}, "load": {"mode": "manual"},
                                       "block": {"type": "table", "config": {}}}, None, None)
    assert "stratabi-placeholder" in classes(waiting)


def test_schema_declares_the_option():
    jsonschema = pytest.importorskip("jsonschema")
    with open(SCHEMA, encoding="utf-8") as fh:
        schema = json.load(fh)
    assert schema["$defs"]["card"]["properties"]["timestamp"]["type"] == "boolean"
    assert any(line.startswith("1.10.0:") for line in schema["x-schema-changelog"])
    assert tuple(map(int, schema["x-schema-version"].split("."))) >= (1, 10, 0)
    validator = jsonschema.Draft202012Validator(schema)

    def errors(card):
        doc = {"name": "D", "layout": [{"id": "t", "position": {"row": 0, "order": 0, "width": 12}, "card": card,
                                        "block": {"type": "markdown", "config": {"content": "x"}}}]}
        return list(validator.iter_errors(doc))

    assert not errors({"timestamp": True}) and not errors({"timestamp": False})
    assert not errors({"visible": False, "border": "all", "timestamp": True})
    assert errors({"timestamp": "bottom"}) and errors({"timestamp": 1})


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
