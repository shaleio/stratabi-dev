"""Embedded applications (module type html_app) and the host bridge (module schema 1.6.0).

An html_app module ships its own front end and lists the operations it may ask its module for:

    "module_type": "html_app",
    "app": {"entry": "app/index.html",
            "operations": [{"op": "state", "function_id": "ui_handler", "mode": "sync"},
                           {"op": "run",   "function_id": "api",        "mode": "async",
                            "input_schema": {"type": "object"}}],
            "open_external_hosts": ["*.studio.sagemaker.aws"]}

The front end is packaged and installed exactly like an external block (core/external_blocks.py;
`stratactl blocks publish`): the bundle's blocks/<block>/ directory with "kind": "app" in its block.json,
SHA-256 checked, 2 MB a file and 5 MB a package. Core shows it as one tile - filling
/dashboard/apps/<module_id>, or as an html_app block in any dashboard - in a frame with the same sandbox
as a block: `allow-scripts` only, so a null origin, and CSP connect-src 'none'. The app never touches the
network and never sees a cookie or a token.

The host bridge is the one way out. The page (assets/strata_app_bridge.js) hands the frame one
MessageChannel port (data/bridge/frame_client.js is the frame's side, window.StrataApp) and forwards
call / watch / download to POST /_strata/app/op on the app's own server, with the app's tile.

Developer Edition: the app runs on the developer's own machine, for one person, with no sign-in, no RBAC
and no tile seal (StrataBI Enterprise checks those three as well, between steps 1 and 2). The route checks,
in this order:

  1. CSRF             the X-Strata-App header and an Origin (or Referer) on this host; JSON only
  2. the tile         an html_app tile naming a module (the page sent it; nothing here seals tiles)
  3. the op           declared in this module's app.operations, answered by one of its own Lambdas
  4. the args         a JSON object, valid against the op's input_schema
  5. limits           256 KB a request (read before anything parses it), 1 MB a result, and a rate
                      limit (calls that invoke a Lambda, and requests of any kind)

and then runs the op as an ordinary tile run of the module's Lambda in your AWS account through
runner.execute_tile: the same event as a tile run (status_context, actor "anonymous"), plus
`app: {op, args}`. sync returns the JSON the Lambda wrote to status_context.result_s3_key; async returns
a run id that watch follows through the status table. There are no cross-module calls and no route per
module.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from stratabi.core import external_blocks

log = logging.getLogger("stratabi.html_app")

MODULE_TYPE = "html_app"
BLOCK_TYPE = "html_app"
APP_KIND = "app"
ROUTE = "/_strata/app/op"
CSRF_HEADER = "X-Strata-App"
SANDBOX = external_blocks.SANDBOX           # allow-scripts only: null origin, no popups, no navigation
MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
DEFAULT_HEIGHT = "600px"
PAGE_HEIGHT = "calc(100vh - 7rem)"
PAGE_TILE_ID = "app"

OP_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
FUNCTION_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
PARAM_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
ENTRY_RE = re.compile(r"^([a-z][a-z0-9_]{0,39})/([A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*\.html?)$")
HOST_RE = re.compile(r"^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
HEIGHT_RE = re.compile(r"^\d+(\.\d+)?(px|vh|rem|em)$")
RUN_RE = re.compile(r"^[0-9a-f]{64}$")
FILENAME_RE = re.compile(r"[^A-Za-z0-9._ -]")
KINDS = ("call", "watch", "download")

_CLIENT_JS = Path(__file__).resolve().parents[1] / "data" / "bridge" / "frame_client.js"


class AppError(ValueError):
    """Something an app (or its tile) cannot do. `status` and `code` go to the bridge; the message is
    shown to the person and says what is wrong without naming anything they may not see."""

    def __init__(self, message: str, status: int = 400, code: str = "refused"):
        super().__init__(message)
        self.status = status
        self.code = code


# --------------------------------------------------------------------------- #
# The module's manifest
# --------------------------------------------------------------------------- #
_modules: dict[str, tuple[float, dict]] = {}
_modules_lock = threading.Lock()


def _module_ttl() -> float:
    try:
        return max(0.0, float(os.getenv("STRATABI_HTML_APP_CACHE_SECONDS", "30")))
    except ValueError:
        return 30.0


def clear_cache() -> None:
    with _modules_lock:
        _modules.clear()
    _limiter.clear()


def load_module(module_id: str) -> dict:
    """module.json of an installed module (the bundled apps first, as the app page does). Cached briefly:
    every bridge request needs it."""
    if not (isinstance(module_id, str) and external_blocks.MODULE_RE.match(module_id)):
        raise AppError("This tile does not name an app module.", 400, "bad_tile")
    now = time.monotonic()
    with _modules_lock:
        hit = _modules.get(module_id)
        if hit and hit[0] > now:
            return hit[1]
    try:
        from stratabi.core.s3_loader import load_module_json
        module = load_module_json(module_id)
    except Exception as exc:  # noqa: BLE001 - not installed, unreadable
        log.warning("html_app: module %s could not be read (%s)", module_id, type(exc).__name__)
        raise AppError(f"The app module {module_id} is not installed.", 404, "no_module") from None
    if not isinstance(module, dict):
        raise AppError(f"The app module {module_id} is not installed.", 404, "no_module")
    with _modules_lock:
        _modules[module_id] = (now + _module_ttl(), module)
    return module


def app_spec(module: dict) -> dict:
    """The module's `app`, checked: {entry_block, entry_file, operations: {op: {...}}, hosts: [...]}."""
    label = module.get("label") or module.get("module_id") or "This module"
    if module.get("module_type") != MODULE_TYPE or not isinstance(module.get("app"), dict):
        raise AppError(f"{label} is not an embedded app (module_type html_app).", 404, "not_an_app")
    app = module["app"]
    match = ENTRY_RE.match(str(app.get("entry") or ""))
    if not match:
        raise AppError(f"{label}: app.entry must look like <block>/<file>.html.", 500, "bad_manifest")
    functions = [str((f or {}).get("function_id") or "") for f in module.get("lambdas") or [] if isinstance(f, dict)]
    operations = {}
    for item in app.get("operations") or []:
        if not isinstance(item, dict):
            continue
        op, fid, mode = item.get("op"), item.get("function_id"), item.get("mode")
        if not (isinstance(op, str) and OP_RE.match(op) and isinstance(fid, str) and FUNCTION_RE.match(fid)
                and mode in ("sync", "async")):
            continue
        if fid not in functions:
            continue                     # an op answered by no function of this module is not declared
        schema = item.get("input_schema")
        operations[op] = {"op": op, "function_id": fid, "mode": mode, "lambda_index": functions.index(fid),
                          "input_schema": schema if isinstance(schema, dict) else None,
                          "timeout": _timeout(module, fid)}
    hosts = [h for h in app.get("open_external_hosts") or [] if isinstance(h, str) and HOST_RE.match(h)]
    return {"entry_block": match.group(1), "entry_file": match.group(2), "operations": operations,
            "hosts": hosts[:20]}


