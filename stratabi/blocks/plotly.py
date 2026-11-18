"""Plotly block — renders a Plotly figure, either static (inline `figure`) or bound to a tile's dataframe result via @column references."""
# stratabi/blocks/plotly.py

import plotly.graph_objects as go

from stratabi.core import large_data
from stratabi.core.base import Block
from stratabi.core.binder import bind_dataframe
from stratabi.core.plotly_utils import apply_plotly_template, coerce_dataframe


class PlotlyBlock(Block):
    block_type = "plotly"

    def render(self):
        figure_spec = self.config.get("figure")

        if not figure_spec:
            raise ValueError("Plotly block missing figure config.")

        try:
            df = coerce_dataframe(self.result)
        except Exception as e:
            raise ValueError(f"Plotly block failed to generate dataframe result: {e}")

        themed_figure_spec = apply_plotly_template(figure_spec, self.config)

        if df is None:
            bound_figure = themed_figure_spec
        else:
            bound_figure = bind_dataframe(themed_figure_spec, df)

        # A line trace longer than STRATABI_PLOTLY_AUTO_RESAMPLE points (200,000) is drawn the
        # plotly_resampler way - representative points, zoom for detail - instead of shipping every
        # point to the browser (5M points: 205 MB and minutes in the tab). Marker-only traces are
        # left whole. "resample": false keeps every point.
        token = None
        if self.config.get("resample", True) is not False:
            max_points = int(self.config.get("max_points") or large_data.DEFAULT_MAX_POINTS)
            bound_figure, series = large_data.downsample_figure(
                bound_figure, max_points, threshold=large_data.auto_threshold(), lines_only=True)
            token = large_data.spill(series, large_data.current_owner(), max_points)

        fig = go.Figure(bound_figure)

        return large_data.graph(
            fig,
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
