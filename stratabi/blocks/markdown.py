"""Markdown block — renders static Markdown content, a runtime markdown artifact, or a template filled from the tile's data."""
from decimal import Decimal
import re
import string
from html import escape as _escape_html

from dash import dcc
from stratabi.core.base import Block
from stratabi.core import exact
from stratabi.core.text_utils import coerce_lines

# A template field is a plain column name - no attribute or index access ("{a.b}", "{a[0]}").
_FIELD = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ]*$")
_FLOAT_SPEC = re.compile(r"[.eEfFgG%]")


class _RowFormatter(string.Formatter):
    """str.format over one row of values: "{revenue_ytd:,.0f}", "{yoy_pct:+.1f}%". Missing values
    show as an em dash; a format spec that does not fit the value falls back to the plain value.
    escape_html: each value is HTML-escaped once formatted (basic HTML), so data cannot add markup."""

    def __init__(self, escape_html: bool = False):
        super().__init__()
        self.escape_html = escape_html

    def get_field(self, field_name, args, kwargs):
        if not _FIELD.match(field_name):
            raise ValueError(f"template field '{{{field_name}}}' must be a plain column name")
        if field_name not in kwargs:
            raise ValueError(f"Column '{field_name}' not found in the result "
                             f"(columns: {', '.join(k for k in kwargs if k != '_rows')})")
        return kwargs[field_name], field_name

    def format_field(self, value, format_spec):
        text = self._format_value(value, format_spec)
        return _escape_html(text, quote=True) if self.escape_html else text

    @staticmethod
    def _format_value(value, format_spec):
        if value is None:
            return "—"
        # A whole number that arrived as a float (an integer column with gaps is float64 in pandas)
        # prints as one: "{orders:,}" -> 150,400, not 150,400.0. Specs with a precision or a float
        # type ("{x:,.1f}", "{x:.0%}") are left to format().
        if isinstance(value, float) and value.is_integer() and not _FLOAT_SPEC.search(format_spec):
            value = int(value)
        elif _FLOAT_SPEC.search(format_spec) and exact.beyond(value):
            value = Decimal(value)      # ",.0f" makes a float of a whole number, which rounds a long one
        try:
            return format(value, format_spec)
        except (ValueError, TypeError):
            return str(value)


def template_fields(template) -> list:
    """The column names a template reads (for column projection)."""
    out = []
    for _, field, _, _ in string.Formatter().parse(coerce_lines(template) or ""):
        if field and _FIELD.match(field) and field != "_rows" and field not in out:
            out.append(field)
    return out


def _row_values(result):
    """Values for a template: the first row of a dataframe result (plus _rows, its row count), or
    the top-level values of a JSON object result. None when the result has neither."""
    from stratabi.core.binder import native

    if hasattr(result, "columns") and hasattr(result, "iloc"):
        values = {"_rows": len(result)}
        if len(result):
            # Column by column: a row taken as one Series upcasts integers to floats (212 -> 212.0).
            values.update({str(c): native(result[c].iloc[0]) for c in result.columns})
        else:
            values.update({str(c): None for c in result.columns})
        return values
    if isinstance(result, dict):
        return {str(k): v for k, v in result.items() if not isinstance(v, (dict, list))}
    return None


class MarkdownBlock(Block):
    block_type = "markdown"

    def render(self):
        content = coerce_lines(self.config.get("content", ""))
        template = self.config.get("template")
        # Basic HTML (dashboard schema 1.14.0) is opt-in per block. Any other value, including a
        # missing one, renders exactly as before: dcc.Markdown, every HTML tag escaped.
        # dangerously_allow_html was never honoured and still is not.
        basic_html = self.config.get("html") == "basic"

        if template:
            # A KPI or status line filled from the tile's own data: the first row of its query
            # result (dashboard schema 1.12.0). Without data yet, `content` is the placeholder.
            values = _row_values(self.result)
            if values is not None:
                content = _RowFormatter(escape_html=basic_html).format(coerce_lines(template), **values)
            elif not content:
                raise ValueError("Markdown template needs the tile's data (an exec returning rows).")
        elif isinstance(self.result, str):
            content = self.result
        elif isinstance(self.result, dict):
            content = (
                self.result.get("content")
                or self.result.get("markdown")
                or self.result.get("text")
                or content
            )

        if not content:
            raise ValueError("Markdown block has no content.")

        # config.style: a Dash style dictionary on the block's container, as on the plotly, table,
        # image and raw_html blocks. It is the dashboard author's, like the rest of the config;
        # style inside the content (basic HTML) is filtered separately.
        style = self.config.get("style")
        style = style if isinstance(style, dict) and style else None

        if basic_html:
            # Lambda and S3 results go through the same sanitizer as the dashboard's own content.
            from stratabi.blocks.markdown_html import render_basic_html

            return render_basic_html(coerce_lines(content), style=style)

        if style:
            return dcc.Markdown(content, className="stratabi-md", style=style)
        return dcc.Markdown(content, className="stratabi-md")
