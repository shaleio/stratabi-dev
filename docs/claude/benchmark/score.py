"""Score dashboards (and module manifests) a coding agent produced, for docs/claude/benchmark.

    python docs/claude/benchmark/score.py bench/t1 bench/t2 ...     # folders or files
    python docs/claude/benchmark/score.py bench --markdown           # one table row per dashboard

Per dashboard: schema errors (the packaged JSON Schema), the design-lint score and its error and
warning counts, and four rubric checks, each "pass", "FAIL (<why>)" or "n/a":

  controls  inputs in one stacked column, each labelled, with a default, and driving a tile
  plotly    theme_colors, a string height, margins, no figure title, axis titles on x/y charts,
            columns bound with "@" when the tile has data, a horizontal legend for several series
  markdown  plain: no HTML tags; "html": "basic": only md-* classes, no style or refused tags,
            data: images; both: no "# " headings, data numbers through a template
  html      no raw_html or html_app tile (any found is listed: each needs a stated reason, checked
            by hand); Markdown basic HTML is counted, not flagged

Module manifests (module.json) get a schema check only. Exit 0 always: this reports, it does not gate.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from stratabi.cli import _doc_kind, _schema_errors  # noqa: E402
from stratabi.core.design_lint import lint  # noqa: E402

_HTML_TAG = re.compile(r"<\s*/?\s*[a-zA-Z][^>]*>")
_H1 = re.compile(r"(^|\n)#\s")
_XY_TRACES = {"scatter", "scattergl", "bar", "histogram", "box", "violin", "heatmap", "line", "area"}
_INPUTS = {"input_select", "input_range", "input_text"}


def _text(value) -> str:
    return "\n".join(value) if isinstance(value, list) else (value if isinstance(value, str) else "")


def _has_ref(obj) -> bool:
    if isinstance(obj, str):
        return obj.startswith("@")
    if isinstance(obj, dict):
        return any(_has_ref(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_ref(v) for v in obj)
    return False


def check_controls(tiles: list) -> str:
    inputs = [t for t in tiles if t.get("block", {}).get("type") in _INPUTS]
    if not inputs:
        return "n/a"
    problems = []
    rails = {(t.get("position", {}).get("row"), t.get("position", {}).get("stack")) for t in inputs}
    if len(rails) > 1 or None in {s for _, s in rails}:
        problems.append("inputs not in one stacked column")
    used = set()
    for t in tiles:
        used |= {str(x) for x in t.get("triggered_by") or []}
        params = (t.get("query") or {}).get("params") or {}
        used |= {str(v) for v in params.values()} if isinstance(params, dict) else set()
    for t in inputs:
        cfg = t.get("block", {}).get("config", {})
        if not (t.get("title") or cfg.get("label")):
            problems.append(f"{t.get('id')}: no label")
        if t["block"]["type"] != "input_text" and cfg.get("value") is None:
            problems.append(f"{t.get('id')}: no default value")
        if cfg.get("input_id") not in used and t.get("id") not in used:
            problems.append(f"{t.get('id')}: drives no tile")
    return "pass" if not problems else "FAIL (" + "; ".join(problems[:4]) + ")"


def check_plotly(tiles: list) -> str:
    charts = [t for t in tiles if t.get("block", {}).get("type") in ("plotly", "plotly_resampler")]
    if not charts:
        return "n/a"
    problems = []
    for t in charts:
        cfg = t["block"].get("config", {})
        fig = cfg.get("figure") or {}
        layout, data = fig.get("layout") or {}, fig.get("data") or []
        tid = t.get("id")
        if cfg.get("theme_colors") is not True:
            problems.append(f"{tid}: no theme_colors")
        if not (isinstance(cfg.get("height"), str) and cfg["height"].endswith("px")):
            problems.append(f"{tid}: height not a px string")
        if "margin" not in layout:
            problems.append(f"{tid}: no margin")
        title = layout.get("title")
        if title and (not isinstance(title, dict) or title.get("text")):
            problems.append(f"{tid}: figure title (the card title is the title)")
        types = {str(d.get("type", "scatter")) for d in data if isinstance(d, dict)}
        if types & _XY_TRACES and "heatmap" not in types:
            ax = [layout.get("xaxis", {}).get("title"), layout.get("yaxis", {}).get("title")]
            if not any(ax):
                problems.append(f"{tid}: no axis titles")
        if t.get("exec") and not _has_ref(data):
            problems.append(f"{tid}: has data but binds no '@' column")
        series = len(data) > 1 or any(isinstance(d, dict) and d.get("split_by") for d in data)
        if series and (layout.get("legend") or {}).get("orientation") != "h":
            problems.append(f"{tid}: several series, legend not horizontal")
    return "pass" if not problems else "FAIL (" + "; ".join(problems[:4]) + ")"


def _basic_html_problems(tid, text) -> list:
    """Markdown with "html": "basic": only the tags and classes the renderer's sanitizer keeps
    (stratabi/blocks/markdown_html.py), no style or event handlers, data: images only."""
    from stratabi.blocks.markdown_html import CLASSES, TAGS

    out = []
    if re.search(r"\sstyle\s*=", text, re.I):
        out.append(f"{tid}: style attribute (use the md-* classes)")
    if re.search(r"\son[a-z]+\s*=", text, re.I):
        out.append(f"{tid}: event handler attribute")
    dropped = sorted({tag.lower() for tag in re.findall(r"<\s*([a-zA-Z][a-zA-Z0-9]*)", text)} - set(TAGS))
    if dropped:
        out.append(f"{tid}: <{dropped[0]}> is not basic HTML (the renderer drops it)")
    for classes in re.findall(r"class\s*=\s*[\"']([^\"']*)[\"']", text, re.I):
        bad = [c for c in classes.split() if c not in CLASSES]
        if bad:
            out.append(f"{tid}: class {bad[0]!r} is not an md-* class")
    for src in re.findall(r"<img[^>]*\ssrc\s*=\s*[\"']([^\"']*)", text, re.I):
        if not src.startswith("data:image/"):
            out.append(f"{tid}: image not a data: URI")
    return out


def check_markdown(tiles: list, findings: list) -> str:
    notes = [t for t in tiles if t.get("block", {}).get("type") == "markdown"]
    if not notes:
        return "n/a"
    problems = []
    for t in notes:
        cfg = t["block"].get("config", {})
        text = _text(cfg.get("content")) + "\n" + _text(cfg.get("template"))
        if cfg.get("html") == "basic":
            problems += _basic_html_problems(t.get("id"), text)
        elif _HTML_TAG.search(text):
            problems.append(f"{t.get('id')}: HTML tag in plain Markdown (shown as text; opt in with \"html\": \"basic\")")
        if _H1.search(text):
            problems.append(f"{t.get('id')}: '# ' heading")
    for f in findings:
        if f["code"] in ("markdown.data_ignored", "kpi.static_number"):
            problems.append(f"{f.get('tile')}: {f['code']}")
    return "pass" if not problems else "FAIL (" + "; ".join(problems[:4]) + ")"


def check_html(tiles: list) -> str:
    """raw_html and html_app tiles need a stated reason (checked by hand); Markdown basic HTML is the
    preferred Extend for formatting and is only counted."""
    html = [t.get("id") for t in tiles if t.get("block", {}).get("type") in ("raw_html", "html_app")]
    basic = sum(1 for t in tiles if t.get("block", {}).get("type") == "markdown"
                and (t["block"].get("config") or {}).get("html") == "basic")
    note = f" ({basic} Markdown basic HTML)" if basic else ""
    if not html:
        return "pass" + note
    return f"REVIEW ({len(html)} raw_html/html_app: {', '.join(map(str, html))}){note}"


def score_dashboard(doc: dict) -> dict:
    tiles = [t for t in doc.get("layout") or [] if isinstance(t, dict)]
    result = lint(doc)
    findings = result["findings"]
    return {
        "schema_errors": len(_schema_errors(doc)),
        "lint": result["score"],
        "lint_errors": sum(f["severity"] == "error" for f in findings),
        "lint_warnings": sum(f["severity"] == "warning" for f in findings),
        "tiles": len(tiles),
        "controls": check_controls(tiles),
        "plotly": check_plotly(tiles),
        "markdown": check_markdown(tiles, findings),
        "html": check_html(tiles),
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("paths", nargs="+")
    p.add_argument("--markdown", action="store_true", help="Print a Markdown table.")
    args = p.parse_args(argv)
    rows = []
    for target in args.paths:
        path = Path(target)
        files = sorted(path.rglob("*.json")) if path.is_dir() else [path]
        for f in files:
            if ".venv" in f.parts or "node_modules" in f.parts:
                continue
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                rows.append({"file": str(f), "error": f"not JSON: {exc}"})
                continue
            kind = _doc_kind(doc, f)
            if kind == "dashboard":
                rows.append({"file": str(f), **score_dashboard(doc)})
            elif kind == "module":
                rows.append({"file": str(f), "module_schema_errors": len(_schema_errors(doc, "module"))})
    if args.markdown:
        print("| File | Schema errors | Lint | Lint err/warn | Controls | Plotly | Markdown | HTML |")
        print("|---|---|---|---|---|---|---|---|")
        for r in rows:
            if "lint" in r:
                print(f"| {r['file']} | {r['schema_errors']} | {r['lint']} | {r['lint_errors']}/"
                      f"{r['lint_warnings']} | {r['controls']} | {r['plotly']} | {r['markdown']} | {r['html']} |")
            elif "module_schema_errors" in r:
                print(f"| {r['file']} (module) | {r['module_schema_errors']} | | | | | | |")
            else:
                print(f"| {r['file']} | {r['error']} | | | | | | |")
    else:
        print(json.dumps(rows, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
