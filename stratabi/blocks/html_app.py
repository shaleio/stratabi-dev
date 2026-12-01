from dash import html
from stratabi.core.base import Block


class HtmlAppBlock(Block):
    """An embedded application (module type html_app; dashboard schema 1.14.0).

    The dashboard page renders it itself (pages/dashboard.py -> core/html_app.render_tile): only there
    are the tile's seal, its dashboard and the page's inputs known, and the app needs all three for its
    host bridge. Rendered anywhere else (render_block without a page), it says where to open it."""

    block_type = "html_app"

    def render(self):
        module_id = str(self.config.get("module_id") or "")
        return html.Div(f"Embedded app {module_id}: it runs on a dashboard page.",
                        className="text-muted small sbi-html-app-elsewhere")
