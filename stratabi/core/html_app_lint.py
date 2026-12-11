"""The html_app lint behind `stratabi lint <module dir>`: an embedded app and the native tiles it drives
through the app bridge (window.StrataApp), read from the module folder as it is.

An html_app's front end runs in a sandboxed frame with no network. `StrataApp.setParam(name, value)`
sets a page input the app tile declares in `config.params`, and every tile that lists the name in
`triggered_by` with `load.mode` "input" re-runs; `StrataApp.call(op, args)` runs an operation declared
in module.json `app.operations` on one of the module's own Lambdas. Each mistake below is silent until the
module is installed: StrataBI refuses the setParam, the tile never re-runs, the call is refused, the
request is blocked, the installer refuses a changed copy of a published version. The references are the
example modules (samples/modules/engine-health, reservoir-lab, vibration-lab); docs/claude/scientific-apps.md
is the guide.

    rule                 severity          what it finds
    app-package          error             app.entry names no package, block.json is not "kind": "app" with that entry, or an asset or file type the installer refuses
    param-undeclared     error / warning   setParam("x") that no app tile declares and no input control owns (warning when
                                           the module has no page with its app tile); onParam of an unknown name (warning)
    param-unwired        warning / info    a declared param no tile lists in triggered_by (info when the app only reads it)
    trigger-load-mode    warning           a tile triggered by an app param whose load.mode is not "input"
    op-undeclared        error             call("x") that app.operations does not list
    op-unknown-function  error             an operation whose function_id is not one of lambdas[]
    op-no-schema         warning           an operation without input_schema
    op-not-handled       warning           an operation no Lambda source names (dispatch on event["app"]["op"])
    op-computed          info              calls whose op is computed, so not checked
    network              error / warning   fetch, XMLHttpRequest, WebSocket, EventSource, sendBeacon, dynamic import,
                                           remote src/href/url(); warning inside a bundled library or for a URL literal
    frame-policy         error             a package page that does not begin <!doctype html><html><head>: anything
                                           before <head> (a script, text, a "<head" in an attribute) runs before the
                                           frame's no-network policy where StrataBI puts it after <head>
    frame-navigation     error / warning   the frame navigating, opening a window or submitting a form: location
                                           assignments, location.assign/replace, window.open, form.submit(),
                                           <meta http-equiv="refresh">, target="_blank" / "_top"; warning inside a
                                           bundled library
    licence              error / warning   a vendored library with no licence notice anywhere (error), or none that
                                           ships in the app package (warning)
    version              error / warning   app files changed while block.json kept a version a git release tag already
                                           published (error); the block version raised, the module's not (warning)
    harness              warning           nothing renders the app locally with a bridge (run_local.py --app, a stub)
    theme                info              the app never reads StrataApp.theme

The two frame rules apply to every block package a module ships, not only an app's (`stratabi lint`
runs them on any module folder with blocks/<block>/block.json): a block's or app's frame must not be able to
send its data out. StrataBI Platform 1.9.2 enforces it in the browser (the policy is
the frame document's first element; the page's frame-src stops the frame navigating; the sandbox stops
windows and forms); the lint shows the author what will be refused.

The scan strips comments, so prose that names StrataApp.setParam("x") is not a call, and it matches a
bridge call through any name the app gives window.StrataApp (`const App = window.StrataApp`; a minified
bundle's `var sn=window.StrataApp`) and through one-line wrappers (`function call(op, a) { return
App.call(op, a) }`). Nothing is run and nothing leaves the machine: git is read for release tags.
Dependency-free (standard library only).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Optional

MAX_FILE = 4 * 1024 * 1024          # bigger than any package file StrataBI accepts (2 MB)
SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__", ".terraform", ".layers", "dist",
             ".pytest_cache", ".mypy_cache", ".ruff_cache"}
CODE_EXT = {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"}
TEXT_EXT = CODE_EXT | {".html", ".htm", ".css"}
APP_SOURCE_DIRS = ("app-src", "app", "frontend", "web", "ui")
HARNESS_DIRS = ("tests", "test", "scripts", "tools", "harness", "local", "dev")
VENDOR_DIRS = {"vendor", "vendors", "third_party", "third-party", "external", "lib", "libs", "deps"}
INPUT_BLOCKS = ("input_select", "input_range", "input_text", "dropdown")
BRIDGE_KINDS = ("setParam", "onParam", "call", "watch", "download", "theme", "openExternal", "navigate", "resize", "copy")


# ---------------------------------------------------------------- reading JavaScript, HTML and CSS
_STRINGS = {"'": re.compile(r"'(?:[^'\\\n]|\\.)*'?", re.S), '"': re.compile(r'"(?:[^"\\\n]|\\.)*"?', re.S),
            "`": re.compile(r"`(?:[^`\\]|\\.)*`?", re.S)}
_REGEX = re.compile(r"/(?:[^/\\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[A-Za-z]*")
_SPECIAL = re.compile(r"[\"'`/]")
_REGEX_AFTER_WORD = {"return", "typeof", "instanceof", "in", "of", "new", "delete", "void", "throw", "case", "do",
                     "else", "yield", "await"}
_REGEX_AFTER_CHAR = set("(,=:[!&|?{};+-*%<>~^")


def _regex_may_start(out: list) -> bool:
    for chunk in reversed(out):
        s = chunk.rstrip()
        if not s:
            continue
        c = s[-1]
        if c in _REGEX_AFTER_CHAR:
            return True
        m = re.search(r"[A-Za-z_$][\w$]*$", s)
        return bool(m) and m.group(0) in _REGEX_AFTER_WORD
    return True


def strip_js(src: str, blank_strings: bool = False) -> str:
    """The code without its comments; strings and regular expressions kept (or blanked to "" with
    `blank_strings`, for finding calls in code only), newlines kept so line numbers still hold."""
    out: list[str] = []
    i, n = 0, len(src)
    while i < n:
        m = _SPECIAL.search(src, i)
        if not m:
            out.append(src[i:])
            break
        j = m.start()
        out.append(src[i:j])
        c = src[j]
        if c in _STRINGS:
            k = _STRINGS[c].match(src, j).end()
            text = src[j:k]
            out.append(c + c + "\n" * text.count("\n") if blank_strings else text)
            i = k
            continue
        nxt = src[j + 1] if j + 1 < n else ""
        if nxt == "/":
            k = src.find("\n", j)
            i = n if k < 0 else k
            continue
        if nxt == "*":
            k = src.find("*/", j + 2)
            k = n if k < 0 else k + 2
            out.append("\n" * src.count("\n", j, k) or " ")
            i = k
            continue
        rx = _REGEX.match(src, j) if _regex_may_start(out) else None
        if rx:
            out.append(src[j:rx.end()])
            i = rx.end()
            continue
        out.append("/")
        i = j + 1
    return "".join(out)


_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.S | re.I)
_STYLE = re.compile(r"<style\b[^>]*>(.*?)</style\s*>", re.S | re.I)
_REMOTE = r"(?:(?:https?|wss?):)?//[A-Za-z0-9][^\"'\s>)]*"
_TAG_URL = re.compile(r"<([A-Za-z][\w-]*)\b[^>]*?\s(src|href|action|poster|srcset|data|formaction)\s*=\s*[\"']?\s*(" + _REMOTE + ")", re.I)
_CSS_URL = re.compile(r"(?:url\(\s*[\"']?\s*|@import\s+[\"'])\s*(" + _REMOTE + ")", re.I)


def _blank(text: str) -> str:
    """Same length and lines, nothing to match."""
    return re.sub(r"[^\n]", " ", text)


def read_parts(path: Path, text: str) -> list[tuple[str, str, int]]:
    """[(kind, text, first line)] — a script, a page's markup (comments blanked) and its inline scripts and
    styles, or a style sheet."""
    ext = path.suffix.lower()
    if ext in CODE_EXT:
        return [("js", text, 1)]
    if ext == ".css":
        return [("css", re.sub(r"/\*.*?\*/", lambda m: _blank(m.group(0)), text, flags=re.S), 1)]
    if ext not in (".html", ".htm"):
        return []
    html = _HTML_COMMENT.sub(lambda m: _blank(m.group(0)), text)
    parts: list[tuple[str, str, int]] = []
    for m in _SCRIPT.finditer(html):
        if not re.search(r"\bsrc\s*=", m.group(1), re.I) and not re.search(r"type\s*=\s*[\"']?(?:application/json|text/template)", m.group(1), re.I):
            parts.append(("js", m.group(2), html.count("\n", 0, m.start(2)) + 1))
    for m in _STYLE.finditer(html):
        parts.append(("css", re.sub(r"/\*.*?\*/", lambda x: _blank(x.group(0)), m.group(1), flags=re.S), html.count("\n", 0, m.start(1)) + 1))
    markup = _SCRIPT.sub(lambda m: m.group(0)[: m.start(2) - m.start(0)] + _blank(m.group(2)) + m.group(0)[m.end(2) - m.start(0):], html)
    markup = _STYLE.sub(lambda m: _blank(m.group(0)), markup)
    parts.insert(0, ("html", markup, 1))
    return parts


def is_bundle(path: Path, text: str) -> bool:
    """A file a bundler or a library wrote (a minified line, a licence banner), not code the developer
    edits: what it carries may be a library's, so its findings are advice."""
    if re.search(r"[.-]min\.(?:js|css)$", path.name, re.I):
        return True
    if re.search(r"/\*[*!]?[\s*]*@license|/\*!", text):
        return True
    return any(len(line) > 3000 for line in text.splitlines())


