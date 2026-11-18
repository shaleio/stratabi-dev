"""The design lint (core/design_lint.py): finds what makes a dashboard look generated, with fixes."""
import os
import sys

sys.path[:0] = [os.path.dirname(os.path.dirname(__file__))]
from stratabi.core.design_lint import lint, summary  # noqa: E402


def tile(id_, btype, row=1, order=0, width=6, **extra):
    t = {"id": id_, "position": {"row": row, "order": order, "width": width}, "block": {"type": btype, "config": {}}}
    t.update(extra)
    return t


def codes(dash):
    return {f["code"] for f in lint(dash)["findings"]}


def test_a_finished_dashboard_scores_high():
    dash = {"name": "D", "layout": [
        {"id": "intro", "position": {"row": 0, "order": 0, "width": 12}, "card": {"show_header": False},
         "block": {"type": "markdown", "config": {"content": "## Ops\nOne line."}}},
        {"id": "f1", "title": "Region", "position": {"row": 1, "order": 0, "width": 3, "stack": "controls"},
         "block": {"type": "input_select", "config": {"input_id": "region", "options": [], "value": "A"}}},
        {"id": "f2", "title": "Weeks", "position": {"row": 1, "order": 1, "width": 3, "stack": "controls"},
         "block": {"type": "input_range", "config": {"input_id": "weeks", "min": 1, "max": 9, "value": 4}}},
        {"id": "kpi", "title": "Revenue", "position": {"row": 1, "order": 2, "width": 3, "stack": "kpis"},
         "exec": {"type": "athena"}, "query": {"sql": "x", "params": {"r": "region", "w": "weeks"}},
         "triggered_by": ["f1", "f2"],
         "block": {"type": "markdown", "config": {"template": "### {rev:,.0f}"}}},
        {"id": "trend", "title": "Trend", "position": {"row": 1, "order": 3, "width": 6}, "exec": {"type": "athena"},
         "block": {"type": "plotly", "config": {"theme_colors": True, "height": "320px",
                                                "figure": {"data": [{"x": "@d", "y": "@v", "split_by": "k"}]}}}},
    ]}
    result = lint(dash)
    assert result["score"] >= 95, summary(result)


def test_controls_spread_over_the_page_are_flagged():
    dash = {"layout": [tile("a", "input_select", row=1, width=6, title="A"), tile("b", "input_text", row=2, width=6, title="B")]}
    assert "layout.controls_not_stacked" in codes(dash)


def test_row_widths_kpi_tables_and_unformatted_tables():
    dash = {"layout": [
        tile("kpi_table", "table", row=1, width=6, title="Headline numbers", exec={"type": "cache"}),
        tile("orders", "table", row=1, width=4, title="Orders", exec={"type": "cache"}),
    ]}
    dash["layout"][1]["block"]["config"]["column_defs"] = [{"field": "order_date"}, {"field": "amount"}]
    found = codes(dash)
    assert {"layout.row_width", "kpi.as_table", "table.no_column_defs", "table.unformatted_date",
            "table.unformatted_number", "table.too_narrow", "table.raw_header"} <= found


def test_markdown_with_data_but_no_template_and_static_kpis():
    dash = {"layout": [tile("k", "markdown", width=12, title="K", exec={"type": "cache"}),
                       tile("s", "markdown", row=2, width=12, title="S")]}
    dash["layout"][1]["block"]["config"]["content"] = "### $26.5M\nrevenue"
    found = codes(dash)
    assert "markdown.data_ignored" in found and "kpi.static_number" in found


def test_kpi_indicators_may_be_narrow_but_charts_may_not():
    kpi = tile("k", "plotly", width=3, title="K", exec={"type": "cache"})
    kpi["block"]["config"]["figure"] = {"data": [{"type": "indicator", "value": "@v"}]}
    chart = tile("c", "plotly", row=2, width=3, title="C", exec={"type": "cache"})
    chart["block"]["config"]["figure"] = {"data": [{"type": "scatter", "x": "@a", "y": "@b"}]}
    findings = lint({"layout": [kpi, chart]})["findings"]
    narrow = [f["tile"] for f in findings if f["code"] == "chart.too_narrow"]
    assert narrow == ["c"]


def test_unknown_triggers_and_unused_inputs():
    dash = {"layout": [tile("in", "input_select", width=3, title="In"), tile("t", "table", width=9, title="T",
                                                                            triggered_by=["nope"])]}
    dash["layout"][0]["block"]["config"]["input_id"] = "region"
    found = codes(dash)
    assert "trigger.unknown" in found and "input.unused" in found


def test_not_a_dashboard():
    assert lint("x")["score"] == 0


def test_a_descriptor_note_takes_its_charts_card_color():
    chart = tile("c", "plotly", width=6, title="C", exec={"type": "cache"}, card={"color": "info", "outline": True})
    chart["position"]["stack"] = "main"
    note = tile("n", "markdown", order=1, width=6, title="About", card={"color": "secondary", "outline": True})
    note["position"]["stack"] = "main"
    note["block"]["config"]["content"] = "What this shows."
    assert [f["tile"] for f in lint({"layout": [chart, note]})["findings"] if f["code"] == "note.color"] == ["n"]
    note["card"]["color"] = "info"
    assert "note.color" not in codes({"layout": [chart, note]})


def test_markdown_from_a_lambda_returning_markdown_is_not_data_ignored():
    def page(ex):
        return {"name": "M", "layout": [{"id": "m", "title": "M", "position": {"row": 0, "order": 0, "width": 12},
                                         "exec": ex, "block": {"type": "markdown", "config": {"content": "…"}}}]}
    codes = lambda ex: {f["code"] for f in lint(page(ex))["findings"]}  # noqa: E731
    assert "markdown.data_ignored" not in codes({"type": "lambda", "module_id": "m", "lambda_index": 0,
                                                 "result_kind": "artifact", "result_format": "md"})
    assert "markdown.data_ignored" in codes({"type": "athena", "query": "select 1"})
    assert "markdown.data_ignored" in codes({"type": "cache", "cache_s3_uri": "s3://b/k.parquet"})
    assert "markdown.data_ignored" in codes({"type": "lambda", "module_id": "m", "lambda_index": 0, "result_format": "parquet"})


def test_the_cli_lints_and_prints_the_guide(tmp_path, capsys):
    import json
    from stratabi import cli
    rough = {"name": "R", "layout": [{"id": "t", "title": "Orders", "position": {"row": 0, "order": 0, "width": 8},
                                      "exec": {"type": "cache", "cache_s3_uri": "s3://b/o.parquet"},
                                      "block": {"type": "table", "config": {"height": "300px"}}}]}
    (tmp_path / "r.json").write_text(json.dumps(rough))
    assert cli.main(["lint", str(tmp_path / "r.json")]) == 0
    assert cli.main(["lint", "--strict", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "table.no_column_defs" in out and "Fix:" in out
    assert cli.main(["design", "guide"]) == 0 and "CONTROLS ALWAYS STACK" in capsys.readouterr().out
    assert cli.main(["design", "examples", "support_monitor"]) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "Support Desk Monitor"
