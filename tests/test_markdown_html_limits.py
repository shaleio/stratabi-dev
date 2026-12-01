"""Markdown basic HTML: what a single block may cost the server (security probe 2026-12-01, P-4).

199,990 characters of "![" (under the 200,000-character limit) took 11.5 s of CPU on a sandbox task, and
any signed-in person can send such a tile in a forged grid callback. markdown-it-py is linear, but some
characters cost far more than others, and some content is read in full only to be refused for its tags.
The block now weighs the costly inline characters after reading the blocks and before reading their
inlines, and counts lines and table cells before parsing at all. The time bounds below are generous for
a workstation (the hostile cases take milliseconds; a sandbox task is ~3.5 times slower than a
workstation); what they guard is the 11.5 s, not a benchmark.
"""
import os
import sys
import time

import pytest

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]

pytest.importorskip("nh3")
pytest.importorskip("markdown_it")

from test_markdown_html import assert_safe, mh, render, text_of  # noqa: E402

N = mh.MAX_SOURCE_CHARS - 10


@pytest.mark.parametrize("unit", ["![", "[", "[a](", "[a][", "![a](b", "*a", "_a", "~~a", "&#", "\\[",
                                  "<http://a>", "<a@b.c>"])   # autolinks: the probe's retest, P-4b
def test_costly_inline_text_is_refused_before_it_is_read(unit):
    started = time.perf_counter()
    with pytest.raises(ValueError, match="too many links, images, emphasis marks or tags"):
        render(unit * (N // len(unit)))
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize("source", [
    "- a\n" * (N // 4), "1. a\n" * (N // 5), "# a\n" * (N // 4), "a\n---\n" * (N // 6), "a\n\n" * (N // 3),
    "    x\n" * (N // 6), "<div>\n\n" * (N // 7), "| a | b |\n|---|---|\n" + "| x | y |\n" * (N // 10),
    "|" + "a|" * (N // 4) + "\n|" + "-|" * (N // 4),
])
def test_too_many_blocks_are_refused_before_parsing(source):
    started = time.perf_counter()
    with pytest.raises(ValueError, match="at most 10,000 tags"):
        render(source[:N])
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize("unit", ["![", "[a][", "<a ", "*a", "`a", "&amp;", "&#x6A;", "<!--", "|a|\n|-|\n"])
def test_nothing_at_the_size_limit_costs_more_than_a_second_here(unit):
    started = time.perf_counter()
    try:
        assert_safe(render(unit * (N // len(unit))))
    except ValueError as exc:
        assert "tags" in str(exc) or "Nothing is left" in str(exc), exc
    assert time.perf_counter() - started < 1.5


def test_real_content_is_not_refused():
    link = "[link](https://a.example/p)"
    sources = {
        "prose": (f"Some words and a {link} here. " * 400 + "\n\n") * 9,               # 3,600 links
        "links": f"{link} " * 4_000,                                                   # one paragraph
        "autolinks": "See <https://a.example/p> and <ops@a.example>. " * 1_000,         # 2,000 autolinks
        "json": "```json\n" + '{"a": [1, 2, {"b": [3]}], "c_d": "x*y"},\n' * 4_700 + "```",
        "table": "| Release | State | By |\n|:--|:--|:--|\n" + (
            '| `rel-20261130T012715Z-40f08d39` | <span class="md-badge-ok">PUBLISHED</span> | '
            f"`alex_shaleio_com` {link} |\n") * 400,                                   # under the tag limit
    }
    for name, source in sources.items():
        assert len(source) < mh.MAX_SOURCE_CHARS, name
        assert text_of(render(source)), name


def test_lines_inside_fenced_code_are_not_counted():
    fenced = "```\n" + "x\n" * 30_000 + "```\n"
    assert mh._lines_outside_fences(fenced) == 0
    assert mh._lines_outside_fences("~~~~ text\n```\nnot a close\n~~~~\nafter\n\n  \n") == 1
    assert mh._lines_outside_fences("a\n```\nnever closed\nb\n") == 1
    assert mh._lines_outside_fences("a\n\n- b\n   ```\nc\n   ```\nd") == 3
    assert "x" in text_of(render(fenced[:N] + "\n```"))