# ---------------------------------------------------------------- the project
def _walk(root: Path, exts: set) -> list[Path]:
    out: list[Path] = []
    if not root.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.suffix.lower() in exts:
                try:
                    if p.stat().st_size <= MAX_FILE:
                        out.append(p)
                except OSError:
                    continue
    return out


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _rel(project: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(project.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _line(text: str, at: int, first: int = 1) -> int:
    return first + text.count("\n", 0, at)


class Finding(dict):
    """{rule, severity, file, line, message}."""

    def __init__(self, rule: str, severity: str, message: str, file: str = "", line: int = 0):
        super().__init__(rule=rule, severity=severity, file=file, line=line, message=message)

    def where(self) -> str:
        return f"{self['file']}:{self['line']}" if self["file"] and self["line"] else self["file"]


# ---------------------------------------------------------------- bridge calls in the app's code
_ALIAS = re.compile(r"([A-Za-z_$][\w$]*)\s*=\s*(?:(?:window|globalThis|self)\s*\.\s*)?StrataApp\b(?!\s*\.)")
_LITERAL = r"(?:\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'|`([^`$\\]*)`)"


def bridge_calls(code: str, first: int = 1) -> list[dict]:
    """Every StrataApp call in comment-free code: {kind, name (a literal first argument, else None), at, line}.

    setParam / onParam match on any receiver (no library has them); call and the rest only on StrataApp
    or a name the code gives it, and through one-line wrappers whose first parameter is passed on."""
    aliases = {"StrataApp"} | {m.group(1) for m in _ALIAS.finditer(code)}
    recv = "(?:" + "|".join(re.escape(a) for a in sorted(aliases)) + ")"
    out: list[dict] = []
    seen: set = set()

    def add(kind: str, m: re.Match, name: Optional[str], at: Optional[int] = None) -> None:
        at = m.start() if at is None else at          # the method name's position: two patterns, one call
        if at in seen:
            return
        seen.add(at)
        out.append({"kind": kind, "name": name, "at": at, "line": _line(code, at, first)})

    def literal(m: re.Match, group: int) -> Optional[str]:
        for g in (group, group + 1, group + 2):
            if m.group(g) is not None:
                return m.group(g)
        return None

    any_recv = re.compile(r"\.\s*(setParam|onParam)\s*\(\s*(?:" + _LITERAL + r")?")
    for m in any_recv.finditer(code):
        add(m.group(1), m, literal(m, 2), m.start(1))
    named = re.compile(r"(?<![\w$])" + recv + r"\s*\.\s*(" + "|".join(BRIDGE_KINDS) + r")\s*\(\s*(?:" + _LITERAL + r")?")
    for m in named.finditer(code):
        add(m.group(1), m, literal(m, 2), m.start(1))
    # wrappers: function NAME(p, …) { … App.call(p … }  ·  const NAME = (p, …) => App.call(p …
    wrap = re.compile(r"function\s+([A-Za-z_$][\w$]*)\s*\(\s*([A-Za-z_$][\w$]*)[^)]*\)\s*\{[^{}]*?" + recv +
                      r"\s*\.\s*(call|setParam|onParam)\s*\(\s*\2\b|"
                      r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\(\s*([A-Za-z_$][\w$]*)[^)]*\)|"
                      r"([A-Za-z_$][\w$]*))\s*=>\s*\{?[^{};]*?" + recv + r"\s*\.\s*(call|setParam|onParam)\s*\(\s*(?:\5|\6)\b")
    wrappers: dict[str, str] = {}
    wrapped_at: set = set()
    for m in wrap.finditer(code):
        name, kind = (m.group(1), m.group(3)) if m.group(1) else (m.group(4), m.group(7))
        wrappers[name] = kind
        inner = code.rfind(kind, m.start(), m.end())
        wrapped_at.add(inner)
    for name, kind in wrappers.items():
        for m in re.finditer(r"(?<![\w$.])" + re.escape(name) + r"\s*\(\s*(?:" + _LITERAL + r")?", code):
            if re.search(r"function\s+$", code[max(0, m.start() - 12):m.start()]):
                continue
            add(kind, m, literal(m, 1))
    # the wrapper's own inner call passes a variable on: it is not a computed call of its own
    return [c for c in out if not (c["name"] is None and any(abs(c["at"] - w) < 40 for w in wrapped_at))]


def _app_files(project: Path, block_dir: Path) -> tuple[list[Path], list[Path]]:
    """(the package's files, first-party app source outside it: app-src/, app/src/ … without vendor/)."""
    package = _walk(block_dir, TEXT_EXT)
    source: list[Path] = []
    for d in APP_SOURCE_DIRS:
        root = project / d
        if root.is_dir() and root.resolve() != block_dir.resolve():
            source += [p for p in _walk(root, TEXT_EXT) if not (VENDOR_DIRS & set(p.relative_to(root).parts[:-1]))
                       and not is_bundle(p, _read(p))]
    return package, source


# ---------------------------------------------------------------- the module's pages and operations
def _app_pages(module: dict) -> list[tuple[str, list]]:
    """[(where, layout)] of every page of this module that shows its own app tile."""
    mid = str(module.get("module_id") or "")
    pages = []
    app = module.get("app") if isinstance(module.get("app"), dict) else {}
    if isinstance(app.get("layout"), list):
        pages.append(("app.layout", app["layout"]))
    for i, p in enumerate(module.get("pages") or []):
        if isinstance(p, dict) and isinstance(p.get("layout"), list):
            pages.append((f"pages[{i}] ({p.get('page_id') or p.get('id') or i})", p["layout"]))
    if isinstance(module.get("layout"), list):
        pages.append(("layout", module["layout"]))

    def ours(t) -> bool:
        b = t.get("block") if isinstance(t, dict) else None
        return isinstance(b, dict) and b.get("type") == "html_app" and \
            str((b.get("config") or {}).get("module_id") or mid) == mid
    return [(w, [t for t in lay if isinstance(t, dict)]) for w, lay in pages if any(ours(t) for t in lay if isinstance(t, dict))]


def _params(tile: dict) -> list[str]:
    params = ((tile.get("block") or {}).get("config") or {}).get("params")
    return [p for p in params if isinstance(p, str)] if isinstance(params, list) else []


def _page_facts(layout: list, mid: str) -> dict:
    apps = [t for t in layout if (t.get("block") or {}).get("type") == "html_app"
            and str(((t.get("block") or {}).get("config") or {}).get("module_id") or mid) == mid]
    declared = {p: t.get("id") for t in apps for p in _params(t)}
    owned = {str(((t.get("block") or {}).get("config") or {}).get("input_id") or t.get("id"))
             for t in layout if (t.get("block") or {}).get("type") in INPUT_BLOCKS}
    app_ids = {t.get("id"): _params(t) for t in apps if t.get("id")}
    followers: dict[str, list] = {}
    for t in layout:
        if t in apps:
            continue
        names = t.get("triggered_by") if isinstance(t.get("triggered_by"), list) else []
        for n in names:
            for p in app_ids.get(n, [n]):
                followers.setdefault(p, []).append(t)
    return {"apps": apps, "declared": declared, "owned": owned, "followers": followers}


# What stratactl accepts in an app package: assets are served as one of these types; the package may also hold
# its entry page and notices.
_ASSET_TYPES = frozenset({"js", "css", "json", "png", "jpg", "jpeg", "gif", "webp", "svg", "woff", "woff2", "ttf"})
_PACKAGE_TYPES = _ASSET_TYPES | {"html", "htm", "md", "txt"}

# ---------------------------------------------------------------- licences
_BANNER = re.compile(r"/\*[*!]?(?:(?!\*/).){0,600}?(?:@license|@preserve|\(c\)|©|copyright|licen[cs]e)(?:(?!\*/).){0,600}?\*/", re.S | re.I)
_NOTICE_NAME = re.compile(r"^(?:licen[cs]e|notice|copying|third[_-]?party)", re.I)


def _key(name: str) -> str:
    """A library's name as notices spell it: lowercase letters and digits, no ".js" ("Three.js" -> three)."""
    first = re.split(r"[\s/@]+", str(name).strip().lstrip("@"))[0] if str(name).strip() else ""
    first = re.sub(r"(?i)[.-]?(?:module|esm|umd|iife|cjs|global|bundle|prod|production|min)\b", "", first)
    k = re.sub(r"[^a-z0-9]", "", first.lower())
    return re.sub(r"js$", "", k) if len(k) > 4 else k


def _banner_names(text: str) -> list[str]:
    names = []
    for m in _BANNER.finditer(text):
        body = m.group(0)
        n = re.search(r"@license\s+([A-Za-z][\w.\-]*)", body) or re.search(r"/\*!\s*([A-Za-z@][\w.\-/]*)", body) or \
            re.search(r"(?i)copyright\s+(?:\(c\)\s*|©\s*)?[\d\s,\-–]*([A-Za-z][\w.\-]*(?:\s[A-Za-z][\w.\-]*){0,2}?)"
                      r"(?:\s+(?:authors|contributors|inc\.?|ltd\.?|llc|and)\b|\s*[\n*,]|$)", body)
        if n and _key(n.group(1)) and _key(n.group(1)) not in ("the", "all", "this", "mit", "license", "licence", "spdx"):
            names.append(n.group(1))
    return names


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _vendor_dirs(root: Path) -> list[Path]:
    out = []
    for dirpath, dirnames, _ in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        if Path(dirpath).name in VENDOR_DIRS:
            out.append(Path(dirpath))
    return out


# ---------------------------------------------------------------- versions already published
def _git(args: list[str], cwd: Path, timeout: int = 20) -> Optional[subprocess.CompletedProcess]:
    try:
        return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None


def _tag_reference(project: Path, block_dir: Path) -> Optional[dict]:
    """The newest release tag reachable from HEAD that holds this app package: its block and module
    versions, and whether the package is the same now (the working tree, untracked files included)."""
    top = _git(["rev-parse", "--show-toplevel"], project)
    if not top or top.returncode != 0 or not top.stdout.strip():
        return None
    root = Path(top.stdout.strip())
    try:
        rel = block_dir.resolve().relative_to(root.resolve()).as_posix()
        mod_rel = (project / "module.json").resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None
    tags = _git(["tag", "--merged", "HEAD", "--sort=-creatordate"], root)
    for tag in ((tags.stdout.split() if tags and tags.returncode == 0 else [])[:30]):
        shown = _git(["show", f"{tag}:{rel}/block.json"], root)
        if not shown or shown.returncode != 0:
            return None                       # older tags do not have the package either
        try:
            block_version = str(json.loads(shown.stdout).get("version") or "")
        except ValueError:
            return None
        mod = _git(["show", f"{tag}:{mod_rel}"], root)
        try:
            module_version = str(json.loads(mod.stdout).get("version") or "") if mod and mod.returncode == 0 else ""
        except ValueError:
            module_version = ""
        diff = _git(["diff", "--quiet", tag, "--", rel], root)
        extra = _git(["ls-files", "--others", "--exclude-standard", "--", rel], root)
        same = bool(diff and diff.returncode == 0) and not (extra and extra.stdout.strip())
        return {"where": f"release tag {tag}", "block_version": block_version, "module_version": module_version, "same": same}
    return None


# ---------------------------------------------------------------- the lint
# ---------------------------------------------------------------- the frame rules: no data out of a frame
_ATTR = r"(?:\s+[A-Za-z_:][-\w:.]*(?:\s*=\s*(?:\"[^\"<>]*\"|'[^'<>]*'|[^\s\"'<>=`]+))?)"
# A package page begins with these and nothing else: whitespace and comments only between them.
_PAGE_START = re.compile(r"\A﻿?\s*(?:<!doctype\s+html\s*>\s*)?(?:<html" + _ATTR + r"*\s*>\s*)?<head" + _ATTR + r"*\s*>",
                         re.I)
_NAV_JS = re.compile(
    r"(?P<assign>(?:(?<![\w$.])(?:window|self|top|parent|globalThis|document|frames)\s*\.\s*|(?<![\w$.]))"
    r"location\s*(?:\.\s*(?:href|search|pathname|host|hostname|protocol|port)\s*)?=(?!=))"
    r"|(?P<call>(?:(?<![\w$.])(?:window|self|top|parent|globalThis|document)\s*\.\s*|(?<![\w$.]))"
    r"location\s*\.\s*(?:assign|replace)\s*\()"
    r"|(?P<open>(?<![\w$.])(?:window|self|top|parent|globalThis)\s*\.\s*open\s*\()"
    r"|(?P<submit>\.\s*(?:submit\s*\(\s*\)|requestSubmit\s*\())")
_DECLARED = re.compile(r"\b(?:var|let|const)\s+$")
_REFRESH = re.compile(r"<meta\b[^>]*\bhttp-equiv\s*=\s*[\"']?\s*refresh\b", re.I)
_TARGET = re.compile(r"<(a|area|form|base)\b[^>]*\btarget\s*=\s*[\"']?\s*(_blank|_top|_parent|_new)\b", re.I)


def frame_findings(project: Path, block_dir: Path, entry_file: str, files: list[Path], texts: dict,
                   *, app: bool) -> list[Finding]:
    """The frame rules for one package (an app's or a block's): its entry page begins with <!doctype
    html><html><head>, and nothing in it navigates the frame, opens a window or submits a form. StrataBI
    Platform 1.9.2 refuses each of these in the browser."""
    found: list[Finding] = []
    who = "the app's frame" if app else "a block's frame"
    instead = (" Open a link with StrataApp.openExternal(url) (its host in app.open_external_hosts), a StrataBI page "
               "with StrataApp.navigate(path)." if app else " A block shows its data; links belong in a markdown tile.")
    entry = block_dir / entry_file if entry_file else None
    if entry is not None and entry.is_file():
        page = _HTML_COMMENT.sub(lambda m: _blank(m.group(0)), texts.get(entry) or _read(entry))
        if not _PAGE_START.match(page):
            found.append(Finding("frame-policy", "error", f"{entry.name} must begin <!doctype html><html><head>, with "
                                 "nothing else before <head> (comments aside): StrataBI puts the frame's no-network "
                                 "policy there, ahead of everything the page loads. Move what comes before it into <head> or <body>.",
                                 _rel(project, entry), 1))
    for p in files:
        rel, bundled = _rel(project, p), is_bundle(p, texts.get(p) or _read(p))
        per_file: list[Finding] = []
        for kind, text, first in read_parts(p, texts.get(p) or _read(p)):
            if kind == "js":
                bare = strip_js(text, blank_strings=True)
                for m in _NAV_JS.finditer(bare):
                    if m.group("assign") and _DECLARED.search(bare[max(0, m.start() - 12):m.start()]):
                        continue                                  # a variable of its own named location
                    what = {"assign": "assigns location (navigates the frame)",
                            "call": "location.assign / location.replace (navigates the frame)",
                            "open": "window.open (opens a window)",
                            "submit": "submits a form"}[m.lastgroup]
                    per_file.append(Finding("frame-navigation", "warning" if bundled else "error",
                                            f"{what}: {who} cannot navigate, open a window or submit a form, so its "
                                            "data cannot leave in a URL: StrataBI Platform refuses it (the page's frame-src, the "
                                            "frame's sandbox)." + instead +
                                            (" In a bundled library this may be code the app never runs: make sure it "
                                             "does not." if bundled else ""), rel, _line(bare, m.start(), first)))
            elif kind == "html":
                for m in _REFRESH.finditer(text):
                    per_file.append(Finding("frame-navigation", "error", f'<meta http-equiv="refresh">: {who} cannot '
                                            "navigate; StrataBI Platform refuses the redirect." + instead, rel,
                                            _line(text, m.start(), first)))
                for m in _TARGET.finditer(text):
                    per_file.append(Finding("frame-navigation", "warning", f'<{m.group(1).lower()} target="{m.group(2)}">: '
                                            f"{who} cannot open a window or leave the frame, so it does nothing." + instead,
                                            rel, _line(text, m.start(), first)))
        if len(per_file) > 3:
            rest = len(per_file) - 3
            per_file = per_file[:3] + [Finding("frame-navigation", max((f["severity"] for f in per_file[3:]), key=_rank),
                                               f"and {rest} more navigation(s) in this file.", rel)]
        found += per_file
    return found


def block_packages(project: Path) -> list[tuple[Path, dict]]:
    """[(blocks/<block>/, its block.json)] for every block package a module folder ships."""
    root = Path(project) / "blocks"
    out = []
    if root.is_dir():
        for d in sorted(root.iterdir()):
            manifest = _json(d / "block.json") if d.is_dir() else None
            if isinstance(manifest, dict):
                out.append((d, manifest))
    return out


def lint_blocks(project: Path) -> Optional[list[Finding]]:
    """The frame rules for a module folder's block packages (an html_app's own app package is in lint());
    None when the folder ships no other block package."""
    project = Path(project)
    module = _json(project / "module.json")
    app = module.get("app") if isinstance(module, dict) and isinstance(module.get("app"), dict) else {}
    app_block = str(app.get("entry") or "").partition("/")[0] if (isinstance(module, dict) and (
        module.get("module_type") == "html_app" or app)) else ""
    packages = [(d, m) for d, m in block_packages(project) if d.name != app_block]
    if not packages:
        return None
    found: list[Finding] = []
    for block_dir, manifest in packages:
        files = _walk(block_dir, TEXT_EXT)
        texts = {p: _read(p) for p in files}
        found += frame_findings(project, block_dir, str(manifest.get("entry") or ""), files, texts,
                                app=manifest.get("kind") == "app")
    return found


def lint(project: Path) -> Optional[list[Finding]]:
    """Every finding for an html_app project; None when the project is not an html_app module."""
    module = _json(project / "module.json")
    if not isinstance(module, dict):
        return None
    app = module.get("app")
    if module.get("module_type") != "html_app" and not isinstance(app, dict):
        return None
    app = app if isinstance(app, dict) else {}
    mid = str(module.get("module_id") or project.name)
    found: list[Finding] = []

    # -- the package
    entry = str(app.get("entry") or "")
    block, _, entry_file = entry.partition("/")
    block_dir = project / "blocks" / block if block else None
    if not entry or not entry_file:
        found.append(Finding("app-package", "error", 'module.json app.entry must be "<block>/<file>", e.g. "app/index.html" '
                             "(the package under blocks/<block>/).", "module.json"))
        return found
    manifest = _json(block_dir / "block.json") if block_dir.is_dir() else None
    if manifest is None:
        found.append(Finding("app-package", "error", f"app.entry names blocks/{block}/, which has no readable block.json: "
                             "the front end is a block package (block.json \"kind\": \"app\", its entry and assets).", "module.json"))
        return found
    if manifest.get("kind") != "app":
        found.append(Finding("app-package", "error", f'blocks/{block}/block.json needs "kind": "app": StrataBI refuses an '
                             "app package that is not one.", f"blocks/{block}/block.json"))
    if manifest.get("entry") != entry_file:
        found.append(Finding("app-package", "error", f"app.entry names {entry_file}, but blocks/{block}/block.json's entry "
                             f"is {manifest.get('entry')!r}: they must match.", f"blocks/{block}/block.json"))

    # The installer (stratactl) serves an asset only as one of these types, and refuses any other file in the
    # package; a licence or notice file belongs under licenses/, named by a third_party entry, not in assets.
    for i, a in enumerate(manifest.get("assets") or []):
        if isinstance(a, str) and a.rsplit(".", 1)[-1].lower() not in _ASSET_TYPES:
            found.append(Finding("app-package", "error", f"assets[{i}] is {a}: an asset must be one of "
                                 f"{', '.join('.' + t for t in sorted(_ASSET_TYPES))}, or the install fails. A licence "
                                 "or notice file goes under licenses/ with a block.json third_party entry.",
                                 f"blocks/{block}/block.json"))
    for f in sorted(block_dir.rglob("*")):
        if f.is_file() and f.suffix.lstrip(".").lower() not in _PACKAGE_TYPES:
            found.append(Finding("app-package", "error", f"{f.name}: the installer refuses a {f.suffix or 'extensionless'} "
                                 "file in an app package (move it out of blocks/" + block + "/, or rename a notice "
                                 "to .txt under licenses/).", _rel(project, f)))

    package, source = _app_files(project, block_dir)
    texts = {p: _read(p) for p in package + source}
    calls: list[dict] = []
    for p in package + source:
        for kind, text, first in read_parts(p, texts[p]):
            if kind == "js":
                for c in bridge_calls(strip_js(text), first):
                    c["file"] = _rel(project, p)
                    calls.append(c)

    # -- params
    pages = _app_pages(module)
    facts = [(where, _page_facts(layout, mid)) for where, layout in pages]
    set_names = {c["name"] for c in calls if c["kind"] == "setParam" and c["name"]}
    read_names = {c["name"] for c in calls if c["kind"] == "onParam" and c["name"]}
    declared_any = {p for _, f in facts for p in f["declared"]}
    owned_any = {p for _, f in facts for p in f["owned"]}
    reported: set = set()
    for c in calls:
        if c["kind"] not in ("setParam", "onParam") or not c["name"] or (c["kind"], c["name"]) in reported:
            continue
        name = c["name"]
        if name in declared_any or name in owned_any:
            continue
        reported.add((c["kind"], name))
        if c["kind"] == "onParam":
            found.append(Finding("param-undeclared", "warning", f'the app listens to "{name}" (onParam), but no page input '
                                 "has that name: it only ever sees null. Declare it in the app tile's config.params or "
                                 "use the input control's input_id.", c["file"], c["line"]))
        elif not facts:
            found.append(Finding("param-undeclared", "warning", f'the app sets "{name}", but no page of this module shows '
                                 "its app tile: on /dashboard/apps/<id> StrataBI refuses setParam for a name the page does "
                                 'not declare. Give module.json "app" a "layout" whose html_app tile lists it '
                                 f'("config": {{"params": ["{name}"]}}) with the tiles it drives.', c["file"], c["line"]))
        else:
            found.append(Finding("param-undeclared", "error", f'the app sets "{name}" (setParam), but no app tile declares '
                                 f"it in config.params and no input control owns it ({', '.join(w for w, _ in facts)}): "
                                 "StrataBI refuses it and no tile re-runs. Add it to the app tile's config.params.",
                                 c["file"], c["line"]))
    for where, f in facts:
        for p in f["declared"]:
            follow = f["followers"].get(p, [])
            if not follow:
                if p in read_names and p not in set_names:
                    found.append(Finding("param-unwired", "info", f'"{p}" ({where}) is read by the app only (onParam): '
                                         "no tile follows it. Fine when the URL or another control sets it.", "module.json"))
                else:
                    what = "the app sets it" if p in set_names else "the app neither sets nor reads it"
                    found.append(Finding("param-unwired", "warning", f'"{p}" is declared on the app tile ({where}) and {what}, '
                                         f'but no tile lists it in triggered_by: nothing re-runs when it changes. Add "{p}" '
                                         '(or the app tile\'s id) to the triggered_by of the tiles it drives, with "load": '
                                         '{"mode": "input"}, or drop it.', "module.json"))
                continue
            for t in follow:
                mode = (t.get("load") or {}).get("mode") if isinstance(t.get("load"), dict) else None
                if mode != "input" and t.get("exec"):
                    found.append(Finding("trigger-load-mode", "warning", f'tile {t.get("id")} ({where}) follows "{p}" but its '
                                         f'load.mode is {mode or "load_once (the default)"!r}: give it "load": {{"mode": '
                                         '"input"} so it re-runs each time the app sets the value.', "module.json"))
                    break

    # -- operations
    ops = [o for o in (app.get("operations") or []) if isinstance(o, dict)]
    declared_ops = {str(o.get("op")): o for o in ops if o.get("op")}
    functions = {str(f.get("function_id")) for f in (module.get("lambdas") or []) if isinstance(f, dict) and f.get("function_id")}
    for c in calls:
        if c["kind"] == "call" and c["name"] and c["name"] not in declared_ops and ("op", c["name"]) not in reported:
            reported.add(("op", c["name"]))
            found.append(Finding("op-undeclared", "error", f'the app calls "{c["name"]}", which module.json app.operations '
                                 'does not list: StrataBI refuses it. Declare it: {"op": "' + c["name"] + '", "function_id": '
                                 '<a lambdas[].function_id>, "mode": "sync" | "async", "input_schema": {…}}.', c["file"], c["line"]))
    computed = [c for c in calls if c["kind"] == "call" and not c["name"]]
    if computed:
        found.append(Finding("op-computed", "info", f"{len(computed)} StrataApp.call(…) with a computed op: not checked "
                             "against app.operations (a literal op, or a one-line wrapper called with one, is).",
                             computed[0]["file"], computed[0]["line"]))
    lambda_src = [p for p in _walk(project / "src", {".py", ".js", ".mjs", ".ts"})]
    lambda_text = "\n".join(_read(p) for p in lambda_src)
    for o in ops:
        op = str(o.get("op") or "")
        fid = str(o.get("function_id") or "")
        if fid and fid not in functions:
            found.append(Finding("op-unknown-function", "error", f'operation "{op}" names function_id "{fid}", which is not '
                                 f"in module.json lambdas[] ({', '.join(sorted(functions)) or 'none'}): StrataBI cannot "
                                 "run it.", "module.json"))
        if "input_schema" not in o:
            found.append(Finding("op-no-schema", "warning", f'operation "{op}" has no input_schema: any object reaches the '
                                 'Lambda. Declare the args ({"type": "object", "additionalProperties": false, '
                                 '"properties": {…}}), with patterns for ids.', "module.json"))
        if op and lambda_src and not re.search(r"[\"']" + re.escape(op) + r"[\"']", lambda_text):
            found.append(Finding("op-not-handled", "warning", f'no Lambda source under src/ names the operation "{op}": '
                                 'dispatch on event["app"]["op"], check the args, write the JSON to '
                                 "status_context.result_s3_key and fail an unknown op.", "module.json"))

    # -- network
    hosts = [h for h in (app.get("open_external_hosts") or []) if isinstance(h, str)]

    def allowed_host(url: str) -> bool:
        host = re.sub(r"^(?:[a-z]+:)?//", "", url, flags=re.I).split("/")[0].split(":")[0].lower()
        return any(host == h or (h.startswith("*.") and host.endswith(h[1:])) for h in hosts)

    net_api = re.compile(r"(?<![\w$.])(fetch)\s*\(|(?:\b(?:window|self|globalThis)\s*\.\s*)(fetch)\s*\(|"
                         r"\b(XMLHttpRequest|WebSocket|EventSource|sendBeacon|importScripts)\b|(?<![\w$.])(import)\s*\(")
    url_literal = re.compile(r"[\"'`]((?:https?|wss?):)?//([A-Za-z0-9][\w.-]*\.[A-Za-z]{2,}|localhost)(?::\d+)?[^\"'`\s]*[\"'`]")
    namespaces = re.compile(r"//www\.w3\.org/|//purl\.org/|//ns\.adobe\.com/|//schemas\.")
    for p in package + source:
        rel, bundled = _rel(project, p), is_bundle(p, texts[p])
        per_file: list[Finding] = []
        for kind, text, first in read_parts(p, texts[p]):
            if kind == "js":
                code, bare = strip_js(text), strip_js(text, blank_strings=True)
                for m in net_api.finditer(bare):
                    api = next(g for g in m.groups() if g)
                    what = "a dynamic import(), which fetches code" if api == "import" else api
                    per_file.append(Finding("network", "warning" if bundled else "error",
                                            f"{what}: the app frame has no network (connect-src 'none'), so it fails. Ask the "
                                            "module through StrataApp.call(op, args) instead" +
                                            (" (in a bundled library this may be code the app never runs: make sure it does not)"
                                             if bundled else "") + ".", rel, _line(bare, m.start(), first)))
                for m in url_literal.finditer(code):
                    url = m.group(0)[1:-1]
                    if namespaces.search(url):
                        continue
                    before = code[max(0, m.start() - 40):m.start()]
                    if re.search(r"openExternal\s*\(\s*$", before):
                        if not allowed_host(url):
                            per_file.append(Finding("network", "warning", f"openExternal({url[:80]}): its host is not in "
                                                    "module.json app.open_external_hosts, so StrataBI will not open it.",
                                                    rel, _line(code, m.start(), first)))
                        continue
                    if re.search(r"\.(?:src|href)\s*=\s*$", before):
                        per_file.append(Finding("network", "error", f"loads {url[:80]} at run time: the frame has no network. "
                                                "Bundle the file into the package.", rel, _line(code, m.start(), first)))
                    elif not bundled:
                        per_file.append(Finding("network", "warning", f"the URL {url[:80]} cannot be reached from the app "
                                                "frame. A link opens with StrataApp.openExternal (its host in "
                                                "app.open_external_hosts); data comes through StrataApp.call.",
                                                rel, _line(code, m.start(), first)))
            elif kind == "html":
                for m in _TAG_URL.finditer(text):
                    tag, url = m.group(1).lower(), m.group(3)
                    if tag == "a":
                        per_file.append(Finding("network", "warning", f"<a href=\"{url[:80]}\">: the frame cannot open "
                                                "links. Use a button that calls StrataApp.openExternal(url), with the host "
                                                "in app.open_external_hosts.", rel, _line(text, m.start(), first)))
                    elif tag not in ("script", "link"):          # the block package check refuses those two already
                        per_file.append(Finding("network", "error", f"<{tag} {m.group(2)}=\"{url[:80]}\">: the frame has no "
                                                "network. Ship the file in the package and name it relatively.",
                                                rel, _line(text, m.start(), first)))
            elif kind == "css":
                for m in _CSS_URL.finditer(text):
                    per_file.append(Finding("network", "warning" if bundled else "error", f"the style sheet loads "
                                            f"{m.group(1)[:80]}: the frame has no network. Ship the font or image in the "
                                            "package (a relative url()).", rel, _line(text, m.start(), first)))
        if len(per_file) > 3:
            rest = len(per_file) - 3
            per_file = per_file[:3] + [Finding("network", max((f["severity"] for f in per_file[3:]), key=_rank),
                                               f"and {rest} more network use(s) in this file.", rel)]
        found += per_file

    # -- the frame: its policy first, no navigation, window or form
    found += frame_findings(project, block_dir, entry_file, package + source, texts, app=True)

    # -- licences
    tp_files, tp_names = set(), set()
    for t in (manifest.get("third_party") or []):
        if isinstance(t, dict):
            tp_names.add(_key(t.get("name", "")))
            tp_files.update(f for f in (t.get("files") or []) if isinstance(f, str))
    pkg_all = [p for p in sorted(block_dir.rglob("*")) if p.is_file()]
    pkg_notices = "".join(_norm(p.name) + _norm(_read(p)[:20000]) for p in pkg_all
                          if _NOTICE_NAME.match(p.name) or "licenses" in p.relative_to(block_dir).parts[:-1])
    banners: set = set()
    libs: dict[str, dict] = {}
    for p in pkg_all:
        rel_pkg = p.relative_to(block_dir).as_posix()
        if p.suffix.lower() not in (".js", ".mjs", ".css"):
            continue
        text = texts.get(p) if p in texts else _read(p)
        for n in _banner_names(text):
            banners.add(_key(n))
        vendored = bool(VENDOR_DIRS & set(p.relative_to(block_dir).parts[:-1]))
        minified = bool(re.search(r"[.-]min\.(?:js|css)$", p.name, re.I))
        if (vendored or minified) and rel_pkg not in tp_files:
            if minified and not vendored:
                continue                          # the block package check asks for its third_party entry already
            libs.setdefault(_key(re.sub(r"(?i)[.-]min$", "", p.stem)), {"name": p.name, "file": f"{_rel(project, p)}", "in_package": True})
    src_notices = ""
    for d in APP_SOURCE_DIRS + ("",):
        root = project / d if d else project
        if not root.is_dir():
            continue
        for p in sorted(root.iterdir()):
            if p.is_file() and _NOTICE_NAME.match(p.name):
                src_notices += _norm(p.name) + _norm(_read(p)[:50000])
            if p.is_dir() and p.name == "licenses":
                src_notices += "".join(_norm(x.name) + _norm(_read(x)[:20000]) for x in p.rglob("*") if x.is_file())
        if not d:
            continue
        pkg_json = _json(root / "package.json") or {}
        for dep in (pkg_json.get("dependencies") or {}):
            libs.setdefault(_key(dep), {"name": dep, "file": _rel(project, root / "package.json"), "in_package": False})
        for vdir in _vendor_dirs(root):
            files = sorted(p for p in vdir.iterdir() if p.is_file())
            licences = [p for p in files if _NOTICE_NAME.match(p.name)]
            src_notices += "".join(_norm(p.name) + _norm(_read(p)[:50000]) for p in licences)
            # One LICENSE-<name> beside several files is one library (three.module.min.js, OrbitControls.js,
            # RoomEnvironment.js beside LICENSE-three are Three.js).
            named = [_key(re.sub(_NOTICE_NAME, "", p.stem).lstrip("-_. ")) for p in licences]
            named = [n for n in named if n]
            for p in files:
                if p in licences or p.suffix.lower() not in (".js", ".mjs", ".css", ".ts"):
                    continue
                own = _key(re.sub(r"(?i)[.-]min$", "", p.stem))
                key = next((n for n in named if own.startswith(n)), named[0] if len(named) == 1 else own)
                libs.setdefault(key, {"name": p.name, "file": _rel(project, p), "in_package": False})
    for k, lib in sorted(libs.items()):
        if not k:
            continue
        shipped = k in tp_names or k in banners or (k in pkg_notices)
        if shipped:
            continue
        if k in src_notices:
            if lib["in_package"] or package:
                found.append(Finding("licence", "warning", f"{lib['name']} is bundled into the app, but its licence notice "
                                     f"is only in the project, not in blocks/{block}/: the published package ships without it. "
                                     "Keep the library's licence comments in the bundle (esbuild --legal-comments=eof) or add a "
                                     "block.json third_party entry with its notice file (licenses/).", lib["file"]))
            continue
        found.append(Finding("licence", "error", f"{lib['name']} is vendored or bundled, but no licence notice for it is in "
                             f"the project: add one (block.json third_party with a notice under blocks/{block}/licenses/, and "
                             "a THIRD_PARTY_NOTICES.md entry).", lib["file"]))

    # -- versions already published
    block_version, module_version = str(manifest.get("version") or ""), str(module.get("version") or "")
    refs = [r for r in [_tag_reference(project, block_dir)] if r]
    for r in refs:
        if r["block_version"] == block_version and not r["same"]:
            found.append(Finding("version", "error", f"blocks/{block} changed since {r['where']} published it as {block} "
                                 f"{block_version}, and block.json still says {block_version}: published versions are "
                                 "immutable, so the stratactl installer refuses the changed copy. Raise block.json's "
                                 "version, and module.json's with it.", f"blocks/{block}/block.json"))
        elif r["block_version"] and r["block_version"] != block_version and r["module_version"] and r["module_version"] == module_version:
            found.append(Finding("version", "warning", f"{block} is {block_version} now ({r['block_version']} in {r['where']}), "
                                 f"but module.json's version is still {module_version}: raise it too, so an update installs "
                                 "the new app.", "module.json"))

    # -- a local harness
    harness = False
    exts = {".py", ".js", ".mjs", ".cjs", ".html", ".sh", ".ts"}
    places = [p for p in sorted(project.iterdir()) if p.is_file() and p.suffix.lower() in exts]
    for d in HARNESS_DIRS + APP_SOURCE_DIRS:
        places += _walk(project / d, exts)
    for p in places:
        text = _read(p)
        if re.search(r"install_app_locally|StrataApp\s*=\s*[{(A-Za-z]|strata_app_bridge", text) or \
                (p.name.startswith("run_local") and re.search(r"[\"']--app[\"']", text)):
            harness = True
            break
    if not harness:
        found.append(Finding("harness", "warning", "nothing in the module renders the app locally: follow the pattern of "
                             "samples/modules/engine-health (run_local.py --app, install_app_locally: the module row and "
                             "module.json, the app package in the external block registry, the handlers called in process), "
                             "which serves the real app with the real bridge, so setParam re-runs the tiles and call returns "
                             "the op's JSON. A smaller one stubs window.StrataApp (engine-health/tests/harness.py). Add one, "
                             "with pytest tests of each op's handler.", ""))

    # -- theme
    if package and not any(c["kind"] == "theme" for c in calls):
        found.append(Finding("theme", "info", "the app never reads StrataApp.theme: its colours will not follow the page's "
                             "theme (StrataApp.theme(fn) gives the tokens now and on every change).", f"blocks/{block}"))
    return found


def _rank(severity: str) -> int:
    return {"error": 2, "warning": 1, "info": 0}.get(severity, 0)


def sort_findings(found: list) -> list:
    """Errors first, then warnings, then notes; the order within a severity is kept."""
    return sorted(found, key=lambda f: -_rank(f["severity"]))


def is_html_app_module(path: Path) -> bool:
    """True for a folder whose module.json is an html_app module (module_type, or an app section)."""
    module = _json(Path(path) / "module.json")
    return isinstance(module, dict) and (module.get("module_type") == "html_app" or isinstance(module.get("app"), dict))
