"""Markdown with basic HTML (markdown config.html = "basic", dashboard schema 1.14.0): the adversarial
suite. Each layer is attacked on its own (nh3 alone, the component builder alone) and together
(the block), so one layer failing is still caught by the other.

The browser half (script execution, network requests) is tests/test_markdown_html_browser.py.
"""
import json
import os
import random
import re
import sys
import time
import contextlib
import types
from collections import Counter
from html.parser import HTMLParser
from unittest.mock import MagicMock

import pytest

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]

pytest.importorskip("nh3")
pytest.importorskip("markdown_it")

try:  # the real Dash validates every prop; without it the suite runs against the test stand-ins
    import dash  # noqa: F401
except ImportError:  # pragma: no cover - depends on the environment
    import _stubs

    _stubs.install()

from stratabi.blocks import markdown_html as mh  # noqa: E402
from stratabi.blocks.markdown import MarkdownBlock  # noqa: E402

import markdown_html_fixtures as fx  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA = os.path.join(ROOT, "stratabi", "data", "schemas", "dashboard.schema.json")

ALLOWED_TYPES = set(mh._COMPONENTS.values()) | {"Div"}
ALLOWED_PROPS = {"children", "className", "href", "target", "rel", "title", "src", "alt", "colSpan",
                 "rowSpan", "span", "start", "open", "style"}
CONTAINER_CLASSES = {"stratabi-md", "stratabi-md-html"}
NOTHING_LEFT = "Nothing is left to show"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def props_of(component) -> dict:
    """Props of a real Dash component or of a test stand-in."""
    if hasattr(component, "to_plotly_json"):
        props = component.to_plotly_json()["props"]
    else:   # tests/_stubs.py keeps positional children outside kw
        props = dict(getattr(component, "kw", {}))
        props.setdefault("children", getattr(component, "children", None))
    return {k: v for k, v in props.items() if v is not None and not (k == "children" and v == [])}


def _stubbed(module: str) -> bool:
    """tests/_stubs.py stands a MagicMock in for numpy / pandas when they are not installed."""
    return isinstance(sys.modules.get(module), MagicMock)


@contextlib.contextmanager
def _without_stand_ins():
    """hypothesis seeds numpy when it sees it imported; a MagicMock standing in for numpy breaks that."""
    stand_ins = {k: v for k, v in sys.modules.items()
                 if k.split(".")[0] in ("numpy", "pandas") and isinstance(v, MagicMock)}
    for name in stand_ins:
        del sys.modules[name]
    try:
        yield
    finally:
        sys.modules.update(stand_ins)


def children_of(component) -> list:
    kids = props_of(component).get("children")
    if kids is None:
        return []
    return list(kids) if isinstance(kids, (list, tuple)) else [kids]


def walk(root):
    """Every node (component or string) under root, with its depth; no recursion."""
    stack = [(root, 0)]
    while stack:
        node, depth = stack.pop()
        yield node, depth
        if not isinstance(node, str):   # reversed, so nodes come out in document order
            stack.extend((child, depth + 1) for child in reversed(children_of(node)))


def render(source, **config):
    return MarkdownBlock(config={"html": "basic", "content": source, **config}).render()


def render_or_nothing(source):
    """The rendered tree, or None when the block refused it: nothing left once sanitized, or too
    many tags (both safe outcomes)."""
    try:
        return render(source)
    except ValueError as exc:
        assert NOTHING_LEFT in str(exc) or "tags" in str(exc), exc
        return None


_CAMEL_STYLE_PROPERTIES = {re.sub(r"-([a-z])", lambda m: m.group(1).upper(), p) for p in mh.STYLE_PROPERTIES}
_STYLE_NEVER = re.compile(r"url|expression|import|position|fixed|absolute|z-?index|transform|behavior|binding|"
                          r"javascript|[\\\"'`;:!*{}<>@]|(^|[\s(,])-[0-9.]")


