"""Plotly-resampler block — a Plotly figure with server-side downsampling for large series."""
import plotly.graph_objects as go

from stratabi.core import large_data
from stratabi.core.base import Block
from stratabi.core.binder import bind_dataframe
from stratabi.core.plotly_utils import apply_plotly_template, coerce_dataframe


class PlotlyResamplerBlock(Block):
    """A Plotly figure for series of any length: each line trace keeps at most `max_points`
    (default 2,000) points chosen by MinMaxLTTB, so every peak and trough of the full series is
    drawn; zooming re-downsamples the visible window from the full series (core/large_data.py).
    The browser never receives the full series."""

    block_type = "plotly_resampler"

    def render(self):
        figure_spec = self.config.get("figure")

        if not figure_spec:
            raise ValueError("Plotly Resampler block missing figure config.")

        try:
            df = coerce_dataframe(self.result)
        except Exception as e:
            raise ValueError(f"Plotly Resampler block failed to generate dataframe result: {e}")

        themed_figure_spec = apply_plotly_template(figure_spec, self.config)
        bound_figure = themed_figure_spec if df is None else bind_dataframe(themed_figure_spec, df)

        max_points = int(self.config.get("max_points") or large_data.DEFAULT_MAX_POINTS)
        # Downsample before go.Figure validates anything: it then checks thousands of points,
        # not millions.
        bound_figure, series = large_data.downsample_figure(bound_figure, max_points)
        token = large_data.spill(series, large_data.current_owner(), max_points)

        return large_data.graph(
            go.Figure(bound_figure),
            token,
            config={
                "responsive": True,
                "displayModeBar": "hover",
                "displaylogo": False,
                **self.config.get("graph_config", {}),
            },
            style={
                "width": "100%",
                "height": self.config.get("height", "400px"),
                **self.config.get("style", {}),
            },
        )