def _timeout(module: dict, function_id: str) -> int:
    """A sync operation's budget: its function's timeout_seconds, else the install's sync timeout, at most
    the sync maximum (core/lambda_runner.py)."""
    from stratabi.core.lambda_runner import SYNC_TIMEOUT_MAX, sync_timeout_default

    for f in module.get("lambdas") or []:
        if isinstance(f, dict) and f.get("function_id") == function_id:
            try:
                return max(1, min(int(f.get("timeout_seconds") or sync_timeout_default()), SYNC_TIMEOUT_MAX))
            except (TypeError, ValueError):
                break
    return sync_timeout_default()


# --------------------------------------------------------------------------- #
# The app's document
# --------------------------------------------------------------------------- #
def load_app_package(module_id: str, spec: dict) -> external_blocks.Package:
    """The installed app package (the highest active version of its block), verified like any block."""
    ref = external_blocks.Ref(module_id, spec["entry_block"])
    package = external_blocks.load_package(external_blocks.find_row(ref))
    if package.manifest.get("kind") != APP_KIND:
        raise external_blocks.BlockError(f"{module_id}/{spec['entry_block']} is a block, not an app "
                                          "(its block.json needs \"kind\": \"app\"); reinstall the module.")
    if package.manifest.get("entry") != spec["entry_file"]:
        raise external_blocks.BlockError(f"{module_id}: app.entry names {spec['entry_file']}, but the installed "
                                          f"app package's entry is {package.manifest.get('entry')}; reinstall the module.")
    return package


