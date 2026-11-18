"""Framing policy, Developer Edition: no restriction by default (editor preview panes frame the
local app), and STRATABI_FRAME_ANCESTORS restricts it when the app is served beyond loopback."""
import os
import sys

sys.path[:0] = [os.path.dirname(os.path.dirname(__file__))]
from stratabi.core.security_headers import apply_frame_policy  # noqa: E402


def headers_with(monkeypatch, value=None, **existing):
    if value is None:
        monkeypatch.delenv("STRATABI_FRAME_ANCESTORS", raising=False)
    else:
        monkeypatch.setenv("STRATABI_FRAME_ANCESTORS", value)
    headers = dict(existing)
    apply_frame_policy(headers)
    return headers


def test_no_restriction_by_default(monkeypatch):
    assert headers_with(monkeypatch) == {}


def test_self_restricts_to_the_apps_own_origin(monkeypatch):
    assert headers_with(monkeypatch, "'self'") == {"Content-Security-Policy": "frame-ancestors 'self'",
                                                   "X-Frame-Options": "SAMEORIGIN"}


def test_an_existing_policy_is_extended_not_replaced(monkeypatch):
    h = headers_with(monkeypatch, "'none'", **{"Content-Security-Policy": "default-src 'self';"})
    assert h["Content-Security-Policy"] == "default-src 'self'; frame-ancestors 'none'"
    assert h["X-Frame-Options"] == "DENY"


def test_a_value_that_could_split_a_header_is_ignored(monkeypatch):
    assert headers_with(monkeypatch, "'self'\r\nSet-Cookie: x=1") == {}
