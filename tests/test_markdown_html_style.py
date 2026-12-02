"""Markdown basic HTML: tables, status pills and inline style (2026-12-01).

Inline style is kept only as declarations of STYLE_PROPERTIES whose values pass the filter, and
reaches the browser as a Dash style dict. It is safe because nothing it allows can position an
element or load anything, and the container clips its own painting; both are checked here. The
general invariants (assert_safe, the fuzzers) live in test_markdown_html.py and cover style too.
"""
import json
import os
import re
import sys

import pytest

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]

pytest.importorskip("nh3")
pytest.importorskip("markdown_it")

from test_markdown_html import ROOT, assert_safe, mh, props_of, render, text_of, walk  # noqa: E402
from stratabi.blocks.markdown import MarkdownBlock  # noqa: E402

CSS = os.path.join(ROOT, "stratabi", "assets", "markdown-html.css")
SCHEMA = os.path.join(ROOT, "stratabi", "data", "schemas", "dashboard.schema.json")


def _nodes(root):
    return [n for n, _ in walk(root) if not isinstance(n, str)]


@pytest.mark.parametrize("css, expected", [
    ("color: var(--bs-success); font-weight: 600", {"color": "var(--bs-success)", "fontWeight": "600"}),
    ("background-color:#1F2A3A;padding:2px 8px;border-radius:999px",
     {"backgroundColor": "#1f2a3a", "padding": "2px 8px", "borderRadius": "999px"}),
    ("background-color: rgba(47, 170, 134, 0.2)", {"backgroundColor": "rgba(47, 170, 134, 0.2)"}),
    ("border-bottom: 1px solid var(--bs-border-color); text-align: right",
     {"borderBottom": "1px solid var(--bs-border-color)", "textAlign": "right"}),
    ("opacity: .5; white-space: nowrap; display: inline-block",
     {"opacity": ".5", "whiteSpace": "nowrap", "display": "inline-block"}),
    ("font-size: 1.1em; font-variant-numeric: tabular-nums",
     {"fontSize": "1.1em", "fontVariantNumeric": "tabular-nums"}),
    # one refused declaration is dropped on its own; the others stay
    ("position: fixed; top: 0; left: 0; width: 100%; color: red", {"width": "100%", "color": "red"}),
    # an attempt to close the rule: the brace never survives, only the declaration before it
    ("color: red; } body { color: blue", {"color": "red"}),
    # a no-break space is whitespace: normalised to one plain space
    ("color: red", {"color": "red"}),
])
def test_inline_style_keeps_allowed_declarations(css, expected):
    assert mh.safe_style(css) == expected


@pytest.mark.parametrize("css", [
    "background: url(https://xss.invalid/bg.png)", "background-color: url(x)", "color: red !important",
    "margin-top: -500px", "margin: 0 -1px", "width: 5000px", "font-size: 200px", "font-size: 2",
    "width: calc(100% - 2px)", "color: var(--evil)", "color: var(--bs-primary, url(x))",
    "color: expression(alert(1))", "color: \\72 ed", "color: re/**/d", "color: 'red'", 'color: "red"',
    "z-index: 9999", "transform: scale(9)", "position: absolute", "inset: 0", "float: left",
    "behavior: url(x.htc)", "-moz-binding: url(x)", "content: 'x'", "cursor: url(x), auto",
    'background-image: image-set("x.png" 1x)', "color: attr(title)", "width: 100vw", "height: 100vh",
    "} body { color: blue", "@import url(x)", "color: #12345",
    "color: red​", "", "   ", "color", ";;;", None, 7, "x" * 2000,
])
def test_inline_style_refuses_everything_else(css):
    assert mh.safe_style(css) is None


def test_inline_style_in_table_cells_and_spans_renders_as_a_style_dict():
    root = render('<table><tr><td style="color: var(--bs-danger); position: absolute">late</td>'
                  '<td><span style="background-color:#123;padding:1px 6px;border-radius:9px">ok</span></td>'
                  '</tr></table>')
    assert_safe(root)
    styles = [props_of(n)["style"] for n in _nodes(root) if "style" in props_of(n)]
    assert {"color": "var(--bs-danger)"} in styles
    assert {"backgroundColor": "#123", "padding": "1px 6px", "borderRadius": "9px"} in styles