_client_js: list[str] = []


def frame_client_js() -> str:
    """The frame's side of the bridge, as inlined into a frame (safe inside a <script> element)."""
    if not _client_js:
        text = _CLIENT_JS.read_text(encoding="utf-8")
        _client_js.append(re.sub(r"</(script)", r"<\\/\1", text, flags=re.I).replace("<!--", "<\\!--"))
    return _client_js[0]


def assemble(package: external_blocks.Package, module: dict, tile_id: str | None, nonce: str) -> str:
    """One self-contained HTML document for the app's sandboxed frame."""
    entry, data_uris = external_blocks._inline(package.entry, package)   # noqa: SLF001 - the same inlining as blocks
    look = external_blocks.theme()
    init = {
        "contract": external_blocks.CONTRACT,
        "instance": str(tile_id or ""),
        "app": {"module_id": package.module_id, "name": module.get("label") or package.manifest.get("name")
                or package.module_id, "version": package.version, "module_version": str(module.get("version") or "")},
        "theme": look,
        "assets": data_uris,
        "bridge": {"kind": "app", "nonce": nonce},
    }
    island = external_blocks._json_island(init)   # noqa: SLF001
    variables = "".join(f"--sb-{k}:{v};" for k, v in look["colors"].items()) + f"--sb-font:{look['font']};"
    head = (
        '<meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{external_blocks.CSP}">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<style>:root{{{variables}}}body{{color-scheme:{look['mode']}}}"
        "html,body{margin:0;padding:0;background:transparent;color:var(--sb-text);font-family:var(--sb-font)}</style>"
        f'<script type="application/json" id="stratabi-init">{island}</script>'
        f"<script>{frame_client_js()}</script>"
    )
    return external_blocks._with_head(entry, head)   # noqa: SLF001


def public_tile(tile: dict) -> dict:
    """The tile as the bridge sends it back (the page's own `_` annotations left out)."""
    return {k: v for k, v in tile.items() if isinstance(k, str) and not k.startswith("_")}


def _height(cfg: dict) -> str:
    h = cfg.get("height")
    if isinstance(h, (int, float)):
        h = f"{int(h)}px"
    return h.strip() if isinstance(h, str) and HEIGHT_RE.match(h.strip()) else DEFAULT_HEIGHT


def render_tile(tile: dict, dashboard_key: str | None, *, hidden_params=(), hidden_values=None,
                page: bool = False):
    """An html_app tile: the app's frame with its bridge attributes, plus a hidden input for each param
    the app publishes that no control on the page owns (so setParam has a component to set).
    hidden_values: {param: the value it starts with} (from the URL: a link such as ?run=<id> must reach
    the app and the tiles that name the param)."""
    from dash import dcc, html

    cfg = ((tile.get("block") or {}).get("config") or {}) if isinstance(tile.get("block"), dict) else {}
    module_id = cfg.get("module_id")
    start = hidden_values if isinstance(hidden_values, dict) else {}
    hidden = [dcc.Input(id={"type": "tile-input", "tile_id": name}, type="hidden", value=start.get(name))
              for name in hidden_params if isinstance(name, str) and PARAM_RE.match(name)]
    try:
        module = load_module(module_id)
        spec = app_spec(module)
        package = load_app_package(module_id, spec)
        nonce = secrets.token_urlsafe(18)
        document = assemble(package, module, tile.get("id"), nonce)
    except (AppError, external_blocks.BlockError) as exc:
        return html.Div([html.Div(str(exc), className="small text-warning sbi-html-app-error"), *hidden],
                        className="sbi-html-app")
    attrs = {
        "data-strata-bridge": "app",
        "data-strata-nonce": nonce,
        "data-strata-tile": json.dumps(public_tile(tile), separators=(",", ":"), default=str),
        "data-strata-dashboard": str(dashboard_key or ""),
        "data-strata-external": json.dumps(spec["hosts"]),
    }
    if page:
        attrs["data-strata-page"] = "1"
    frame = html.Iframe(
        srcDoc=document,
        sandbox=SANDBOX,
        title=str(module.get("label") or module_id),
        className="sbi-html-app-frame",
        style={"width": "100%", "height": PAGE_HEIGHT if page else _height(cfg), "border": "0", "display": "block",
               **({"minHeight": "420px"} if page else {})},
        **attrs,
    )
    return html.Div([frame, *hidden], className="sbi-html-app" + (" sbi-html-app-page" if page else ""))