def assert_style_safe(style, *, container=False):
    """An inline style that survived: a dict of allowlisted properties whose values pass the filter
    again unchanged, with nothing that positions, loads or escapes. The block container's own
    config.style is the author's and is not checked here."""
    if container:
        return
    assert isinstance(style, dict) and style, style
    for key, value in style.items():
        assert key in _CAMEL_STYLE_PROPERTIES, key
        assert isinstance(value, str) and not _STYLE_NEVER.search(value.lower()), (key, value)
    css = mh.style_text({re.sub(r"([A-Z])", lambda m: "-" + m.group(1).lower(), k): v for k, v in style.items()})
    assert mh.safe_style(css) == style, (css, style)


def assert_safe(root, *, container=True):
    """The invariants: only allowed components and props, classes from the vocabulary, links and
    images inside the URL policy, every link opened in a new tab without an opener."""
    if root is None:
        return
    for node, depth in walk(root):
        if isinstance(node, str):
            continue
        name = type(node).__name__
        assert name in ALLOWED_TYPES, f"component {name} is not allowed"
        props = props_of(node)
        assert set(props) <= ALLOWED_PROPS, f"{name} has props {set(props) - ALLOWED_PROPS}"
        assert not any(k.lower().startswith("on") or k in ("id", "name") for k in props)
        if "style" in props:
            assert_style_safe(props["style"], container=container and depth == 0)
        classes = set(str(props.get("className", "")).split())
        if container and depth == 0:
            assert name == "Div" and classes == CONTAINER_CLASSES
        else:
            assert classes <= mh.CLASSES, f"{name} has classes {classes - mh.CLASSES}"
        if "href" in props:
            assert name == "A"
            assert mh.safe_href(props["href"]) == props["href"]
            assert props["target"] == "_blank" and props["rel"] == "noopener noreferrer nofollow"
            assert re.match(r"^(https?://[^/]|mailto:.|/(?![/\\]))", props["href"], re.I), props["href"]
        if "src" in props:
            assert name == "Img"
            assert re.match(r"^data:image/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/]+=*$", props["src"], re.I)
        if name == "Img":
            assert "src" in props, "an image without a source is dropped"
        assert depth <= mh.MAX_DEPTH + 1


def assert_serializable(root):
    if root is not None and hasattr(root, "to_plotly_json"):
        json.dumps(root.to_plotly_json(), default=lambda o: o.to_plotly_json())


def hrefs_and_srcs(root):
    out = []
    for node, _ in walk(root):
        if not isinstance(node, str):
            props = props_of(node)
            out += [props[k] for k in ("href", "src") if k in props]
    return out


def text_of(root) -> str:
    return "".join(node for node, _ in walk(root) if isinstance(node, str)) if root is not None else ""


class _TagAudit(HTMLParser):
    """Every tag and attribute in a piece of HTML, as a browser's tokenizer would see them."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.attrs, self.comments = [], [], []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs += [(tag, k, v) for k, v in attrs]

    def handle_comment(self, data):
        self.comments.append(data)


def audit(markup: str) -> _TagAudit:
    parser = _TagAudit()
    parser.feed(markup)
    parser.close()
    return parser


def assert_sanitized_markup_safe(markup: str):
    """Layer 2 on its own: nh3's output holds only allowlisted tags, attributes and classes."""
    found = audit(markup)
    assert not found.comments
    for tag in found.tags:
        assert tag in mh.TAGS, f"<{tag}> survived the sanitizer"
    for tag, name, value in found.attrs:
        if name == "class":
            assert set((value or "").split()) <= mh.CLASSES, value
            continue
        assert name in mh.ATTRIBUTES.get(tag, ()), f"{tag}[{name}] survived the sanitizer"
        if name == "href":
            assert mh.safe_href(value) == value, value
        if name == "src":
            assert mh.safe_image_src(value) == value, value
        if name == "style":
            parsed = mh.parse_style(value)
            assert parsed and mh.style_text(parsed) == value, value


HOSTILE = fx.OWASP + fx.MUTATION + fx.CLOBBER + fx.CLASS_INJECTION


