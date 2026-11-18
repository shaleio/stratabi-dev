"""Tile layout options added in dashboard schema 1.8.0: invisible cards (card.visible /
card.border), the run button beside the content (controls.run_position), and input labels
(config.label_position). Run with pytest or `python tests/test_tile_layout.py`."""
import json
import os
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import stratabi.pages.dashboard as d  # noqa: E402
from stratabi.blocks._label import with_label  # noqa: E402
from stratabi.blocks.input_range import InputRangeBlock  # noqa: E402
from stratabi.blocks.input_select import InputSelectBlock  # noqa: E402
from stratabi.blocks.input_text import InputTextBlock  # noqa: E402

SCHEMA = os.path.join(os.path.dirname(os.path.dirname(__file__)), "stratabi", "data", "schemas",
                      "dashboard.schema.json")


def kind(comp):
    return type(comp).__name__


def walk(comp):
    """Every component in a tree, depth first."""
    if comp is None or isinstance(comp, (str, int, float)):
        return
    if isinstance(comp, (list, tuple)):
        for c in comp:
            yield from walk(c)
        return
    yield comp
    yield from walk(getattr(comp, "children", None))


def classes(comp):
    return (getattr(comp, "className", "") or "").split()


def find(tree, cls):
    return [c for c in walk(tree) if cls in classes(c)]


def run_buttons(tree):
    return [c for c in walk(tree) if isinstance(getattr(c, "id", None), dict) and c.id.get("type") == "tile-run"]


def text_tile(**extra):
    tile = {"id": "q", "block": {"type": "input_text", "config": {"input_id": "q", "multiline": False}}}
    tile.update(extra)
    return tile


# --- invisible cards ---------------------------------------------------------------------------
def test_a_tile_is_a_card_unless_it_says_otherwise():
    for card in (None, {}, {"visible": True}, {"color": "info"}):
        out = d.render_tile_card(text_tile(**({"card": card} if card is not None else {})))
        assert kind(out) == "Card" and "sbi-plain" not in classes(out)


def test_an_invisible_card_is_a_plain_container_with_the_same_contents():
    card = d.render_tile_card(text_tile())
    plain = d.render_tile_card(text_tile(card={"visible": False}))
    assert kind(plain) == "Container" and plain.fluid is True
    assert classes(plain) == ["sbi-plain"]
    assert not [c for c in walk(plain) if kind(c) in ("Card", "CardBody", "CardHeader")]
    # The pieces callbacks address are all still there, with the same ids.
    ids = lambda tree: sorted(json.dumps(c.id, sort_keys=True) for c in walk(tree) if getattr(c, "id", None))  # noqa: E731
    assert ids(plain) == ids(card) and ids(plain)


def test_an_invisible_card_ignores_card_color_and_module_card_classes():
    tile = text_tile(card={"visible": False, "color": "danger", "outline": False}, _card_class="sbi-card-match")
    out = d.render_tile_card(tile)
    assert classes(out) == ["sbi-plain"] and not hasattr(out, "color")


def test_border_draws_the_named_edges_only_on_invisible_cards():
    for border in ("top", "middle", "bottom", "all"):
        out = d.render_tile_card(text_tile(card={"visible": False, "border": border}))
        assert classes(out) == ["sbi-plain", "sbi-plain-bordered", f"sbi-border-{border}"]
    for border in ("none", None, "left", "top; x", 3):
        assert classes(d.render_tile_card(text_tile(card={"visible": False, "border": border}))) == ["sbi-plain"]
    # On a real card the card's own border stands; `border` changes nothing.
    assert "sbi-border-top" not in classes(d.render_tile_card(text_tile(card={"border": "top"})))


def test_an_invisible_card_shows_its_title_as_a_small_heading():
    out = d.render_tile_card(text_tile(title="Filters", card={"visible": False}))
    assert [t.children for t in find(out, "sbi-plain-title")] == ["Filters"]
    hidden = d.render_tile_card(text_tile(title="Filters", card={"visible": False, "show_header": False}))
    assert not find(hidden, "sbi-plain-title")
    assert not find(d.render_tile_card(text_tile(card={"visible": False})), "sbi-plain-title")


def test_rows_of_invisible_cards_close_up_and_bordered_groups_join():
    plain = lambda **card: {"id": "x", "card": {"visible": False, **card}}  # noqa: E731
    assert d._row_spacing([{"id": "a"}]) == "mb-3"
    assert d._row_spacing([plain(), {"id": "b"}]) == "mb-3"            # a card in the row keeps the card gap
    assert d._row_spacing([plain(), plain()]) == "sbi-row-plain"
    assert d._row_spacing([plain(border="top")]) == "sbi-row-plain sbi-row-joined"
    assert d._row_spacing([plain(border="middle")]) == "sbi-row-plain sbi-row-joined"
    assert d._row_spacing([plain(border="bottom")]) == "sbi-row-plain"  # the group ends here
    assert d._row_spacing([plain(border="all")]) == "sbi-row-plain"


