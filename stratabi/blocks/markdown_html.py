"""Markdown with basic HTML: markdown config.html = "basic" (dashboard schema 1.14.0).

Three independent layers, all on the server:

  1. markdown-it-py turns the Markdown (CommonMark, tables, ~~strikethrough~~) into HTML.
  2. nh3 (the ammonia sanitizer) keeps only the allowlist below.
  3. The sanitized HTML is parsed again and built into Dash html.* components. Nothing reaches the
     browser as markup (no innerHTML, no dangerously_allow_html). The builder checks every tag,
     attribute, class and URL again on its own, and drops anything it does not know.

Nothing in the result executes. Layout and colour come only from the class vocabulary
(assets/markdown-html.css). Images only as data: PNG, JPEG, GIF or WebP; links only to http, https,
mailto and same-site paths, opened in a new tab.

Artifact references (an s3:// image) are not supported: a block renders without the viewer's
dashboard context, and serving an image the content names from S3 would be a new server-side read
that nothing authorizes for the viewer. Use a data: URI, or an image block.
"""
from __future__ import annotations

import base64
import binascii
import re
import threading
import unicodedata
from html.parser import HTMLParser

from dash import html

# Bounds. markdown-it is linear but costs up to ~15 microseconds a character on hostile input;
# nh3's cost grows with nesting depth, so the tags handed to it are counted first.
MAX_SOURCE_CHARS = 200_000
MAX_TAGS = 10_000
MAX_DEPTH = 32            # elements nested deeper are unwrapped: their text stays, the element goes
MAX_IMAGE_CHARS = 150_000  # one data: image URI (about 110 KB of image)
MAX_URL_CHARS = 2_048

# The class vocabulary: the only classes that survive.
CLASSES = frozenset({
    "md-cols-2", "md-cols-3",
    "md-callout-info", "md-callout-warn", "md-callout-ok", "md-callout-bad",
    "md-badge", "md-muted", "md-center", "md-right", "md-accent",
})

# Allowed tag -> the Dash html component that draws it.
_COMPONENTS = {
    "p": "P", "br": "Br", "hr": "Hr",
    "h1": "H1", "h2": "H2", "h3": "H3", "h4": "H4", "h5": "H5", "h6": "H6",
    "strong": "Strong", "em": "Em", "b": "B", "i": "I", "u": "U", "s": "S",
    "sub": "Sub", "sup": "Sup", "small": "Small", "mark": "Mark", "abbr": "Abbr",
    "code": "Code", "pre": "Pre", "kbd": "Kbd", "blockquote": "Blockquote",
    "ul": "Ul", "ol": "Ol", "li": "Li", "dl": "Dl", "dt": "Dt", "dd": "Dd",
    "details": "Details", "summary": "Summary",
    "div": "Div", "span": "Span", "section": "Section", "figure": "Figure", "figcaption": "Figcaption",
    "table": "Table", "thead": "Thead", "tbody": "Tbody", "tfoot": "Tfoot", "tr": "Tr",
    "th": "Th", "td": "Td", "caption": "Caption", "colgroup": "Colgroup", "col": "Col",
    "a": "A", "img": "Img",
}
TAGS = frozenset(_COMPONENTS)

# Attributes per tag (besides class, which is filtered against CLASSES), and the Dash prop each becomes.
ATTRIBUTES = {
    "a": {"href", "title"},
    "img": {"src", "alt", "title"},
    "abbr": {"title"},
    "th": {"colspan", "rowspan"},
    "td": {"colspan", "rowspan"},
    "col": {"span"},
    "colgroup": {"span"},
    "ol": {"start"},
    "details": {"open"},
}
_PROPS = {"href": "href", "title": "title", "src": "src", "alt": "alt", "colspan": "colSpan",
          "rowspan": "rowSpan", "span": "span", "start": "start", "open": "open"}
_INTEGER_ATTRS = {"colspan": (1, 100), "rowspan": (1, 100), "span": (1, 100), "start": (-999_999, 999_999)}

# Removed together with everything inside them (the rest of the refused tags lose only the tag).
DROP_WITH_CONTENT = frozenset({
    "script", "style", "template", "noscript", "iframe", "frame", "frameset", "object", "embed",
    "applet", "svg", "math", "form", "textarea", "select", "option", "optgroup", "button", "datalist",
    "title", "xmp", "noembed", "noframes", "canvas", "audio", "video", "picture", "head",
})

# HTML's void elements: never pushed on the builder's stack, whether allowed or not.
_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
                   "param", "source", "track", "wbr"})
# Whitespace between these elements' children is layout, not text (React refuses text in a <tr>).
_NO_TEXT = frozenset({"table", "thead", "tbody", "tfoot", "tr", "colgroup", "ul", "ol", "dl"})

LINK_TARGET = "_blank"
LINK_REL = "noopener noreferrer nofollow"