# ---------------------------------------------------------------------------
# what basic HTML is for
# ---------------------------------------------------------------------------
def test_default_and_none_render_exactly_as_before():
    for config in ({"content": "<b>x</b>"}, {"content": "<b>x</b>", "html": "none"},
                   {"content": "<b>x</b>", "dangerously_allow_html": True},
                   {"content": "<b>x</b>", "html": "(withheld)"}):   # knowledge screening withheld the value
        out = MarkdownBlock(config=config).render()
        assert type(out).__name__ == "Markdown"
        assert props_of(out).get("children") == "<b>x</b>"
        assert not props_of(out).get("dangerously_allow_html")


def test_layout_and_formatting_survive():
    source = (
        "## Notes\n\n"
        "<div class=\"md-cols-2\">\n<div>\n\n**Left** with a<br>break\n\n</div>\n"
        "<div class=\"md-callout-warn\">Watch <mark>this</mark> <span class=\"md-badge\">beta</span></div>\n</div>\n\n"
        "<details open><summary>More</summary><p class=\"md-muted md-right\">detail</p></details>\n\n"
        "| a | b | c |\n|:--|:-:|--:|\n| 1 | 2 | 3 |\n\n"
        "<ol start=\"3\"><li>three</li></ol>\n\n"
        "<table><tr><td colspan=\"2\" rowspan=\"999\">wide</td></tr></table>\n\n"
        "~~gone~~ <kbd>Ctrl</kbd> H<sub>2</sub>O x<sup>2</sup> <abbr title=\"Year to date\">YTD</abbr>\n\n"
        f"![logo]({fx.PNG}) [docs](https://example.com/docs) <a href=\"/dashboard/global/x\">here</a>"
    )
    root = render(source)
    assert_safe(root)
    assert_serializable(root)
    by_type = {}
    for node, _ in walk(root):
        if not isinstance(node, str):
            by_type.setdefault(type(node).__name__, []).append(props_of(node))
    assert {"H2", "Div", "Br", "Mark", "Span", "Details", "Summary", "Table", "Th", "Td", "Ol", "S", "Kbd",
            "Sub", "Sup", "Abbr", "Img", "A", "Strong"} <= set(by_type)
    classes = {p.get("className") for p in by_type["Div"] + by_type["Span"] + by_type["P"]}
    assert {"md-cols-2", "md-callout-warn", "md-badge", "md-muted md-right"} <= classes
    assert by_type["Details"][0]["open"] is True
    assert by_type["Ol"][0]["start"] == 3
    td = [p for p in by_type["Td"] if p.get("colSpan")][0]
    assert td["colSpan"] == 2 and "rowSpan" not in td          # 999 is out of range: dropped
    assert {p.get("className") for p in by_type["Th"]} == {"md-left", "md-center", "md-right"}   # alignment
    assert by_type["Abbr"][0]["title"] == "Year to date"
    assert by_type["Img"][0] == {"src": fx.PNG, "alt": "logo"}
    links = {p["href"]: p for p in by_type["A"]}
    assert set(links) == {"https://example.com/docs", "/dashboard/global/x"}
    assert all(p["target"] == "_blank" and p["rel"] == "noopener noreferrer nofollow" for p in links.values())


def test_good_links_and_images_survive():
    for url in fx.GOOD_LINKS:
        root = render(f"<a href=\"{url.replace('&', '&amp;')}\">x</a> [y]({url})")
        assert hrefs_and_srcs(root).count(url) == 2, url
    for uri in fx.GOOD_IMAGES:
        root = render(f"<img src=\"{uri}\" alt=\"i\"> ![m]({uri})")
        assert hrefs_and_srcs(root) == [uri, uri], uri[:30]