def is_app_tile(tile: Any) -> bool:
    block = tile.get("block") if isinstance(tile, dict) else None
    return isinstance(block, dict) and block.get("type") == BLOCK_TYPE


def page_config(module: dict, module_id: str) -> dict:
    """/dashboard/apps/<module_id> for an html_app. By default one tile that fills the page. With
    `app.layout` (module schema 1.6.0), that layout: the app tile beside native tiles - an AG Grid table
    that re-runs on a param the app sets, say. An html_app tile there that names no module_id is this
    module's own app."""
    app = module.get("app") if isinstance(module.get("app"), dict) else {}
    layout = app.get("layout")
    if isinstance(layout, list) and any(is_app_tile(t) for t in layout):
        tiles = []
        for tile in layout:
            if not isinstance(tile, dict):
                continue
            tile = copy.deepcopy(tile)
            if is_app_tile(tile):
                if not isinstance(tile["block"].get("config"), dict):
                    tile["block"]["config"] = {}
                tile["block"]["config"].setdefault("module_id", module_id)
            tiles.append(tile)
        return {"id": module_id, "_dashboard_key": module_id, "name": module.get("label") or module_id,
                "settings": module.get("settings") if isinstance(module.get("settings"), dict) else {},
                "layout": tiles}
    return {
        "id": module_id,
        "_dashboard_key": module_id,
        "name": module.get("label") or module_id,
        "settings": {},
        "_html_app_page": True,
        "layout": [{
            "id": PAGE_TILE_ID,
            "position": {"row": 0, "order": 0, "width": 12},
            "block": {"type": BLOCK_TYPE, "config": {"module_id": module_id}},
            "card": {"show_header": False},
            "_app_page": True,
        }],
    }


def app_params(tile: Any) -> list[str]:
    """The page inputs an html_app tile publishes (config.params)."""
    block = tile.get("block") if isinstance(tile, dict) else None
    if not (isinstance(block, dict) and block.get("type") == BLOCK_TYPE):
        return []
    params = (block.get("config") or {}).get("params")
    if not isinstance(params, list):
        return []
    return list(dict.fromkeys(p for p in params if isinstance(p, str) and PARAM_RE.match(p)))