# ---------------------------------------------------------------------------
# URLs: checked by the sanitizer and again by the builder
# ---------------------------------------------------------------------------
_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*):")
_URL_FORBIDDEN = re.compile(r"[\\<>\"'`]")
_BAD_CATEGORIES = ("Cc", "Cf", "Cs", "Co", "Cn", "Zs", "Zl", "Zp")
_DATA_IMAGE = re.compile(r"^(?i:data:image/(png|jpeg|gif|webp);base64,)([A-Za-z0-9+/]+={0,2})$")


def _clean_text(value: str) -> bool:
    """No whitespace, control, format, private-use or unassigned characters anywhere: browsers strip
    some of them from URLs (tabs, newlines, leading spaces), which is how "java\\tscript:" works."""
    return not any(unicodedata.category(c) in _BAD_CATEGORIES for c in value)


def safe_href(value) -> str | None:
    """`value` when it is a link basic HTML allows: http(s)://..., mailto:..., or a path on this
    site ("/dashboard/..."). Anything else, including protocol-relative "//host", is None."""
    if not isinstance(value, str) or not value or len(value) > MAX_URL_CHARS:
        return None
    if not _clean_text(value) or _URL_FORBIDDEN.search(value):
        return None
    match = _SCHEME.match(value)
    if match:
        scheme, rest = match.group(1).lower(), value[match.end():]
        if scheme in ("http", "https"):
            return value if rest.startswith("//") and len(rest) > 2 and rest[2] != "/" else None
        if scheme == "mailto":
            return value if rest else None
        return None
    if value.startswith("/") and not value.startswith("//"):
        return value
    return None


def _image_kind(head: bytes) -> str | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def safe_image_src(value) -> str | None:
    """`value` when it is a data: URI holding a PNG, JPEG, GIF or WebP image whose bytes say so.
    No other image source is allowed (no http(s), no SVG, no artifact references)."""
    if not isinstance(value, str) or len(value) > MAX_IMAGE_CHARS:
        return None
    match = _DATA_IMAGE.match(value)
    if not match or len(match.group(2)) % 4:
        return None
    try:
        data = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError):
        return None
    if _image_kind(data[:16]) != match.group(1).lower():
        return None
    return value


def _safe_integer(name: str, value) -> int | None:
    lo, hi = _INTEGER_ATTRS[name]
    if not isinstance(value, str) or not re.fullmatch(r"-?[0-9]{1,7}", value):
        return None
    number = int(value)
    return number if lo <= number <= hi else None


def _safe_classes(value) -> str | None:
    if not isinstance(value, str):
        return None
    kept = [c for c in dict.fromkeys(value.split()) if c in CLASSES]
    return " ".join(kept) or None


# ---------------------------------------------------------------------------
# layer 1: Markdown -> HTML
# ---------------------------------------------------------------------------
_md = None
_cleaner = None
_init_lock = threading.Lock()


def _markdown():
    global _md
    if _md is None:
        from markdown_it import MarkdownIt

        with _init_lock:
            if _md is None:
                _md = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
    return _md


def markdown_to_html(source: str) -> str:
    """CommonMark (raw HTML passed through to the sanitizer), tables and ~~strikethrough~~. A table
    column's alignment becomes the md-center / md-right class, since style attributes are refused."""
    md = _markdown()
    env: dict = {}
    tokens = md.parse(source, env)
    for token in tokens:
        if token.type in ("th_open", "td_open") and token.attrs.get("style"):
            align = str(token.attrs.pop("style")).partition(":")[2].strip()
            if align in ("center", "right"):
                token.attrSet("class", f"md-{align}")
    return md.renderer.render(tokens, md.options, env)


# ---------------------------------------------------------------------------
# layer 2: sanitize
# ---------------------------------------------------------------------------
def _attribute_filter(tag: str, attr: str, value: str) -> str | None:
    if attr == "href":
        return safe_href(value) if tag == "a" else None
    if attr == "src":
        return safe_image_src(value) if tag == "img" else None
    if attr in _INTEGER_ATTRS:
        number = _safe_integer(attr, value)
        return None if number is None else str(number)
    return value


def _sanitizer():
    global _cleaner
    if _cleaner is None:
        import nh3

        with _init_lock:
            if _cleaner is None:
                _cleaner = nh3.Cleaner(
                    tags=set(TAGS),
                    clean_content_tags=set(DROP_WITH_CONTENT),
                    attributes={tag: set(attrs) for tag, attrs in ATTRIBUTES.items()},
                    attribute_filter=_attribute_filter,
                    strip_comments=True,
                    link_rel=None,
                    generic_attribute_prefixes=set(),
                    url_schemes={"http", "https", "mailto", "data"},
                    allowed_classes={tag: set(CLASSES) for tag in TAGS},
                )
    return _cleaner


def sanitize_html(markup: str) -> str:
    """The allowlist, applied by nh3. Raises ValueError for markup with more than MAX_TAGS tags."""
    if markup.count("<") > MAX_TAGS:
        raise ValueError(f"Markdown with basic HTML allows at most {MAX_TAGS:,} tags.")
    return _sanitizer().clean(markup)


