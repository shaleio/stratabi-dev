"""Page, dashboard and app-tab changes hide their in-between moment with CSS only: a new dashboard
or app page fades its grid in, and interim tile messages stay invisible while they are brief.
Run with pytest or `python tests/test_page_fade.py`."""
import os
import re
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import pytest  # noqa: E402

import stratabi.pages.dashboard as d  # noqa: E402

CSS = os.path.join(os.path.dirname(os.path.dirname(__file__)), "stratabi", "assets", "module-cards.css")


def classes(comp):
    return (getattr(comp, "className", "") or "").split()


def tile(**extra):
    t = {"id": "t", "exec": {"type": "athena"}, "block": {"type": "markdown", "config": {"content": "x"}}}
    t.update(extra)
    return t


def test_the_grid_is_keyed_by_what_it_shows():
    a = {"_dashboard_key": "k1", "name": "A", "layout": [tile(id="x"), tile(id="y")]}
    grid = d.render_dashboard_grid(a)
    assert classes(grid) == ["sbi-grid"] and grid.id.startswith("sbi-grid-")
    assert d.render_dashboard_grid(dict(a)).id == grid.id                                       # same content: kept
    assert d.render_dashboard_grid({**a, "layout": [tile(id="x")]}).id != grid.id               # another page
    assert d.render_dashboard_grid({**a, "_dashboard_key": "k2"}).id != grid.id                 # another dashboard
    assert "." not in grid.id and len(grid.id) == len("sbi-grid-") + 12                        # a safe Dash id
    assert d._grid_key({"layout": "not a list"}).startswith("sbi-grid-")                       # tolerant


def test_interim_tile_messages_are_marked_transient():
    content, _ = d._update_tile_impl(None, None, None, None, None, None, None, None, None, {"tile_id": "t"}, None)
    assert "sbi-transient" in classes(content)
    content, _ = d._update_tile_impl({"layout": []}, None, None, None, None, None, None, None, None, {"tile_id": "gone"}, None)
    assert "sbi-transient" in classes(content) and "text-danger" in classes(content)


def test_the_css_is_a_fade_only_with_reduced_motion_respected():
    css = open(CSS, encoding="utf-8").read()
    assert re.search(r"@keyframes sbi-fade-in \{ from \{ opacity: 0; \} to \{ opacity: 1; \} \}", css)
    assert re.search(r"\.sbi-grid, #_pages_content > \* \{ animation: sbi-fade-in \.2s", css)
    assert re.search(r"\.sbi-transient \{ animation: sbi-fade-in \.2s ease-out \.6s backwards; \}", css)
    reduced = css[css.index("@media (prefers-reduced-motion: reduce) {\n  .sbi-grid"):]
    assert "animation: none" in reduced and ".sbi-transient { animation: sbi-fade-in 0s" in reduced


def test_tile_content_slides_in_once_and_placeholders_never_do():
    css = open(CSS, encoding="utf-8").read()
    # Compositor-only (opacity, transform), ending at no transform so nothing is left on the element.
    assert re.search(r"@keyframes sbi-tile-in \{ from \{ opacity: 0; transform: translateX\(14px\); \} "
                     r"to \{ opacity: 1; transform: none; \} \}", css)
    rule = re.search(r"\[id\*='\"tile-content\"'\] > ([^{]+)\{\s*animation: sbi-tile-in ([^;]+);", css)
    assert rule, "the tile content rule"
    for spared in (".sbi-building", ".stratabi-placeholder", ".sbi-transient"):
        assert f":not({spared})" in rule.group(1)
    assert rule.group(2).endswith("backwards") and "infinite" not in rule.group(2)
    reduced = css[css.index("@keyframes sbi-tile-in"):]
    assert re.search(r"@media \(prefers-reduced-motion: reduce\) \{\s*\[id\*='\"tile-content\"'\] > \* \{ animation: none; \}", reduced)


def test_no_animation_goes_on_filling_after_it_ends():
    """A dropdown in one tile opened underneath the tiles after it (2026-11-28). The tile-in animation
    filled `both`: an animation of opacity or transform that still applies after it ends keeps its
    element a stacking context, so the dropdown's list (z-index 500 inside that tile) was painted under
    every later tile. Seen and fixed in a browser with Dash's own dropdown; this keeps it fixed."""
    css = re.sub(r"/\*.*?\*/", "", open(CSS, encoding="utf-8").read(), flags=re.S)
    declarations = re.findall(r"animation:\s*([^;}]+)", css)
    assert len(declarations) >= 6
    for value in declarations:
        words = value.split()
        assert "both" not in words and "forwards" not in words, value
    # Each one ends where the element naturally is, so nothing has to be held after the end.
    assert re.search(r"@keyframes sbi-fade-in \{ from \{ opacity: 0; \} to \{ opacity: 1; \} \}", css)
    assert "to { opacity: 1; transform: none; }" in css


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
