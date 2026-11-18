# stratabi/blocks/_label.py
"""Optional label for input blocks (schema 1.8.0).

`config.label` is shown only when `config.label_position` says where — so dashboards that already
carry a `label` (which the runtime has never rendered) look exactly as they did:

  left   on the control's own line, to its left (a compact row; good for stacked controls)
  top    on its own line above the control

The label is Markdown, so it can be bold, carry a link, or use inline code. `config.label_width`
(a CSS length such as "7rem" or "30%") gives left-hand labels in a stack a common width, so their
controls line up.
"""

import re

from dash import dcc, html

_WIDTH = re.compile(r"^\d+(\.\d+)?(px|rem|em|ch|%)$")


def with_label(component, cfg, top_aligned=False):
    """Wrap an input component with its label, if one is asked for. Otherwise return it untouched."""
    label = cfg.get("label")
    position = cfg.get("label_position")
    if not label or not isinstance(label, str) or position not in ("left", "top"):
        return component

    width = cfg.get("label_width")
    text = dcc.Markdown(
        label,
        className="sbi-input-label stratabi-md",
        style={"width": width} if position == "left" and isinstance(width, str) and _WIDTH.match(width) else None,
    )
    if position == "top":
        return html.Div([text, component], className="sbi-input-labelled")
    return html.Div(
        [text, html.Div(component, className="sbi-input-control")],
        # A multi-line control (textarea) lines its label up with its first line, not its middle.
        className="sbi-input-inline" + (" sbi-input-inline-top" if top_aligned else ""),
    )
