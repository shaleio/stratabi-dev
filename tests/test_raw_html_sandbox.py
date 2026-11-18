"""Raw HTML stays in its sandbox whatever a dashboard says: no null sandbox, no
allow-same-origin together with allow-scripts, no navigating the app. Only the operator can allow
trusted embeds (STRATABI_RAW_HTML_TRUSTED). Run with pytest or `python tests/test_raw_html_sandbox.py`."""
import os
import sys

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
import _stubs  # noqa: E402

_stubs.install()
import pytest  # noqa: E402

from stratabi.blocks.raw_html import RawHTMLBlock, effective_sandbox  # noqa: E402


@pytest.fixture(autouse=True)
def untrusted(monkeypatch):
    monkeypatch.delenv("STRATABI_RAW_HTML_TRUSTED", raising=False)


def frame(sandbox=..., **cfg):
    config = {"html": "<script>parent.document.cookie</script>", **cfg}
    if sandbox is not ...:
        config["sandbox"] = sandbox
    return RawHTMLBlock(config=config).render()


def tokens(f):
    return set(f.sandbox.split())


def test_the_default_runs_script_in_a_null_origin():
    assert tokens(frame()) == {"allow-scripts", "allow-popups"}


def test_a_dashboard_cannot_escape_the_sandbox():
    assert frame(None).sandbox == "allow-scripts allow-popups"                         # null used to remove it
    assert "allow-same-origin" not in tokens(frame("allow-scripts allow-same-origin"))   # the escape pair
    assert "allow-same-origin" not in tokens(frame("allow-same-origin allow-scripts allow-forms"))
    assert tokens(frame("allow-scripts allow-top-navigation allow-top-navigation-by-user-activation")) == {"allow-scripts"}
    assert frame(42).sandbox == "allow-scripts allow-popups"                          # nonsense -> the default


def test_a_dashboard_can_still_tighten_or_adjust():
    assert frame("").sandbox == ""                                                    # no script at all
    assert tokens(frame("allow-scripts allow-forms allow-downloads")) == {"allow-scripts", "allow-forms", "allow-downloads"}
    assert tokens(frame("allow-same-origin")) == {"allow-same-origin"}               # no script: harmless
    assert tokens(frame("allow-scripts allow-popups allow-popups-to-escape-sandbox")) == {
        "allow-scripts", "allow-popups", "allow-popups-to-escape-sandbox"}           # links that open real pages


def test_the_operator_can_allow_trusted_embeds(monkeypatch):
    monkeypatch.setenv("STRATABI_RAW_HTML_TRUSTED", "true")
    assert not hasattr(frame(None), "sandbox")
    assert frame("allow-scripts allow-same-origin").sandbox == "allow-scripts allow-same-origin"
    assert effective_sandbox("allow-scripts allow-popups") == "allow-scripts allow-popups"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
