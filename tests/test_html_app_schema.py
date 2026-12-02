"""Module schema 1.6.0 (html_app; app modules render their top-level layout) and dashboard schema 1.14.0
(html_app block, raw_html config.sandbox), with back-compat: 1.5 module manifests and a 1.13 dashboard
(tests/fixtures/back_compat, each checked against the old schemas when it was written) still validate and
still render. Run with pytest."""
import copy
import glob
import json
import os
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import jsonschema  # noqa: E402
import pytest  # noqa: E402

import stratabi.pages.dashboard as d  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMAS = os.path.join(ROOT, "stratabi", "data", "schemas")
FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "back_compat")
MODULE_SCHEMA = json.load(open(os.path.join(SCHEMAS, "module.schema.json"), encoding="utf-8"))
DASHBOARD_SCHEMA = json.load(open(os.path.join(SCHEMAS, "dashboard.schema.json"), encoding="utf-8"))

HTML_APP = {
    "schema_version": "1.0", "module_id": "mailapp", "module_type": "html_app", "label": "Mail",
    "service_dependencies": [],
    "lambdas": [{"function_id": "ui_handler", "handler": "h.handler", "runtime": "python3.12"}],
    "ui": {"card_style": "match"},
    "app": {"entry": "app/index.html",
            "operations": [{"op": "state", "function_id": "ui_handler", "mode": "sync"},
                           {"op": "run", "function_id": "ui_handler", "mode": "async",
                            "input_schema": {"type": "object"}}],
            "open_external_hosts": ["*.studio.sagemaker.aws"]},
}


def module_errors(doc):
    return [e.message for e in jsonschema.Draft202012Validator(MODULE_SCHEMA).iter_errors(doc)]


def dashboard_errors(doc):
    return [e.message for e in jsonschema.Draft202012Validator(DASHBOARD_SCHEMA).iter_errors(doc)]


def fixtures(kind):
    return sorted(glob.glob(os.path.join(FIXTURES, f"{kind}*.json")))


def test_versions():
    assert MODULE_SCHEMA["x-schema-version"] == "1.6.0"
    assert tuple(map(int, DASHBOARD_SCHEMA["x-schema-version"].split("."))) >= (1, 14, 0)   # 1.14.0 added html_app
    jsonschema.Draft202012Validator.check_schema(MODULE_SCHEMA)
    jsonschema.Draft202012Validator.check_schema(DASHBOARD_SCHEMA)


# ----------------------------------------------------------------------------- module schema --
def test_an_html_app_module_validates():
    assert module_errors(HTML_APP) == []


@pytest.mark.parametrize("change", [
    {"pages": [{"page_id": "p", "label": "P", "layout": []}]},          # an html_app has no pages
    {"navigation_type": "tabs"},
    {"layout": []},
    {"app": None},                                                       # needs its app
    {"app": {**HTML_APP["app"], "entry": "index.html"}},                 # <block>/<file>
    {"app": {**HTML_APP["app"], "entry": "app/../x.html"}},
    {"app": {**HTML_APP["app"], "entry": "app/index.js"}},
    {"app": {**HTML_APP["app"], "operations": [{"op": "state", "function_id": "ui_handler", "mode": "later"}]}},
    {"app": {**HTML_APP["app"], "operations": [{"op": "State", "function_id": "ui_handler", "mode": "sync"}]}},
    {"app": {**HTML_APP["app"], "operations": [{"op": "state", "mode": "sync"}]}},
    {"app": {**HTML_APP["app"], "operations": [{"op": "s", "function_id": "x", "mode": "sync", "lambda_arn": "arn"}]}},
    {"app": {**HTML_APP["app"], "open_external_hosts": ["https://evil.example"]}},
    {"app": {**HTML_APP["app"], "open_external_hosts": ["*"]}},
    {"app": {**HTML_APP["app"], "network": True}},
    {"lambdas": []},
])
def test_what_an_html_app_may_not_be(change):
    doc = {**HTML_APP, **change}
    if change.get("app", 1) is None:
        doc.pop("app")
    assert module_errors(doc), change


def test_an_html_app_may_place_native_tiles_beside_its_app():
    table = {"id": "results", "position": {"row": 1, "order": 0, "width": 12}, "triggered_by": ["run"],
             "exec": {"type": "lambda", "module_id": "mailapp", "lambda_index": 0}, "block": {"type": "table", "config": {}}}
    app_tile = {"id": "app", "position": {"row": 0, "order": 0, "width": 12},
                "block": {"type": "html_app", "config": {"params": ["run"]}}}
    assert module_errors({**HTML_APP, "app": {**HTML_APP["app"], "layout": [app_tile, table]}}) == []
    assert module_errors({**HTML_APP, "app": {**HTML_APP["app"], "layout": [table]}})      # the app must be on its page
    assert module_errors({**HTML_APP, "app": {**HTML_APP["app"], "layout": []}})
    assert module_errors({**HTML_APP, "layout": [app_tile, table]})                       # not top-level: inside app


def test_only_an_html_app_has_an_app():
    doc = {**copy.deepcopy(json.load(open(os.path.join(FIXTURES, "module_1_5_microservices.json"), encoding="utf-8"))),
           "app": HTML_APP["app"]}
    assert module_errors(doc)