def test_a_style_with_nothing_allowed_leaves_the_element_without_one():
    root = render('<p style="position:fixed;z-index:9;background:url(x)">text</p>')
    assert_safe(root)
    assert not any("style" in props_of(n) for n in _nodes(root)[1:])
    assert "text" in text_of(root)


def test_sanitized_style_is_stable():
    once = mh.sanitize_html(mh.markdown_to_html('<span style="COLOR:  Red ;; padding:1px 2px; z-index:3">x</span>'))
    assert 'style="color: red; padding: 1px 2px"' in once
    assert mh.sanitize_html(once) == once


def test_pills_inside_a_markdown_table():
    source = ("| Release | State |\n|:--|:-:|\n"
              '| r7 | <span class="md-badge-ok">PUBLISHED</span> |\n'
              '| r6 | <span class="md-badge md-badge-muted">RETIRED</span> |')
    root = render(source)
    assert_safe(root)
    cells = [(type(n).__name__, props_of(n).get("className")) for n in _nodes(root)]
    assert ("Span", "md-badge-ok") in cells and ("Span", "md-badge md-badge-muted") in cells
    assert ("Td", "md-left") in cells and ("Td", "md-center") in cells and ("Th", "md-left") in cells
    assert "PUBLISHED" in text_of(root) and "RETIRED" in text_of(root)


def test_every_new_class_is_in_the_vocabulary_and_the_stylesheet():
    css = open(CSS, encoding="utf-8").read()
    for name in ("md-badge", "md-badge-info", "md-badge-ok", "md-badge-warn", "md-badge-bad", "md-badge-muted",
                 "md-left", "md-nowrap"):
        assert name in mh.CLASSES and f".{name}" in css, name


def test_the_container_clips_what_inline_style_could_paint_outside_it():
    css = open(CSS, encoding="utf-8").read()
    assert re.search(r"\.stratabi-md-html\s*\{[^}]*contain:\s*paint", css)
    never = {"position", "z-index", "top", "right", "bottom", "left", "inset", "transform", "float", "content",
             "background", "background-image", "cursor", "filter", "clip-path", "mask", "pointer-events"}
    assert not (never & mh.STYLE_PROPERTIES)


def test_config_style_goes_on_the_container_in_both_modes():
    for html_mode, kind in (("basic", "Div"), ("none", "Markdown")):
        out = MarkdownBlock(config={"content": "| a | b |\n|---|---|\n| 1 | 2 |", "html": html_mode,
                                    "style": {"fontSize": "0.9rem", "maxHeight": "300px"}}).render()
        assert type(out).__name__ == kind
        assert props_of(out)["style"] == {"fontSize": "0.9rem", "maxHeight": "300px"}
    out = MarkdownBlock(config={"content": "x", "html": "basic", "style": "color: red"}).render()   # not a dict
    assert "style" not in props_of(out)


def test_schema_has_markdown_style_and_the_new_classes():
    schema = json.load(open(SCHEMA, encoding="utf-8"))
    config = schema["$defs"]["block_markdown"]["properties"]["config"]["properties"]
    assert config["style"]["$ref"] == "#/$defs/style_object"
    for name in ("md-badge-ok", "md-badge-muted", "md-left", "md-nowrap", "inline style"):
        assert name in config["html"]["description"], name


def test_muted_colours_hold_in_every_theme():
    # Guildmaster's --bs-secondary-rgb is a dark surface colour and it sets no --bs-secondary-color:
    # a muted pill tinted with the first vanished on its dark cards (sandbox 1, 2026-12-01).
    main = open(os.path.join(ROOT, "stratabi", "assets", "main.css"), encoding="utf-8").read()
    md = open(CSS, encoding="utf-8").read()
    assert "rgba(var(--bs-secondary-rgb)" not in md
    assert "--bs-emphasis-color-rgb" in md
    for css in (md, main[main.index(".stratabi-md table"):]):
        assert "var(--bs-secondary-color)" not in css   # always with a fallback