def test_lambda_and_s3_results_go_through_the_same_sanitizer():
    for result in ("<script>alert(1)</script><b>ok</b>",
                   {"content": "<b>ok</b><img src=x onerror=alert(1)>"},
                   {"markdown": "<b>ok</b><iframe src=https://xss.invalid></iframe>"},
                   {"text": "<b onclick=alert(1)>ok</b>"}):
        root = MarkdownBlock(config={"html": "basic", "content": "placeholder"}, result=result).render()
        assert_safe(root)
        assert [type(n).__name__ for n, _ in walk(root) if not isinstance(n, str)][1:] in (["B"], ["P", "B"])
        assert "ok" in text_of(root)


def test_unknown_values_fall_back_to_escaped_markdown():
    for value in ("Basic", "full", "raw", True, 1, None, ""):
        assert type(MarkdownBlock(config={"html": value, "content": "<b>x</b>"}).render()).__name__ == "Markdown"


# ---------------------------------------------------------------------------
# OWASP, mutation XSS, DOM clobbering, class injection: all three layers
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("source", HOSTILE, ids=[f"h{i}" for i in range(len(HOSTILE))])
def test_hostile_markup_renders_only_safe_components(source):
    root = render_or_nothing(source)
    assert_safe(root)
    assert_serializable(root)


@pytest.mark.parametrize("source", HOSTILE, ids=[f"h{i}" for i in range(len(HOSTILE))])
def test_sanitizer_alone_keeps_only_the_allowlist(source):
    assert_sanitized_markup_safe(mh.sanitize_html(source))
    assert_sanitized_markup_safe(mh.sanitize_html(mh.markdown_to_html(source)))


@pytest.mark.parametrize("source", HOSTILE, ids=[f"h{i}" for i in range(len(HOSTILE))])
def test_builder_alone_is_safe_on_unsanitized_markup(source):
    # The third layer must hold even if the sanitizer let everything through.
    for markup in (source, mh.markdown_to_html(source)):
        children = mh.build_components(markup)
        assert_safe(mh.html.Div(children=children, className="stratabi-md stratabi-md-html"))


@pytest.mark.parametrize("source", HOSTILE, ids=[f"h{i}" for i in range(len(HOSTILE))])
def test_sanitizing_is_stable(source):
    # mXSS shows up as output that changes when sanitized again.
    once = mh.sanitize_html(mh.markdown_to_html(source))
    assert mh.sanitize_html(once) == once


def test_no_script_or_handler_text_becomes_markup():
    # An outbound link to any https host is allowed (it loads nothing until clicked); a source is
    # only ever an inline image.
    for source in fx.OWASP + fx.MUTATION:
        root = render_or_nothing(source)
        for node, _ in walk(root) if root is not None else []:
            if isinstance(node, str):
                continue
            props = props_of(node)
            if "href" in props:
                assert not re.search(r"(?i)script|alert", props["href"]), props["href"]
            if "src" in props:
                assert props["src"].startswith("data:image/") and "xss" not in props["src"], props["src"]


def test_dom_clobbering_never_sets_id_or_name():
    for source in fx.CLOBBER:
        root = render_or_nothing(source)
        for node, _ in walk(root) if root is not None else []:
            if not isinstance(node, str):
                assert not {"id", "name"} & set(props_of(node))


def test_class_injection_keeps_only_the_vocabulary():
    seen = set()
    for source in fx.CLASS_INJECTION:
        root = render_or_nothing(source)
        assert_safe(root)
        for node, depth in walk(root) if root is not None else []:
            if not isinstance(node, str) and depth:
                seen |= set(str(props_of(node).get("className", "")).split())
    assert seen <= mh.CLASSES
    assert "md-cols-2" in seen and "md-callout-info" in seen


def test_markdown_code_fence_language_class_is_dropped():
    root = render("```python\nx < 1\n```")
    code = [n for n, _ in walk(root) if not isinstance(n, str) and type(n).__name__ == "Code"][0]
    assert "className" not in props_of(code) and props_of(code)["children"] == "x < 1\n"