def test_an_app_module_renders_its_top_level_layout():
    """pages/dashboard.py renders module.layout for an app; the schema now says so (1.5 required one
    page and did not allow layout at all, so no valid 1.5 app could show anything)."""
    app = {"schema_version": "1.0", "module_id": "solo", "module_type": "app", "label": "Solo",
           "service_dependencies": [], "lambdas": [],
           "layout": [{"id": "hello", "position": {"row": 0, "order": 0, "width": 12},
                       "block": {"type": "markdown", "config": {"content": "Hello"}}}]}
    assert module_errors(app) == []
    assert module_errors({k: v for k, v in app.items() if k != "layout"})            # nothing to render
    two = {**app, "pages": [{"page_id": "a", "label": "A", "layout": []}, {"page_id": "b", "label": "B", "layout": []}]}
    assert module_errors(two)
    for service in ("standalone_service", "background_service"):
        assert module_errors({**app, "module_type": service, "lambdas": [HTML_APP["lambdas"][0]]})


@pytest.mark.parametrize("path", fixtures("module_1_5"), ids=os.path.basename)
def test_1_5_modules_still_validate(path):
    assert module_errors(json.load(open(path, encoding="utf-8"))) == []


# -------------------------------------------------------------------------- dashboard schema --
def tile(**block):
    return {"id": "mail", "position": {"row": 0, "order": 0, "width": 12}, "block": block}


def test_an_html_app_tile_validates():
    ok = {"name": "x", "layout": [tile(type="html_app", config={"module_id": "mailapp", "height": "80vh",
                                                               "params": ["run", "region"]})]}
    assert dashboard_errors(ok) == []


@pytest.mark.parametrize("change", [
    {"block": {"type": "html_app", "config": {}}},
    {"block": {"type": "html_app", "config": {"module_id": "Mail-App"}}},
    {"block": {"type": "html_app", "config": {"module_id": "mailapp", "height": "calc(100vh)"}}},
    {"block": {"type": "html_app", "config": {"module_id": "mailapp", "params": ["bad name"]}}},
    {"block": {"type": "html_app", "config": {"module_id": "mailapp", "html": "<p>"}}},
    {"exec": {"type": "lambda", "module_id": "mailapp", "lambda_index": 0}},     # the app runs its own ops
    {"exec": {"type": "athena"}, "query": {"sql": "select 1"}},
])
def test_what_an_html_app_tile_may_not_be(change):
    t = {**tile(type="html_app", config={"module_id": "mailapp"}), **change}
    assert dashboard_errors({"name": "x", "layout": [t]}), change


def test_raw_html_sandbox_is_in_the_schema():
    t = tile(type="raw_html", config={"html": "<p>x</p>", "sandbox": "allow-scripts allow-popups allow-forms"})
    assert dashboard_errors({"name": "x", "layout": [t]}) == []
    t["block"]["config"]["sandbox"] = ["allow-scripts"]
    assert dashboard_errors({"name": "x", "layout": [t]})
    sandbox = DASHBOARD_SCHEMA["$defs"]["block_raw_html"]["properties"]["config"]["properties"]["sandbox"]
    from stratabi.blocks.raw_html import DEFAULT_SANDBOX
    assert sandbox["default"] == DEFAULT_SANDBOX


def test_the_table_class_name_claims_no_fixed_default():
    class_name = DASHBOARD_SCHEMA["$defs"]["block_table"]["properties"]["config"]["properties"]["className"]
    assert "default" not in class_name and "follows the app theme" in class_name["description"]


@pytest.mark.parametrize("path", fixtures("dashboard_1_13"), ids=os.path.basename)
def test_1_13_dashboards_still_validate_and_render(path, monkeypatch):
    doc = json.load(open(path, encoding="utf-8"))
    assert dashboard_errors(doc) == []
    doc["_dashboard_key"] = "fixture"
    rows = d.build_dashboard_grid(doc)
    assert len(rows) == len({t["position"]["row"] for t in doc["layout"]})
    assert d._page_params(doc) == {"hours": [0, 100], "note": None, "site": "all"}
    grid = d.render_dashboard_grid(doc)
    assert json.loads(grid.kw["data-strata-params"])["site"] == "all"


@pytest.mark.parametrize("path", fixtures("module_1_5"), ids=os.path.basename)
def test_1_5_modules_still_render(path, monkeypatch):
    module = json.load(open(path, encoding="utf-8"))
    monkeypatch.setattr(d, "load_module_json", lambda mid: module)
    _stubs.stub_ctx("url")
    cfg, controls = d._load_dashboard_config(f"/dashboard/apps/{module['module_id']}", None, None, "", None, "u", {}, {})
    if module["module_type"] in ("standalone_service", "background_service"):
        assert cfg.get("layout", []) == []                  # nothing to render (as before this change)
        return
    assert cfg["_dashboard_key"].startswith(module["module_id"])
    d.build_dashboard_grid(cfg)
    if module["module_type"] == "multi_page_app":
        assert cfg["layout"] == d._apply_card_style(module["pages"][0]["layout"], "match")