def test_a_stack_of_invisible_cards_shares_one_column():
    tiles = [text_tile(id=f"t{i}", position={"row": 1, "order": i, "width": 4, "stack": "filters"},
                       card={"visible": False, "border": b})
             for i, b in enumerate(("top", "middle", "bottom"))]
    rows = d.build_dashboard_grid({"layout": tiles})
    assert len(rows) == 1 and classes(rows[0]) == ["sbi-row-plain", "sbi-row-joined"]
    (col,) = rows[0].children
    assert classes(col) == ["sbi-stack"]
    assert [classes(c)[-1] for c in col.children] == ["sbi-border-top", "sbi-border-middle", "sbi-border-bottom"]


# --- run button position ---------------------------------------------------------------------
def test_run_button_sits_below_by_default():
    for controls in ({"run_button": True}, {"run_button": True, "run_position": "below"},
                     {"run_button": True, "run_position": "sideways"}):
        out = d.render_tile_card(text_tile(controls=controls))
        (button,) = run_buttons(out)
        assert classes(button) == ["me-1"] and not find(out, "sbi-inline-row")


def test_run_button_beside_the_control():
    for side in ("left", "right"):
        out = d.render_tile_card(text_tile(controls={"run_button": True, "run_position": side}))
        (row,) = find(out, "sbi-inline-row")
        order = ["button" if c in run_buttons(out) else "content" for c in row.children]
        assert order == (["button", "content"] if side == "left" else ["content", "button"])
        assert len(run_buttons(out)) == 1                     # not also in a row underneath
        (main,) = find(row, "sbi-inline-main")
        assert any(isinstance(getattr(c, "id", None), dict) and c.id.get("type") == "tile-content" for c in walk(main))
        assert "sbi-inline-row-end" not in classes(row)       # a one-line control: centred


def test_run_button_beside_a_multiline_box_sits_at_its_foot():
    tile = {"id": "msg", "block": {"type": "input_text", "config": {"input_id": "msg"}},
            "controls": {"run_button": True, "run_position": "right"}}
    (row,) = find(d.render_tile_card(tile), "sbi-inline-row")
    assert "sbi-inline-row-end" in classes(row)


def test_run_position_does_nothing_without_a_run_button():
    out = d.render_tile_card(text_tile(controls={"run_position": "right"}))   # inputs: no button by default
    assert not run_buttons(out) and not find(out, "sbi-inline-row")


def test_inline_run_button_keeps_the_download_button_below():
    tile = {"id": "r", "exec": {"type": "cache", "cache_id": "c"}, "block": {"type": "table", "config": {}},
            "controls": {"run_position": "left"}}
    out = d.render_tile_card(tile)
    (row,) = find(out, "sbi-inline-row")
    downloads = [c for c in walk(out) if isinstance(getattr(c, "id", None), dict)
                 and c.id.get("type") == "tile-artifact-download"]
    assert len(downloads) == 1 and downloads[0] not in list(walk(row))


def test_inline_run_button_works_on_an_invisible_card():
    out = d.render_tile_card(text_tile(card={"visible": False, "border": "all"},
                                       controls={"run_button": True, "run_position": "right"}))
    assert kind(out) == "Container" and len(find(out, "sbi-inline-row")) == 1


# --- input labels ----------------------------------------------------------------------------
def test_label_is_not_shown_unless_a_position_is_given():
    control = object()
    assert with_label(control, {"label": "Region"}) is control          # earlier schema versions: unchanged
    assert with_label(control, {"label_position": "left"}) is control   # nothing to show
    assert with_label(control, {"label": "Region", "label_position": "right"}) is control
    assert with_label(control, {"label": {"type": "param", "name": "x"}, "label_position": "left"}) is control


def test_label_on_the_left_shares_the_control_line():
    control = object()
    out = with_label(control, {"label": "**Region**", "label_position": "left"})
    assert classes(out) == ["sbi-input-inline"]
    label, holder = out.children
    assert kind(label) == "Markdown" and label.children == "**Region**" and "sbi-input-label" in classes(label)
    assert label.style is None
    assert classes(holder) == ["sbi-input-control"] and holder.children is control


def test_label_on_top_goes_above_the_control():
    control = object()
    out = with_label(control, {"label": "Region", "label_position": "top", "label_width": "9rem"})
    assert classes(out) == ["sbi-input-labelled"]
    assert out.children[1] is control and out.children[0].style is None   # width is for left labels


def test_label_width_must_be_a_plain_css_length():
    left = lambda width: with_label(object(), {"label": "x", "label_position": "left", "label_width": width})  # noqa: E731
    for ok in ("7rem", "120px", "30%", "12.5ch", "8em"):
        assert left(ok).children[0].style == {"width": ok}
    for bad in ("7rem; color: red", "calc(100% - 1px)", "wide", "", 120, None, "-3px"):
        assert left(bad).children[0].style is None