# ---------------------------------------------------------------------------
# URLs: encoded, whitespace- and control-split
# ---------------------------------------------------------------------------
def _attr(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;") if "&#" not in value and "&colon;" not in value \
        and "&Tab;" not in value and "&NewLine;" not in value else value.replace('"', "&quot;")


@pytest.mark.parametrize("url", fx.BAD_URLS, ids=[f"u{i}" for i in range(len(fx.BAD_URLS))])
def test_bad_link_urls_never_survive(url):
    sources = [f"<a href=\"{_attr(url)}\">x</a>", f"<a href='{url}'>x</a>", f"<a href={url}>x</a>",
               f"[x]({url})", f"[x](<{url}>)", f"<{url}>", f"[x][r]\n\n[r]: {url}",
               f"<img src=\"{_attr(url)}\">", f"![x]({url})"]
    for source in sources:
        root = render_or_nothing(source)
        assert_safe(root)
        # An outbound https link may survive (allowed; Markdown percent-encodes what it cannot keep);
        # nothing with another scheme, and nothing that could break out of an attribute.
        for value in hrefs_and_srcs(root or ""):
            assert re.match(r"(?i)^(https?://[^/\\]|mailto:.|/(?![/\\])|data:image/(png|jpeg|gif|webp);base64,)", value)
            assert not re.search(r"(?i)javascript:|vbscript:|data:text|svg|[\s\"'<>`\\]", value), (source, value)


@pytest.mark.parametrize("url", fx.BAD_URLS)
def test_url_checks_refuse_bad_urls(url):
    assert mh.safe_href(url) is None
    assert mh.safe_image_src(url) is None


@pytest.mark.parametrize("uri", fx.BAD_IMAGES, ids=[f"i{i}" for i in range(len(fx.BAD_IMAGES))])
def test_bad_images_never_survive(uri):
    assert mh.safe_image_src(uri) is None
    for source in (f"<img src=\"{uri}\">", f"![x]({uri})", f"<img src=\"{fx.PNG}\" srcset=\"{uri} 2x\">"):
        root = render_or_nothing(source)
        assert_safe(root)
        assert uri not in hrefs_and_srcs(root or "")


def test_data_urls_are_images_only():
    for uri in fx.GOOD_IMAGES:
        assert mh.safe_href(uri) is None
        root = render_or_nothing(f"<a href=\"{uri}\">x</a>")
        assert hrefs_and_srcs(root) == []


def test_oversized_image_is_dropped():
    import base64

    def png(n):
        return "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * n).decode()

    fits = png(mh.MAX_IMAGE_CHARS * 3 // 4 - 64)
    assert len(fits) <= mh.MAX_IMAGE_CHARS and mh.safe_image_src(fits) == fits
    big = png(mh.MAX_IMAGE_CHARS * 3 // 4 + 64)
    assert mh.MAX_IMAGE_CHARS < len(big) < mh.MAX_SOURCE_CHARS - 100
    assert mh.safe_image_src(big) is None
    assert hrefs_and_srcs(render_or_nothing(f"<p>x</p><img src=\"{big}\">")) == []


# ---------------------------------------------------------------------------
# size and depth
# ---------------------------------------------------------------------------
def test_oversized_source_is_refused():
    with pytest.raises(ValueError, match="limited to"):
        render("x" * (mh.MAX_SOURCE_CHARS + 1))


def test_too_many_tags_is_refused():
    with pytest.raises(ValueError, match="tags"):
        render("<b>x</b>" * (mh.MAX_TAGS // 2 + 1))


@pytest.mark.parametrize("tag", ["div", "span", "blockquote", "table", "details", "b", "a"])
def test_deep_nesting_is_bounded(tag):
    started = time.perf_counter()
    root = render_or_nothing(fx.deep(mh.MAX_TAGS // 2 - 1, tag))
    assert time.perf_counter() - started < 10
    assert_safe(root)
    assert_serializable(root)
    assert max(d for _, d in walk(root)) <= mh.MAX_DEPTH + 2


def test_deep_markdown_nesting_is_bounded():
    for source in (">" * 50_000 + " x", "".join("  " * i + "- x\n" for i in range(400)),
                   "*" * 50_000 + "x" + "*" * 50_000, "[" * 50_000 + "x" + "]" * 50_000):
        started = time.perf_counter()
        root = render_or_nothing(source)
        assert time.perf_counter() - started < 10
        assert_safe(root)
        assert_serializable(root)


@pytest.mark.parametrize("unit", ["![", "[a][", "<a", "*a", "|a|\n|-|\n", "&#x6A;", "<!--", "`a"])
def test_pathological_markdown_at_the_size_limit_stays_fast(unit):
    source = unit * ((mh.MAX_SOURCE_CHARS - 10) // len(unit))
    started = time.perf_counter()
    try:
        root = render(source)
    except ValueError as exc:     # too many tags (or nothing left) is a clean refusal too
        assert "tags" in str(exc) or NOTHING_LEFT in str(exc), exc
        root = None
    assert time.perf_counter() - started < 15
    assert_safe(root)


def test_entities_and_whitespace_render_as_text():
    root = render("<p>&lt;script&gt;alert(1)&lt;/script&gt; &amp;amp; &#x3C;b&#x3E;</p>\n\n<pre>  a\n    b</pre>")
    assert "<script>alert(1)</script> &amp; <b>" in text_of(root)
    pre = [n for n, _ in walk(root) if not isinstance(n, str) and type(n).__name__ == "Pre"][0]
    assert props_of(pre)["children"] == "  a\n    b"
    table = render("<table>\n <tr>\n  <td>x</td>\n </tr>\n</table>")
    for node, _ in walk(table):
        if not isinstance(node, str) and type(node).__name__ in ("Table", "Tbody", "Tr"):
            assert not [c for c in children_of(node) if isinstance(c, str)]


def test_builder_unwraps_too_deep_and_drops_unknown_elements():
    children = mh.build_components("<div>" * 40 + "text" + "</div>" * 40 + "<blink>gone<b>too</b></blink><i>kept</i>")
    root = mh.html.Div(children=children)
    assert "text" in text_of(root) and "gone" not in text_of(root) and "kept" in text_of(root)
    assert max(d for _, d in walk(root)) <= mh.MAX_DEPTH + 2


def test_nothing_left_is_an_error_not_an_empty_tile():
    for source in ("<script>alert(1)</script>", "<style>p{}</style>", "<!-- only a comment -->", "<svg></svg>",
                   "<div><span></span></div><iframe>x</iframe>", "<img src=\"https://xss.invalid/a.png\">"):
        with pytest.raises(ValueError, match=NOTHING_LEFT):
            render(source)
    with pytest.raises(ValueError, match="must be text"):
        mh.render_basic_html(["a list"])


# ---------------------------------------------------------------------------
# property-based fuzzing
# ---------------------------------------------------------------------------
FRAGMENTS = [
    "<", ">", "</", "/>", "\"", "'", "`", "=", "!", "-", "--", "&", "#", ";", ":", "(", ")", "[", "]",
    "*", "_", "|", "\\", " ", "\t", "\n", "\r", "\x00", "\x0b", "\u2028", "\u200b", "\ufeff", "x", "1",
    "script", "img", "svg", "math", "style", "template", "noscript", "iframe", "a", "div", "span", "p",
    "table", "td", "details", "mglyph", "mtext", "textarea", "title", "xmp", "plaintext", "select",
    "href", "src", "srcset", "on", "onerror", "onload", "id", "name", "class", "style", "data-x",
    "javascript", "vbscript", "data", "image/png", "image/svg+xml", "base64,", "http", "https", "//",
    "md-badge", "md-cols-2", "btn", "alert(1)", "&#x6A;", "&#106;", "&colon;", "&Tab;", "&lt;", "&gt;",
    "<!--", "-->", "<![CDATA[", "]]>", "<?", "?>", "<p>", "</p>", "<div class=md-callout-info>", "</div>",
    "<a href=", "<img src=", "<b>", "</b>", "](", "![", "```", "\n\n", fx.PNG,
    " style=\"", "color:", "var(--bs-primary)", "position:fixed", "url(", "-9px", "!important", "expression(",
    "z-index:9", "md-badge-ok", "<span class=md-badge-bad>", "|:--|", "| a | b |\n|---|---|\n",
]


def _fuzz_one(source: str):
    try:
        root = render(source)
    except ValueError as exc:
        assert any(s in str(exc) for s in (NOTHING_LEFT, "limited to", "tags", "has no content")), exc
        root = None
    assert_safe(root)
    assert_serializable(root)
    once = mh.sanitize_html(mh.markdown_to_html(source))
    assert_sanitized_markup_safe(once)
    assert mh.sanitize_html(once) == once


def test_seeded_random_fuzz():
    # Runs everywhere, with or without hypothesis.
    rng = random.Random(20261130)
    for _ in range(400):
        _fuzz_one("".join(rng.choice(FRAGMENTS) for _ in range(rng.randint(1, 60))))


def test_seeded_random_url_fuzz():
    rng = random.Random(1130)
    alphabet = ["j", "a", "v", "s", "c", "r", "i", "p", "t", ":", "/", "\\", "\t", "\n", " ", "\x00", "%",
                "&", "#", ";", "h", "p", "s", "d", "m", "l", "o", "\u200b", "x", ".", "?", "=", "@"]
    for _ in range(3000):
        value = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 24)))
        _check_url_invariant(value)


def _check_url_invariant(value):
    out = mh.safe_href(value)
    if out is not None:
        assert out == value
        assert re.match(r"^(?i:https?://[^/\\]|mailto:.)|^/(?![/\\])", value), value
        assert not re.search(r"[\x00-\x20\x7f-\x9f\\\u2028\u2029\u200b\ufeff]", value)
    assert mh.safe_image_src(value) in (None, value)


try:
    from hypothesis import HealthCheck, given, settings
    from hypothesis import strategies as st
except ImportError:  # pragma: no cover
    given = None

if given is not None:
    @settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(st.lists(st.sampled_from(FRAGMENTS), max_size=80).map("".join))
    def _property_fragments(source):
        _fuzz_one(source)

    @settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(st.text(max_size=300))
    def _property_any_text(source):
        _fuzz_one(source)

    @settings(max_examples=500, deadline=None)
    @given(st.text(max_size=60))
    def _property_urls(value):
        _check_url_invariant(value)
        for source in (f"<a href=\"{value}\">x</a>", f"[x]({value})", f"<img src=\"{value}\">"):
            root = render_or_nothing(source) if source.strip() else None
            assert_safe(root)

    def test_property_fragments():
        with _without_stand_ins():
            _property_fragments()

    def test_property_any_text():
        with _without_stand_ins():
            _property_any_text()

    def test_property_urls():
        with _without_stand_ins():
            _property_urls()
else:  # pragma: no cover
    def test_property_based_fuzzing_needs_hypothesis():
        pytest.skip("hypothesis is not installed; the seeded random fuzz above still ran")


# ---------------------------------------------------------------------------
# templates: data cannot add markup
# ---------------------------------------------------------------------------
@pytest.fixture
def plain_binder(monkeypatch):
    """_row_values imports core.binder (numpy) for native(); the dict path needs only identity."""
    fake = types.ModuleType("stratabi.core.binder")
    fake.native = lambda v: v
    monkeypatch.setitem(sys.modules, "stratabi.core.binder", fake)


def test_template_values_are_escaped(plain_binder):
    root = MarkdownBlock(config={"html": "basic", "template": fx.TEMPLATE}, result=dict(fx.TEMPLATE_DATA)).render()
    assert_safe(root)
    text = text_of(root)
    for key in ("img", "script", "close"):
        assert fx.TEMPLATE_DATA[key] in text          # shown as text, exactly
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text   # already-escaped data stays as it was
    assert "1,234.5" in text and "—" in text
    types_ = [type(n).__name__ for n, _ in walk(root) if not isinstance(n, str)]
    assert "Img" not in types_ and types_.count("Span") == 2 and types_.count("Abbr") == 2
    titles = sorted(props_of(n).get("title") for n, _ in walk(root)
                    if not isinstance(n, str) and type(n).__name__ == "Abbr")
    assert titles == sorted([fx.TEMPLATE_DATA["quote"], fx.TEMPLATE_DATA["squote"]])
    for node, _ in walk(root):
        if not isinstance(node, str) and type(node).__name__ == "A":
            assert "href" not in props_of(node)       # javascript: from data is refused
    spans = [props_of(n) for n, _ in walk(root) if not isinstance(n, str) and type(n).__name__ == "Span"]
    assert [s.get("className") for s in spans].count("md-badge") == 1   # the author's, not the data's


def test_template_without_basic_html_is_unchanged(plain_binder):
    out = MarkdownBlock(config={"template": "{v} {n:,}"}, result={"v": "<b>x</b>", "n": 1234}).render()
    assert props_of(out)["children"] == "<b>x</b> 1,234"      # dcc.Markdown escapes it in the browser


def test_template_dataframe_values_are_escaped():
    pd = pytest.importorskip("pandas")
    pytest.importorskip("numpy")
    if _stubbed("pandas") or _stubbed("numpy"):
        pytest.skip("pandas / numpy are test stand-ins here")
    df = pd.DataFrame({"name": ["<img src=x onerror=alert(1)>"], "n": [5]})
    root = MarkdownBlock(config={"html": "basic", "template": "<span class=\"md-badge\">{name}</span> {n} of {_rows}"},
                         result=df).render()
    assert_safe(root)
    assert "<img src=x onerror=alert(1)> 5 of 1" in text_of(root)
    assert "Img" not in [type(n).__name__ for n, _ in walk(root) if not isinstance(n, str)]


@pytest.mark.parametrize("value", fx.OWASP[:40] + fx.MUTATION[:20])
def test_template_hostile_values(plain_binder, value):
    root = MarkdownBlock(config={"html": "basic", "template": "<div class=\"md-callout-bad\">{v}</div> <abbr title=\"{v}\">a</abbr>"},
                         result={"v": value}).render()
    assert_safe(root)
    kinds = Counter(type(n).__name__ for n, _ in walk(root) if not isinstance(n, str))
    assert kinds["Div"] == 2 and kinds["Abbr"] == 1 and set(kinds) <= {"Div", "Abbr", "P"}, kinds
    assert value.replace("\x00", "\ufffd") in text_of(root)
    abbr = [n for n, _ in walk(root) if not isinstance(n, str) and type(n).__name__ == "Abbr"][0]
    assert props_of(abbr)["title"].replace("\ufffd", "\x00") in (value, value.replace("\x00", "\ufffd"))


# ---------------------------------------------------------------------------
# schema
# ---------------------------------------------------------------------------
def test_schema_1_14_has_markdown_html():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.load(open(SCHEMA, encoding="utf-8"))
    assert tuple(map(int, schema["x-schema-version"].split("."))) >= (1, 14, 0)
    config = schema["$defs"]["block_markdown"]["properties"]["config"]["properties"]
    assert config["html"]["enum"] == ["none", "basic"] and config["html"]["default"] == "none"
    assert config["dangerously_allow_html"]["deprecated"] is True
    for cls in mh.CLASSES:
        assert cls in config["html"]["description"]
    v = jsonschema.Draft202012Validator(schema)

    def doc(cfg):
        return {"name": "D", "layout": [{"id": "n", "title": "N", "position": {"row": 0, "order": 0, "width": 6},
                                         "block": {"type": "markdown", "config": cfg}}]}

    assert not list(v.iter_errors(doc({"content": "x", "html": "basic"})))
    assert not list(v.iter_errors(doc({"content": "x", "html": "none"})))
    assert not list(v.iter_errors(doc({"content": "x", "dangerously_allow_html": True})))   # still accepted
    assert list(v.iter_errors(doc({"content": "x", "html": "full"})))
    assert list(v.iter_errors(doc({"content": "x", "html": True})))
