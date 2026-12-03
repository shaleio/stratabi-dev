"""tile.card.badge (dashboard schema 1.13.0): a short pill in a tile's header — e.g. that the tile is
slow to load — with the reason on hover. Absent or malformed: nothing changes.
Run with pytest or `python tests/test_card_badge.py`."""
import json
import os
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import pytest  # noqa: E402

import stratabi.pages.dashboard as d  # noqa: E402

SCHEMA = os.path.join(os.path.dirname(os.path.dirname(__file__)), "stratabi", "data", "schemas", "dashboard.schema.json")


def walk(comp):
    if comp is None or isinstance(comp, (str, int, float)):
        return
    if isinstance(comp, (list, tuple)):
        for c in comp:
            yield from walk(c)
        return
    yield comp
    yield from walk(getattr(comp, "children", None))


def badges(tree):
    return [c for c in walk(tree) if "sbi-card-badge" in (getattr(c, "className", "") or "").split()]


def tile(card=None, **extra):
    t = {"id": "t", "title": "Fleet EGT", "exec": {"type": "athena"}, "block": {"type": "markdown", "config": {"content": "x"}}}
    if card is not None:
        t["card"] = card
    t.update(extra)
    return t


def test_badge_sits_in_the_header_with_the_reason_on_hover():
    out = d.render_tile_card(tile({"badge": {"text": "Slow · ~20 s", "detail": "Scans 40 GB per run"}}))
    (b,) = badges(out)
    assert b.children == "Slow · ~20 s" and b.title == "Scans 40 GB per run"
    assert "text-bg-warning" in b.className                      # warning by default
    header = next(c for c in walk(out) if type(c).__name__ == "CardHeader")
    assert b in list(walk(header)) and "sbi-card-header-badged" in header.className
    assert header.children[0].children == "Fleet EGT"


def test_levels_and_malformed_badges():
    (b,) = badges(d.render_tile_card(tile({"badge": {"text": "Cached daily", "level": "info"}})))
    assert "text-bg-info" in b.className
    (b,) = badges(d.render_tile_card(tile({"badge": {"text": "x", "level": "purple"}})))
    assert "text-bg-warning" in b.className                      # unknown level: the default
    for bad in ({}, {"text": ""}, {"text": "  "}, "Slow", ["Slow"], {"level": "danger"}):
        assert not badges(d.render_tile_card(tile({"badge": bad})))
    # No badge: the header is exactly what it was.
    header = next(c for c in walk(d.render_tile_card(tile())) if type(c).__name__ == "CardHeader")
    assert header.children == "Fleet EGT"


def test_badge_without_a_header_or_card_still_shows():
    no_header = d.render_tile_card(tile({"show_header": False, "badge": {"text": "Slow"}}))
    assert len(badges(no_header)) == 1
    plain = d.render_tile_card(tile({"visible": False, "badge": {"text": "Slow"}}))
    assert len(badges(plain)) == 1


def test_schema_1_13_accepts_badges_and_refuses_unknown_fields():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.load(open(SCHEMA, encoding="utf-8"))
    assert tuple(map(int, schema["x-schema-version"].split("."))) >= (1, 13, 0)   # 1.13.0 added badges
    v = jsonschema.Draft202012Validator(schema)
    doc = {"name": "D", "layout": [{"id": "k", "title": "K", "position": {"row": 0, "order": 0, "width": 6},
                                    "card": {"badge": {"text": "Slow · ~20 s", "level": "warning", "detail": "why"}},
                                    "block": {"type": "markdown", "config": {"content": "x"}}}]}
    assert not list(v.iter_errors(doc))
    doc["layout"][0]["card"]["badge"]["colour"] = "red"
    assert list(v.iter_errors(doc))
    doc["layout"][0]["card"]["badge"] = {"text": "x" * 41}
    assert list(v.iter_errors(doc))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
