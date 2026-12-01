"""Design lint 1.14.0: Enterprise-only AG Grid options in a table config (StrataBI's grid is AG Grid 35.3
Community, so they do nothing), an inline raw_html that rebuilds a sizeable table the table block covers, and
an embedded app's params counting as page inputs. Run with pytest."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stratabi.core.design_lint import LINT_VERSION, lint  # noqa: E402


def board(*tiles):
    intro = {"id": "intro", "position": {"row": 0, "order": 0, "width": 12},
             "block": {"type": "markdown", "config": {"content": "## Board"}}}
    return {"name": "Board", "layout": [intro, *tiles]}


def table(tile_id="sites", **config):
    return {"id": tile_id, "title": "Sites", "position": {"row": 1, "order": 0, "width": 12},
            "exec": {"type": "athena"}, "query": {"sql": "select site, hours from fleet"},
            "block": {"type": "table", "config": {"column_defs": [{"field": "site", "headerName": "Site"},
                                                                  {"field": "hours", "headerName": "Hours",
                                                                   "format": "number:1"}], **config}}}


def codes(result, code):
    return [f for f in result["findings"] if f["code"] == code]


def test_version():
    assert LINT_VERSION == "1.14.0"


def test_a_community_table_has_no_enterprise_finding():
    ok = table(dash_grid_options={"pagination": True, "paginationPageSize": 50, "rowClassRules": {"bad": "x"},
                                  "autoSizeStrategy": {"type": "fitGridWidth"}, "rowModelType": "clientSide",
                                  "cellSelection": False, "quickFilterText": ""},
               default_col_def={"floatingFilter": True, "filter": "agTextColumnFilter", "wrapText": True,
                                "autoHeight": True, "tooltipField": "site"})
    ok["block"]["config"]["column_defs"].append({"field": "status", "headerName": "Status", "pinned": "left",
                                                 "cellClassRules": {"bad": "x == 'down'"},
                                                 "filter": "agNumberColumnFilter"})
    assert codes(lint(board(ok)), "table.enterprise_option") == []


def test_enterprise_grid_options_are_flagged_with_where_they_are():
    t = table(dash_grid_options={"rowGroupPanelShow": "always", "sideBar": True, "enableCharts": True,
                                 "cellSelection": True, "rowModelType": "serverSide"},
              default_col_def={"enableRowGroup": True})
    t["block"]["config"]["column_defs"][0].update(rowGroup=True, filter="agSetColumnFilter")
    t["block"]["config"]["column_defs"][1]["aggFunc"] = "sum"
    found = codes(lint(board(t)), "table.enterprise_option")
    assert found and all(f["severity"] == "warning" and f["tile"] == "sites" for f in found)
    text = " ".join(f["message"] for f in found)
    assert len(found) == 6                        # capped per tile
    assert "dash_grid_options.rowGroupPanelShow" in text and "row grouping" in text
    assert "Enterprise" in text and "Community" in found[0]["message"]
    assert "SQL" in found[0]["fix"]


def test_enterprise_column_options_in_groups_and_components():
    t = table()
    t["block"]["config"]["column_defs"] = [
        {"headerName": "Engine", "children": [{"field": "egt", "headerName": "EGT", "pivot": True}]},
        {"field": "note", "headerName": "Note", "editable": True, "cellEditor": "agRichSelectCellEditor"},
        {"field": "trend", "headerName": "Trend", "cellRenderer": "agSparklineCellRenderer"},
        {"field": "site", "headerName": "Site", "menuTabs": ["filterMenuTab", "columnsMenuTab"]},
    ]
    found = [f["message"].split(" ")[0] for f in codes(lint(board(t)), "table.enterprise_option")]
    assert found == ["column_defs[1].cellEditor", "column_defs[2].cellRenderer", "column_defs[3].menuTabs",
                     "column_defs[0].children[0].pivot"]


def test_an_inline_raw_html_that_rebuilds_a_table_is_flagged():
    rows = "".join(f"<tr><td>site {i}</td><td>{i * 3}</td><td>ok</td></tr>" for i in range(12))
    html_table = {"id": "status", "title": "Status", "position": {"row": 1, "order": 0, "width": 12},
                  "block": {"type": "raw_html", "config": {"html": f"<table><tr><th>Site</th></tr>{rows}</table>"}}}
    found = codes(lint(board(html_table)), "raw_html.table")
    assert len(found) == 1 and found[0]["severity"] == "warning" and "table block" in found[0]["message"]
    small = {**html_table, "block": {"type": "raw_html", "config": {
        "html": ["<table>", "<tr><td>a</td><td>b</td></tr>", "<tr><td>c</td><td>d</td></tr>", "</table>"]}}}
    assert codes(lint(board(small)), "raw_html.table") == []
    no_table = {**html_table, "block": {"type": "raw_html", "config": {"html": "<div>" + "<p>x</p>" * 60 + "</div>"}}}
    assert codes(lint(board(no_table)), "raw_html.table") == []
    block = {**html_table, "block": {"type": "raw_html", "config": {
        "extension": {"module_id": "blocks", "block": "grid"}, "html": f"<table>{rows}</table>"}}}
    assert codes(lint(board(block)), "raw_html.table") == []          # an installed block is not inline HTML


def test_an_apps_params_are_inputs_of_the_page():
    app = {"id": "lake", "position": {"row": 1, "order": 0, "width": 6},
           "block": {"type": "html_app", "config": {"module_id": "stratalake", "params": ["run"]}}}
    results = {"id": "results", "title": "Results", "position": {"row": 1, "order": 1, "width": 6},
               "triggered_by": ["lake"], "load": {"mode": "input"}, "exec": {"type": "athena"},
               "query": {"sql": "select * from runs where id = :run", "params": {"run": "run"}},
               "block": {"type": "table", "config": {"column_defs": [{"field": "id", "headerName": "Id"}]}}}
    result = lint(board(app, results))
    assert not codes(result, "trigger.unknown") and not codes(result, "sql.param_unbound")
    results["triggered_by"] = ["run"]
    assert not codes(lint(board(app, results)), "trigger.unknown")
