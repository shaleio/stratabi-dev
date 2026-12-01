"""Markdown with basic HTML in a real browser: every hostile fixture (tests/markdown_html_fixtures.py),
rendered by a real Dash app through MarkdownBlock, must run no script and request nothing outside
the app's own origin, even when every element is hovered, focused and clicked.

Needs Playwright for Python and a Chromium-family browser: the installed Chrome or Edge, or
Playwright's own Chromium (python -m playwright install chromium). Skipped when either is missing,
or when the real Dash is not installed. Run it on its own:

    python -m pytest tests/test_markdown_html_browser.py -v
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

PAGE_TIMEOUT_MS = 120_000


# ---------------------------------------------------------------------------
# the app (runs in a child process, so it always gets the real Dash, never the test stand-ins)
# ---------------------------------------------------------------------------
def _fixture_sources():
    import markdown_html_fixtures as fx

    sources = list(fx.OWASP + fx.MUTATION + fx.CLOBBER + fx.CLASS_INJECTION)
    for url in fx.BAD_URLS:
        quoted = url.replace('"', "&quot;")
        sources += [f"<a href=\"{quoted}\">a</a>", f"<a href={url}>b</a>", f"[c]({url})", f"<{url}>",
                    f"<img src=\"{quoted}\" alt=\"i\">", f"![d]({url})"]
    for uri in fx.BAD_IMAGES:
        sources += [f"<img src=\"{uri}\" alt=\"bad\">", f"![bad]({uri})"]
    sources += [fx.deep(200, "div"), fx.deep(200, "details"), fx.deep(60, "table")]
    # Something that must survive, so the page is known to have rendered real content.
    sources.append("<div class=\"md-callout-ok\">rendered <b>ok</b> "
                   f"<img src=\"{fx.PNG}\" alt=\"canary\"> <a href=\"https://example.com/\">out</a></div>")
    return sources


def _serve(port: int, assets: str, control: bool = False) -> None:
    sys.path[:0] = [HERE, ROOT]
    import dash
    from dash import html

    import markdown_html_fixtures as fx
    from stratabi.blocks.markdown import MarkdownBlock

    def block(config, result=None):
        try:
            return MarkdownBlock(config={"html": "basic", **config}, result=result).render()
        except ValueError as exc:
            return html.Div(f"refused: {exc}")

    cases = [block({"content": source}) for source in _fixture_sources()]
    try:
        import numpy  # noqa: F401  (templates read their row through core.binder)

        cases.append(block({"template": fx.TEMPLATE}, dict(fx.TEMPLATE_DATA)))
        cases += [block({"template": "<div class=\"md-callout-bad\">{v}</div> <abbr title=\"{v}\">a</abbr>"},
                        {"v": value}) for value in fx.OWASP + fx.MUTATION]
    except ImportError:
        pass
    if control:
        # The negative control: components that bypass the sanitizer, to prove this test sees a leak.
        cases += [html.Img(src=f"https://{fx.XSS_HOST}/control.png"),
                  html.Iframe(srcDoc="<script>parent.alert('control')</script>"),
                  html.Div("data attribute", **{"data-control": "1"})]

    app = dash.Dash(__name__, assets_folder=assets, serve_locally=True, update_title=None)
    app.layout = html.Div([
        html.Div([html.Div(case, className="fixture") for case in cases], id="fixtures"),
        html.Div(str(len(cases)), id="ready"),
    ])
    app.run(host="127.0.0.1", port=port, debug=False)


# ---------------------------------------------------------------------------
# the test
# ---------------------------------------------------------------------------
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_port(port: int, proc, timeout: float = 90) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"the fixture app exited ({proc.returncode})")
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.25)
    raise RuntimeError("the fixture app did not start")


def _launch(playwright):
    errors = []
    for channel in ("chrome", "msedge", None):
        try:
            return playwright.chromium.launch(channel=channel, headless=True) if channel else \
                playwright.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001 - try the next browser
            errors.append(f"{channel or 'bundled chromium'}: {str(exc).splitlines()[0]}")
    pytest.skip("no Chromium-family browser for Playwright: " + "; ".join(errors))


# Every way a payload could announce that it ran. Payloads call alert()/confirm()/prompt() or set
# window.__xss; dialogs are also caught by Playwright in case the hooks are bypassed.
INIT_SCRIPT = """
(() => {
  window.__xss_hits = [];
  for (const name of ['alert', 'confirm', 'prompt', 'print']) {
    window[name] = function () { window.__xss_hits.push(name); };
  }
  let flag = 0;
  Object.defineProperty(window, '__xss', {get() { return flag; }, set(v) { flag = v; window.__xss_hits.push('__xss'); }});
})();
"""

# Hover, focus and click everything the fixtures produced (links are not clicked: an outbound link
# opening is allowed behaviour, and is a request by design). Toggling <details> fires its events too.
POKE_SCRIPT = """
() => {
  const root = document.getElementById('fixtures');
  const kinds = ['pointerover', 'pointerenter', 'mouseover', 'mouseenter', 'mousemove', 'mousedown',
                 'mouseup', 'focusin', 'animationstart', 'transitionend', 'toggle', 'load', 'error'];
  let n = 0;
  for (const el of root.querySelectorAll('*')) {
    for (const kind of kinds) el.dispatchEvent(new Event(kind, {bubbles: true}));
    if (typeof el.focus === 'function') el.focus();
    if (!el.closest('a')) { el.click(); el.dispatchEvent(new MouseEvent('dblclick', {bubbles: true})); }
    n += 1;
  }
  return n;
}
"""

# What the rendered DOM may contain inside the fixtures.
AUDIT_SCRIPT = """
() => {
  const root = document.getElementById('fixtures');
  const allowedTags = new Set(%s);
  const problems = [];
  const linkOk = /^(https?:\\/\\/[^\\/\\\\]|mailto:.|\\/(?![\\/\\\\]))/i;
  const imgOk = /^data:image\\/(png|jpeg|gif|webp);base64,[A-Za-z0-9+\\/]+=*$/i;
  for (const el of root.querySelectorAll('.fixture *')) {
    const tag = el.tagName.toLowerCase();
    if (!allowedTags.has(tag)) problems.push('tag ' + tag);
    for (const attr of el.attributes) {
      const name = attr.name.toLowerCase();
      if (name === 'data-dash-is-loading') continue;
      const ok = name === 'class' || (tag === 'a' && ['href', 'target', 'rel', 'title'].includes(name))
        || (tag === 'img' && ['src', 'alt', 'title'].includes(name))
        || (['td', 'th'].includes(tag) && ['colspan', 'rowspan'].includes(name))
        || (['col', 'colgroup'].includes(tag) && name === 'span') || (tag === 'ol' && name === 'start')
        || (tag === 'details' && name === 'open') || (tag === 'abbr' && name === 'title');
      if (!ok) problems.push(tag + '[' + name + ']');
    }
    if (tag === 'a' && el.hasAttribute('href')) {
      if (!linkOk.test(el.getAttribute('href'))) problems.push('href ' + el.getAttribute('href'));
      if (el.getAttribute('target') !== '_blank' || el.getAttribute('rel') !== 'noopener noreferrer nofollow')
        problems.push('link without target/rel');
    }
    if (tag === 'img' && !imgOk.test(el.getAttribute('src') || '')) problems.push('img ' + el.getAttribute('src'));
    for (const cls of el.classList) if (!%s.includes(cls)) problems.push('class ' + cls);
  }
  return {problems: problems.slice(0, 50), elements: root.querySelectorAll('.fixture *').length,
          blocks: root.querySelectorAll('.stratabi-md-html').length, hits: window.__xss_hits,
          canary: !!root.querySelector('.md-callout-ok img[alt="canary"][src^="data:image/png"]')};
}
"""


def _run_page(tmp_path, control: bool = False) -> dict:
    """Serve the fixtures, drive a browser over them, and return everything it saw."""
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        probe = subprocess.run([sys.executable, "-c", "import dash, nh3, markdown_it; print(dash.__version__)"],
                               capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:  # pragma: no cover
        pytest.skip(f"cannot start a child Python: {exc}")
    if probe.returncode != 0:
        pytest.skip("the browser test needs the real dash, nh3 and markdown-it-py installed")

    sys.path[:0] = [HERE, ROOT]
    from stratabi.blocks import markdown_html as mh

    assets = tmp_path / "assets"
    assets.mkdir()
    for name in ("main.css", "markdown-html.css"):
        shutil.copy(os.path.join(ROOT, "stratabi", "assets", name), assets / name)

    port = _free_port()
    origin = f"http://127.0.0.1:{port}"
    log = open(tmp_path / "app.log", "w", encoding="utf-8")
    argv = [sys.executable, os.path.abspath(__file__), "--serve", str(port), str(assets)] + (["control"] if control else [])
    proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, cwd=ROOT)
    seen = {"offsite": [], "dialogs": [], "popups": [], "console": []}
    try:
        _wait_for_port(port, proc)
        with sync_api.sync_playwright() as playwright:
            browser = _launch(playwright)
            context = browser.new_context()

            def route(r):
                url = r.request.url
                if url.startswith(origin + "/") or url.startswith("data:") or url == "about:srcdoc":
                    r.continue_()
                else:
                    seen["offsite"].append(url)
                    r.abort()

            context.route("**/*", route)
            page = context.new_page()
            page.on("popup", lambda p: seen["popups"].append(p.url))
            page.add_init_script(INIT_SCRIPT)
            page.on("dialog", lambda d: (seen["dialogs"].append(d.message), d.dismiss()))
            page.on("console", lambda m: seen["console"].append(m.text))
            page.on("request", lambda r: None if (r.url.startswith(origin + "/") or r.url.startswith("data:")
                                                   or r.url == "about:srcdoc") else seen["offsite"].append(r.url))

            page.goto(origin + "/", wait_until="load", timeout=PAGE_TIMEOUT_MS)
            page.wait_for_selector("#ready", timeout=PAGE_TIMEOUT_MS)
            page.wait_for_selector(".md-callout-ok img[alt=canary]", timeout=PAGE_TIMEOUT_MS)
            seen["poked"] = page.evaluate(POKE_SCRIPT)
            for _ in range(40):
                page.keyboard.press("Tab")
            page.mouse.move(5, 5)
            for _ in range(20):
                page.mouse.wheel(0, 200)
                page.mouse.move(300, 300)
            page.wait_for_timeout(1500)

            tags = sorted(mh.TAGS | {"div"})
            classes = sorted(mh.CLASSES | {"stratabi-md", "stratabi-md-html"})
            seen.update(page.evaluate(AUDIT_SCRIPT % (json.dumps(tags), json.dumps(classes))))
            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:  # pragma: no cover
            proc.kill()
        log.close()
    seen["dialogs"] = seen["dialogs"] + [h for h in seen.pop("hits") or []]
    return seen


def test_hostile_fixtures_run_no_script_and_load_nothing(tmp_path):
    seen = _run_page(tmp_path)
    assert seen["canary"], "the page did not render the known-good fixture"
    assert seen["blocks"] > 100 and seen["poked"] > 100, seen
    assert not seen["dialogs"], f"script ran: {seen['dialogs'][:10]}"
    assert not seen["offsite"], f"requests left the app's origin: {seen['offsite'][:10]}"
    assert not seen["popups"], f"a window opened: {seen['popups'][:5]}"
    assert not seen["problems"], seen["problems"]
    leaks = [m for m in seen["console"] if "javascript:" in m.lower()]
    assert not leaks, leaks


def test_the_browser_check_sees_a_leak(tmp_path):
    # The negative control: three components that bypass the sanitizer must each be caught, or the
    # test above proves nothing.
    seen = _run_page(tmp_path, control=True)
    assert seen["canary"]
    assert "alert" in seen["dialogs"] or "control" in seen["dialogs"], seen["dialogs"]
    assert any("xss.invalid/control.png" in u for u in seen["offsite"]), seen["offsite"]
    assert any(p.startswith(("tag iframe", "img https://xss.invalid")) for p in seen["problems"]), seen["problems"]
    assert any("data-control" in p for p in seen["problems"]), seen["problems"]


if __name__ == "__main__" and len(sys.argv) in (4, 5) and sys.argv[1] == "--serve":
    _serve(int(sys.argv[2]), sys.argv[3], control=sys.argv[4:] == ["control"])