# ---------------------------------------------------------------------------
# layer 3: build Dash components
# ---------------------------------------------------------------------------
def _props(tag: str, attrs) -> dict | None:
    """Dash props for an allowed tag, every value checked again here. None: drop the element."""
    allowed = ATTRIBUTES.get(tag, ())
    props: dict = {}
    for name, value in attrs:
        name = (name or "").lower()
        if name == "class":
            classes = _safe_classes(value)
            if classes:
                props["className"] = classes
        elif name not in allowed or name in props:
            continue
        elif name == "href":
            href = safe_href(value)
            if href:
                props["href"] = href
        elif name == "src":
            src = safe_image_src(value)
            if src:
                props["src"] = src
        elif name in _INTEGER_ATTRS:
            number = _safe_integer(name, value)
            if number is not None:
                props[_PROPS[name]] = number
        elif name == "open":
            props["open"] = True
        elif isinstance(value, str):
            props[_PROPS[name]] = value
    if tag == "img" and "src" not in props:
        return None
    if tag == "a" and "href" in props:
        props["target"] = LINK_TARGET
        props["rel"] = LINK_REL
    return props


class _Frame:
    __slots__ = ("tag", "props", "children", "mode")

    def __init__(self, tag, props, mode):
        self.tag, self.props, self.children, self.mode = tag, props, [], mode


class _Builder(HTMLParser):
    """Sanitized HTML -> Dash components, without recursion. mode: "keep" (an allowed element),
    "unwrap" (too deep: keep the children, drop the element), "skip" (unknown: drop it all)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root: list = []
        self.stack: list[_Frame] = []
        self.skipping = 0
        self.depth = 0
        self.visible = False    # any text, image or rule kept: something a reader will see

    # -- helpers --
    def _sink(self) -> list:
        return self.stack[-1].children if self.stack else self.root

    def _parent_tag(self) -> str | None:
        for frame in reversed(self.stack):
            if frame.mode == "keep":
                return frame.tag
        return None

    def _append(self, child) -> None:
        sink = self._sink()
        if isinstance(child, str) and sink and isinstance(sink[-1], str):
            sink[-1] += child
        else:
            sink.append(child)

    def _component(self, tag: str, props: dict, children: list):
        cls = getattr(html, _COMPONENTS[tag])
        if children:
            props = dict(props, children=children[0] if len(children) == 1 else children)
        return cls(**props)

    # -- parser callbacks --
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        void = tag in _VOID
        if self.skipping:
            if not void:
                self.stack.append(_Frame(tag, None, "skip"))
                self.skipping += 1
            return
        props = _props(tag, attrs) if tag in TAGS else None
        if props is None:
            if not void:
                self.stack.append(_Frame(tag, None, "skip"))
                self.skipping += 1
            return
        if void:
            self._append(self._component(tag, props, []))
            self.visible = self.visible or tag in ("img", "hr")
            return
        if self.depth >= MAX_DEPTH:
            self.stack.append(_Frame(tag, None, "unwrap"))
            return
        self.stack.append(_Frame(tag, props, "keep"))
        self.depth += 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag.lower() not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _VOID or not any(frame.tag == tag for frame in self.stack):
            return
        while self.stack:
            frame = self.stack.pop()
            self._close(frame)
            if frame.tag == tag:
                break

    def _close(self, frame: _Frame) -> None:
        if frame.mode == "skip":
            self.skipping -= 1
        elif frame.mode == "unwrap":
            for child in frame.children:
                self._append(child)
        else:
            self.depth -= 1
            self._append(self._component(frame.tag, frame.props, frame.children))

    def handle_data(self, data):
        if self.skipping or not data:
            return
        if not data.strip() and self._parent_tag() in _NO_TEXT:
            return
        self._append(data)
        self.visible = self.visible or bool(data.strip())

    # Comments, declarations and processing instructions are never content.
    def handle_comment(self, data):
        pass

    def handle_decl(self, decl):
        pass

    def handle_pi(self, data):
        pass

    def unknown_decl(self, data):
        pass

    def result(self) -> list:
        self.close()
        while self.stack:
            self._close(self.stack.pop())
        return self.root


def build_components(sanitized: str) -> list:
    return _build(sanitized)[0]


def _build(sanitized: str) -> tuple[list, bool]:
    builder = _Builder()
    builder.feed(sanitized)
    return builder.result(), builder.visible


# ---------------------------------------------------------------------------
# the whole pipeline
# ---------------------------------------------------------------------------
def render_basic_html(source) -> html.Div:
    """Markdown with basic HTML -> one Dash component. Raises ValueError for content that is not
    text, too large, or has nothing left to show once sanitized."""
    if not isinstance(source, str):
        raise ValueError("Markdown content must be text.")
    if len(source) > MAX_SOURCE_CHARS:
        raise ValueError(f"Markdown with basic HTML is limited to {MAX_SOURCE_CHARS:,} characters "
                         f"(this content has {len(source):,}).")
    children, visible = _build(sanitize_html(markdown_to_html(source)))
    if not visible:
        raise ValueError("Nothing is left to show once the Markdown's HTML is sanitized "
                         "(script, style, iframe, svg, form and similar tags are removed).")
    return html.Div(children=children, className="stratabi-md stratabi-md-html")
