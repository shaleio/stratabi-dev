"""Raw-HTML block — renders trusted HTML content (gated; use with care)."""
import os

from dash import html
from stratabi.core.base import Block
from stratabi.core.text_utils import coerce_lines

DEFAULT_SANDBOX = "allow-scripts allow-popups"
# What a dashboard may ask for. Never allow-same-origin together with allow-scripts (the frame's
# script would run as StrataBI), never navigating the app itself.
_GRANTABLE = {
    "allow-scripts", "allow-popups", "allow-popups-to-escape-sandbox", "allow-forms", "allow-modals",
    "allow-downloads", "allow-pointer-lock", "allow-presentation", "allow-orientation-lock", "allow-same-origin",
}


def trusted_embeds() -> bool:
    """The operator (not a dashboard) may allow raw HTML outside the sandbox - for a deployment
    whose dashboards are all written by trusted people."""
    return os.getenv("STRATABI_RAW_HTML_TRUSTED", "").strip().lower() in ("1", "true", "yes", "on")


def effective_sandbox(requested):
    """The sandbox a raw_html frame actually gets. Returns None (no sandbox) only for a trusted
    deployment that asked for it."""
    if trusted_embeds():
        return requested if requested is None else str(requested)
    if requested is None or not isinstance(requested, str):
        return DEFAULT_SANDBOX
    tokens = [t for t in requested.split() if t in _GRANTABLE]
    if "allow-scripts" in tokens and "allow-same-origin" in tokens:
        tokens.remove("allow-same-origin")
    return " ".join(dict.fromkeys(tokens))


class RawHTMLBlock(Block):
    block_type = "raw_html"

    def render(self):
        # An installed external block (schema 1.9.0): `extension` names it, `options` configure
        # it. Core resolves and assembles it; see core/external_blocks.py.
        if self.config.get("extension") is not None:
            return self._render_extension()

        content = coerce_lines(self.config.get("html", ""))

        if isinstance(self.result, str):
            content = self.result
        elif isinstance(self.result, dict):
            content = (
                self.result.get("html")
                or self.result.get("content")
                or content
            )

        if not content:
            raise ValueError("Raw HTML block missing html content.")

        # Sandbox the iframe so embedded scripts can't reach the parent app's origin
        # (cookies, localStorage, same-origin APIs). Default deliberately OMITS
        # allow-same-origin: scripts still run (charts, viz), but in a null origin, so a
        # malicious/compromised raw_html — including in a dashboard someone else wrote — can't
        # hijack the session. A dashboard's `sandbox` can adjust the flags but
        # not escape: null and allow-same-origin + allow-scripts are dropped unless the
        # operator sets STRATABI_RAW_HTML_TRUSTED (effective_sandbox above).
        iframe_kwargs = {
            "srcDoc": content,
            "style": {
                "width": "100%",
                "height": self.config.get("height", "500px"),
                "border": "0",
                **self.config.get("style", {}),
            },
        }
        sandbox = effective_sandbox(self.config.get("sandbox", DEFAULT_SANDBOX))
        if sandbox is not None:
            iframe_kwargs["sandbox"] = sandbox

        return html.Iframe(**iframe_kwargs)

    def _render_extension(self):
        from stratabi.core import external_blocks
        from stratabi.core.projection import downsample_spec

        result = self.result
        spec = downsample_spec({"config": self.config})
        if spec and hasattr(result, "iloc") and hasattr(result, "columns"):
            # config.downsample (schema 1.16.0): a long series reaches the block as the rows MinMaxLTTB
            # keeps per y column (core/large_data.py), so a uPlot chart of millions of rows gets its
            # shape, peaks and troughs in a payload the frame can take.
            from stratabi.core import large_data
            result = large_data.downsample_rows(result, spec["x"], spec["y"], spec["max_points"])

        info = {}
        document, default_height = external_blocks.render_document(
            self.config["extension"],
            options=self.config.get("options"),
            result=result,
            tile_id=self.tile_id,
            info=info,
        )
        # An installed block that opted in to the page's inputs ("bridge": ["params"] in its
        # block.json) is handed a bridge port by assets/strata_app_bridge.js: setParam / onParam only.
        bridge = {"data-strata-bridge": "params", "data-strata-nonce": info["nonce"]} if info.get("bridge") else {}
        # The sandbox is fixed for installed code — a dashboard cannot loosen it (`config.sandbox`
        # applies to inline HTML only), and it is tighter than inline HTML's: no popups.
        return html.Iframe(
            srcDoc=document,
            sandbox=external_blocks.SANDBOX,
            style={
                "width": "100%",
                "height": self.config.get("height") or default_height or "500px",
                "border": "0",
                **self.config.get("style", {}),
            },
            **bridge,
        )

