"""?page=<page_id> on /dashboard/apps/<module> opens that tab first (as in StrataBI core).

A link that means one page of a module must land on that page; other ?name=value parameters already
set that page's inputs. An unknown page id falls back to the default, and a tab the person picks wins.
"""
import os
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import pytest  # noqa: E402

import stratabi.pages.dashboard as d  # noqa: E402

MODULE = {
    "module_id": "sample_app", "module_type": "multi_page_app", "label": "Sample app",
    "navigation_type": "tabs", "overrides": {"default_page": "overview"},
    "pages": [
        {"page_id": "overview", "label": "Overview", "layout": [
            {"id": "a", "position": {"row": 0, "order": 0, "width": 12},
             "block": {"type": "markdown", "config": {"content": "overview"}}}]},
        {"page_id": "review", "label": "Review", "layout": [
            {"id": "b", "position": {"row": 0, "order": 0, "width": 12},
             "block": {"type": "input_text", "config": {"input_id": "item_id"}}}]},
    ],
}


@pytest.fixture()
def module(monkeypatch):
    monkeypatch.setattr(d, "load_module_json", lambda mid: MODULE)
    _stubs.stub_ctx("url")


def _page(search, active=None):
    cfg, _ = d._load_dashboard_config("/dashboard/apps/sample_app", None, active, search, None, "u", {}, {})
    return cfg["_dashboard_key"].split("::")[-1]


@pytest.mark.parametrize("search, expected", [
    ("", "overview"),                                # the default page
    ("?page=review", "review"),                      # the link's page
    ("?page=review&item_id=item-1", "review"),       # with an input for that page
    ("?page=nope", "overview"),                      # unknown: the default
    ("?page=", "overview"),
])
def test_page_param_opens_that_tab_first(module, search, expected):
    assert _page(search) == expected


def test_a_tab_the_person_chose_wins_over_the_link(module):
    assert _page("?page=review", active="overview") == "overview"