def test_every_input_block_shows_its_label():
    left = {"label": "Pick", "label_position": "left"}
    blocks = [
        InputSelectBlock({"input_id": "a", "options": ["x", "y"], **left}),
        InputSelectBlock({"input_id": "a", "options": ["x", "y"], "component": "radio", **left}),
        InputSelectBlock({"input_id": "a", "options": ["x", "y"], "component": "checklist", **left}),
        InputRangeBlock({"input_id": "b", "min": 0, "max": 9, **left}),
        InputRangeBlock({"input_id": "b", "component": "date", **left}),
        InputTextBlock({"input_id": "c", **left}),
        InputTextBlock({"input_id": "c", "multiline": False, **left}),
    ]
    for block in blocks:
        out = block.render()
        assert "sbi-input-inline" in classes(out), block.config
        assert out.children[0].children == "Pick"
    # A label lines up with the first line of a tall control, and the middle of a one-line one.
    tall = [("sbi-input-inline-top" in classes(b.render())) for b in blocks]
    assert tall == [False, True, True, False, False, True, False]


def test_input_blocks_without_a_label_position_render_the_bare_control():
    assert kind(InputSelectBlock({"input_id": "a", "options": ["x"], "label": "Pick"}).render()) == "Dropdown"
    assert kind(InputRangeBlock({"input_id": "b", "min": 0, "max": 9, "label": "Pick"}).render()) == "Slider"
    assert kind(InputTextBlock({"input_id": "c", "label": "Pick"}).render()) == "Textarea"
    assert kind(InputTextBlock({"input_id": "c", "multiline": False, "label": "Pick"}).render()) == "Input"


# --- the working badge does not move the content ------------------------------------------------
def test_working_badge_floats_over_the_card_instead_of_pushing_content_down():
    """keep_previous tiles show a working badge during every run. In the flow it made the card
    27 px taller each time; it is positioned over the card's corner instead. (The stale notice
    after a failed run stays in the flow: its text has to be readable.)"""
    css_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "stratabi", "assets", "module-cards.css")
    with open(css_path, encoding="utf-8") as fh:
        css = " ".join(fh.read().split())
    floating = css[css.index(".sbi-tile-badge > .sbi-building-badge {"):]
    floating = floating[:floating.index("}")]
    assert "position: absolute" in floating and "pointer-events: none" in floating
    container = css[css.index(".sbi-tile-badge { "):]
    assert "margin: 0;" in container[:container.index("}")]            # no space reserved for it
    assert ".sbi-plain { position: relative; }" in css                  # invisible cards anchor it too
    # The badge the renderer emits is the element those rules address.
    badge = d._badge("RUNNING", None, {"id": "t"})
    assert "sbi-building-badge" in classes(badge)
    stale = d._badge("FAILED", {"message": "Bedrock throttled"}, {"id": "t"})
    assert "sbi-building-badge" not in classes(stale) and "Bedrock throttled" in stale.children


# --- schema ------------------------------------------------------------------------------------
def _schema():
    with open(SCHEMA, encoding="utf-8") as fh:
        return json.load(fh)


def test_schema_declares_the_new_options():
    schema = _schema()
    defs = schema["$defs"]
    assert tuple(map(int, schema["x-schema-version"].split("."))) >= (1, 8, 0)
    assert any(line.startswith("1.8.0:") for line in schema["x-schema-changelog"])
    assert defs["card"]["properties"]["visible"] == {**defs["card"]["properties"]["visible"], "type": "boolean", "default": True}
    assert defs["card"]["properties"]["border"]["enum"] == ["none", "top", "middle", "bottom", "all"]
    assert defs["tile_controls"]["properties"]["run_position"]["enum"] == ["below", "left", "right"]
    for name in ("block_input_select", "block_input_range", "block_input_text"):
        props = defs[name]["properties"]["config"]["properties"]
        assert props["label_position"]["enum"] == ["left", "top"]
        assert "pattern" in props["label_width"]
    # Additive: nothing new is required.
    assert "visible" not in defs["card"].get("required", [])


def _dashboard(tiles):
    return {"name": "Layout", "layout": tiles}


def test_schema_accepts_the_new_options_and_rejects_bad_values():
    import pytest
    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft202012Validator(_schema())

    def tile(card=None, controls=None, **config):
        t = {"id": "q", "position": {"row": 1, "order": 1, "width": 4},
             "block": {"type": "input_text", "config": {"input_id": "q", **config}}}
        if card is not None:
            t["card"] = card
        if controls is not None:
            t["controls"] = controls
        return t

    good = [
        tile(),
        tile(card={"visible": False}),
        tile(card={"visible": False, "border": "top"}),
        tile(controls={"run_button": True, "run_position": "right"}),
        tile(label="**Ask**", label_position="left", label_width="7rem"),
        tile(label="Ask", label_position="top"),
    ]
    assert not list(validator.iter_errors(_dashboard(good[:1]))), "the baseline tile must be valid"
    for t in good:
        errors = [e.message for e in validator.iter_errors(_dashboard([t]))]
        assert not errors, (t, errors)

    bad = [
        tile(card={"visible": "no"}),
        tile(card={"visible": False, "border": "left"}),
        tile(controls={"run_position": "above"}),
        tile(label="Ask", label_position="right"),
        tile(label="Ask", label_position="left", label_width="7rem; color: red"),
    ]
    for t in bad:
        assert list(validator.iter_errors(_dashboard([t]))), t


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