# --------------------------------------------------------------------------- #
# Rate limits (per person, per process)
# --------------------------------------------------------------------------- #
class _Limiter:
    def __init__(self):
        self._hits: dict[tuple, deque] = {}
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()

    def allow(self, key: tuple, limit: int, window: float = 60.0, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            if len(self._hits) > 10_000:
                self._hits.clear()
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - window:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(now)
            return True


_limiter = _Limiter()


def _limit(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


# --------------------------------------------------------------------------- #
# The route
# --------------------------------------------------------------------------- #
def _same_origin(request) -> None:
    if request.headers.get(CSRF_HEADER) != "1":
        raise AppError("Refused: not sent by StrataBI's page.", 403, "csrf")
    if not str(request.headers.get("Content-Type") or "").lower().startswith("application/json"):
        raise AppError("Refused: the bridge speaks JSON only.", 415, "csrf")
    origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
    if not origin or origin == "null" or urlparse(origin).netloc.lower() != str(request.host or "").lower():
        raise AppError("Refused: not sent from this site.", 403, "csrf")


def _read_body(request) -> dict:
    length = request.content_length
    if length is not None and length > MAX_REQUEST_BYTES:
        raise AppError("The request is larger than 256 KB.", 413, "too_large")
    raw = request.stream.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        raise AppError("The request is larger than 256 KB.", 413, "too_large")
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise AppError("The request is not JSON.", 400, "bad_request") from None
    if not isinstance(body, dict):
        raise AppError("The request is not a JSON object.", 400, "bad_request")
    return body


def _app_tile(body: dict) -> tuple[dict, str | None, str]:
    """(tile, dashboard key, module id) of the app tile the page sent."""
    tile, key = body.get("tile"), body.get("dashboard_key")
    if not isinstance(tile, dict) or not isinstance(tile.get("id"), str) or not tile.get("id"):
        raise AppError("The request names no tile.", 400, "bad_tile")
    if key is not None and not isinstance(key, str):
        raise AppError("The request names no dashboard.", 400, "bad_tile")
    block = tile.get("block") if isinstance(tile.get("block"), dict) else {}
    module_id = (block.get("config") or {}).get("module_id") if isinstance(block.get("config"), dict) else None
    if block.get("type") != BLOCK_TYPE or not (isinstance(module_id, str) and external_blocks.MODULE_RE.match(module_id)):
        raise AppError("That tile is not an app.", 400, "bad_tile")
    return tile, key, module_id


def _validate_args(operation: dict, args: Any) -> dict:
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise AppError(f"{operation['op']}: args must be a JSON object.", 400, "bad_args")
    schema = operation.get("input_schema")
    if schema is None:
        return args
    try:
        import jsonschema
        cls = jsonschema.validators.validator_for(schema)
        cls.check_schema(schema)
        errors = sorted(cls(schema).iter_errors(args), key=lambda e: list(map(str, e.path)))
    except Exception as exc:  # noqa: BLE001 - an unusable schema is the module's fault: refuse, never skip
        log.warning("html_app: the input_schema of %s cannot be used (%s)", operation["op"], type(exc).__name__)
        raise AppError(f"{operation['op']}: this app's input schema is invalid; reinstall the module.",
                       500, "bad_manifest") from None
    if errors:
        shown = "; ".join(f"{'/'.join(map(str, e.path)) or 'args'}: {e.message}" for e in errors[:3])
        raise AppError(f"{operation['op']}: the args are not valid - {shown}"[:600], 400, "bad_args")
    return args


def _json_value(value: Any) -> Any:
    """A result as JSON (a dataframe becomes {columns, rows}); refuses one over 1 MB."""
    if hasattr(value, "to_json") and hasattr(value, "columns"):
        value = external_blocks.data_payload(value)
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False, default=str)
    except (TypeError, ValueError):
        raise AppError("The module's result is not JSON.", 502, "bad_result") from None
    if len(text.encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise AppError("The module's result is larger than 1 MB; page it or download it as an artifact.",
                       502, "result_too_large")
    return value


def _failed(result: Any) -> str | None:
    """The message of a runner failure envelope ({"status": "FAILED", "message"}), else None."""
    if isinstance(result, dict) and str(result.get("status") or "").upper() in ("FAILED", "CANCELLED") \
            and set(result) <= {"status", "message", "traceback"}:
        return str(result.get("message") or "The operation failed.")
    return None


def _op_tile(tile: dict, module_id: str, operation: dict) -> dict:
    """The op as a tile run of the module's Lambda. Its id is the app tile's, so its runs and status
    rows sit with that tile (in this dashboard and runtime session)."""
    exec_cfg = {"type": "lambda", "module_id": module_id, "lambda_index": operation["lambda_index"]}
    if operation["mode"] == "sync":
        exec_cfg.update(sync=True, timeout_seconds=operation["timeout"])
    return {"id": tile["id"], "exec": exec_cfg, "load": {"mode": "always"},
            "block": {"type": BLOCK_TYPE, "config": {"module_id": module_id}}}


def _session(body: dict) -> str | None:
    sid = body.get("runtime_session_id")
    return sid[:128] if isinstance(sid, str) and re.match(r"^[A-Za-z0-9_.:-]{1,128}$", sid) else None


def _run_id(body: dict) -> str:
    run = body.get("run")
    if not (isinstance(run, str) and RUN_RE.match(run)):
        raise AppError("That is not a run of this app.", 404, "unknown_run")
    return run


def handle(request) -> tuple[dict, int]:
    """One bridge request: ({"ok": True, "value": ...} | {"ok": False, "error", "code"}, HTTP status)."""
    try:
        _same_origin(request)                                           # 1
        body = _read_body(request)                                      # 5a: the size, before parsing
        kind = body.get("kind")
        if kind not in KINDS:
            raise AppError("Unknown bridge request.", 400, "bad_request")
        tile, dashboard_key, module_id = _app_tile(body)                # 2
        spec = app_spec(load_module(module_id))                         # 3
        op = body.get("op")
        operation = spec["operations"].get(op) if isinstance(op, str) else None
        if operation is None:
            raise AppError(f"This app has no operation {str(op)[:40]!r}.", 404, "unknown_op")
        args = _validate_args(operation, body.get("args")) if kind == "call" else None   # 4
        who = "developer"                                               # 5b: rates (one person)
        if not _limiter.allow((who, "any"), _limit("STRATABI_APP_REQUESTS_PER_MINUTE", 600)):
            raise AppError("Too many requests; wait a moment.", 429, "rate_limited")
        if kind == "call" and not _limiter.allow((who, "call"), _limit("STRATABI_APP_CALLS_PER_MINUTE", 60)):
            raise AppError("Too many calls; wait a moment.", 429, "rate_limited")

        session = _session(body)
        if kind == "call":
            value = _call(tile, dashboard_key, session, module_id, operation, args)
        elif kind == "watch":
            if operation["mode"] != "async":
                raise AppError(f"{op} is not an async operation.", 400, "bad_request")
            value = _watch(tile, dashboard_key, session, _run_id(body))
        else:
            value = _download(tile, dashboard_key, session, _run_id(body), body.get("filename"))
        return {"ok": True, "value": _json_value(value)}, 200          # 5c: the result's size
    except AppError as exc:
        if exc.status >= 500 or exc.code == "csrf":
            log.warning("stratabi.html_app refused: %s (%s)", exc.code, exc.status)
        return {"ok": False, "error": str(exc), "code": exc.code}, exc.status
    except Exception as exc:  # noqa: BLE001 - never a stack trace to the frame
        log.exception("html_app: bridge request failed")
        return {"ok": False, "error": f"The operation could not be run ({type(exc).__name__}).",
                "code": "error"}, 500


def _call(tile, dashboard_key, session, module_id, operation, args):
    from stratabi.core import runner

    op_tile = _op_tile(tile, module_id, operation)
    try:
        result = runner.execute_tile(op_tile, {"inputs": {}}, dashboard_key=dashboard_key,
                                     runtime_session_id=session, rerun="force", trigger_kind="app",
                                     event_extra={"app": {"op": operation["op"], "args": args}})
    except Exception as exc:  # noqa: BLE001 - e.g. a sync op that wrote no result
        log.warning("html_app: %s/%s failed (%s: %s)", module_id, operation["op"], type(exc).__name__, exc)
        raise AppError(f"{operation['op']} failed: the module returned no readable result.", 502, "failed") from None
    message = _failed(result)
    if message is not None:
        raise AppError(message[:2000], 502, "failed")
    if operation["mode"] == "async":
        run = result.get("run_id") if isinstance(result, dict) else None
        if not (isinstance(run, str) and RUN_RE.match(run)):
            raise AppError(f"{operation['op']} did not start.", 502, "failed")
        return {"op": operation["op"], "run": run, "status": "RUNNING"}
    return result


def _watch(tile, dashboard_key, session, run):
    from stratabi.core import runner

    state = runner.tile_run(tile, dashboard_key, session, run)
    if state is None:
        raise AppError("That is not a run of this app.", 404, "unknown_run")
    status = str(state.get("status") or "").upper()
    if status in runner._ACTIVE:   # noqa: SLF001
        # What the module last reported (its status writer's message), so the app can show progress.
        out = {"status": "RUNNING", "message": str(state.get("message") or "")[:500]}
        if state.get("updated_at"):
            out["updated_at"] = str(state["updated_at"])[:40]
        return out
    if status == "SUCCEEDED":
        return {"status": "SUCCEEDED", **_finished(state)}
    return {"status": "FAILED" if status != "CANCELLED" else "CANCELLED",
            "message": str(state.get("message") or f"The run ended with status {status}.")[:2000]}


# A finished run's result: JSON comes back as `result`; anything else (CSV, Markdown, HTML, a binary
# file) as `artifact` {format, name, bytes, text?}, with its text when it is UTF-8 and small enough to
# send. StrataApp.download(handle) saves it either way.
MAX_TEXT_BYTES = MAX_RESPONSE_BYTES - 64 * 1024
_FORMATS = {"application/json": "json", "text/csv": "csv", "text/markdown": "md", "text/x-markdown": "md",
            "text/html": "html", "text/plain": "txt", "text/tab-separated-values": "tsv",
            "application/vnd.apache.parquet": "parquet", "application/x-parquet": "parquet",
            "application/pdf": "pdf", "image/png": "png", "image/jpeg": "jpg", "image/svg+xml": "svg"}
_TEXT_FORMATS = {"csv", "md", "html", "txt", "tsv", "svg", "json"}


def _artifact_format(content_type: str, key: str, state: dict) -> str:
    mime = str(content_type or "").split(";", 1)[0].strip().lower()
    if mime in _FORMATS:
        return _FORMATS[mime]
    declared = str(state.get("result_format") or "").lower()
    ext = key.rsplit(".", 1)[-1].lower() if "." in key.rsplit("/", 1)[-1] else ""
    return declared or ext or "bin"


def _finished(state: dict) -> dict:
    from stratabi.core.s3_loader import get_system_bucket, s3

    key = str(state.get("result_s3_key") or "")
    if not key:
        return {"result": None}
    try:
        obj = s3.get_object(Bucket=state.get("system_bucket") or get_system_bucket(), Key=key)
    except Exception as exc:  # noqa: BLE001 - no object: the run succeeded and wrote nothing
        log.info("html_app: a finished run has no readable result (%s)", type(exc).__name__)
        return {"result": None}
    size = int(obj.get("ContentLength") or 0)
    fmt = _artifact_format(obj.get("ContentType"), key, state)
    name = os.path.basename(key) or "result"
    if fmt != "json" and name.endswith(".json"):
        name = name[:-len(".json")] + f".{fmt}"          # a module wrote CSV / Markdown to result.json
    artifact = {"format": fmt, "name": name, "bytes": size}
    if size > MAX_TEXT_BYTES or (fmt not in _TEXT_FORMATS and fmt != "bin"):
        return {"artifact": artifact}
    raw = obj["Body"].read(MAX_TEXT_BYTES + 1)
    if len(raw) > MAX_TEXT_BYTES:
        return {"artifact": {**artifact, "bytes": max(size, len(raw))}}
    if fmt in ("json", "bin"):
        try:
            return {"result": json.loads(raw.decode("utf-8"))}
        except (UnicodeDecodeError, ValueError):
            fmt = "txt" if fmt == "json" else fmt
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {"artifact": {**artifact, "format": fmt}}
    return {"artifact": {**artifact, "format": "txt" if fmt == "bin" else fmt, "bytes": len(raw), "text": text}}


def _download(tile, dashboard_key, session, run, filename):
    from stratabi.core import runner
    from stratabi.core.s3_loader import get_system_bucket, s3

    state = runner.tile_run(tile, dashboard_key, session, run)
    if state is None or str(state.get("status") or "").upper() != "SUCCEEDED" or not state.get("result_s3_key"):
        raise AppError("That run has no artifact to download (yet).", 404, "unknown_run")
    key = str(state["result_s3_key"])
    bucket = state.get("system_bucket") or get_system_bucket()
    name = FILENAME_RE.sub("_", str(filename or ""))[:120].strip(" .")
    if not name:
        # No name from the app: the key's, with the extension of what was written (a module that writes
        # CSV to result.json gets result.csv).
        name = os.path.basename(key) or "artifact"
        if name.endswith(".json"):
            try:
                fmt = _artifact_format(s3.head_object(Bucket=bucket, Key=key).get("ContentType"), key, state)
            except Exception:  # noqa: BLE001
                fmt = "json"
            if fmt != "json":
                name = name[:-len(".json")] + f".{fmt}"
    url = s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": bucket, "Key": key,
                "ResponseContentDisposition": f'attachment; filename="{name}"'},
        ExpiresIn=300,
    )
    return {"url": url}


def response_body(payload: dict) -> str:
    """The bridge's JSON with every object's keys in the order the module wrote them (Flask's jsonify
    sorts them, which loses a JSON Schema's property order or a record's column order)."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False, default=str)


def install(server) -> None:
    """Register POST /_strata/app/op on the Flask server."""
    from flask import request

    def app_op():
        payload, status = handle(request)
        response = server.response_class(response_body(payload), status=status, mimetype="application/json")
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    server.add_url_rule(ROUTE, "stratabi_html_app_op", app_op, methods=["POST"])
