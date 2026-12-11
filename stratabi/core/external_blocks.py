"""External HTML blocks: installed, versioned HTML/JS visualizations for the raw_html block.

A module can ship reusable visualizations (a uPlot time series, say) without anything being added
to core. Its files are installed, immutable, under

    s3://<system bucket>/external-blocks/<module_id>/<block>/<version>/

and one row per version in the registry table (STRATABI_EXTERNAL_BLOCKS_TABLE; hash `module_id`,
range `block_version` = "<block>#<version>") says it is there. A dashboard tile then refers to it
from an ordinary raw_html block:

    "block": {"type": "raw_html", "config": {
        "extension": {"module_id": "uplot_blocks", "block": "timeseries", "version": "1.0.0"},
        "options":   {"x": "t", "series": ["oil", "water"]}}}

What this module does with that reference, server-side:

  resolve     read the registry row — exactly the pinned version, or the highest active one when
              no version is pinned. Never another version, never another module's block.
  locate      derive the S3 prefix from the key and this deployment's own bucket. The row records
              where its files are, but a row that points anywhere else is refused, so writing the
              table is not a way to make core read another bucket.
  verify      every file read is checked against the SHA-256 recorded at install.
  assemble    inline the block's scripts and styles into ONE HTML document, with the options,
              the tile's data and the theme as an inert JSON payload, and a CSP that denies all
              network access. The existing sandboxed srcDoc iframe renders it.

So a block's code never runs in the app's page, cannot reach the session, the parent DOM, AWS or
the network, and gets only what its own tile was given. There is no asset URL and no route.

StrataBI SDK: there is no access control (every module in your data plane is yours), and
a block renders once it is installed in your data plane. `extension.draft` (a preview reference
to a block that is not installed, never valid in a saved dashboard) is refused with a message.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

CONTRACT = 1                       # the INIT contract this runtime speaks (window.StrataBlock)
SUPPORTED_CONTRACTS = frozenset({1})
PREFIX = "external-blocks"
MANIFEST = "block.json"
SANDBOX = "allow-scripts"          # no same-origin, no popups, no forms, no top navigation

MODULE_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,79}$")
BLOCK_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
# A relative path whose every segment starts with a letter or digit: no "..", no "/x", no ".x".
PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*$")

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_PACKAGE_BYTES = 5 * 1024 * 1024
_TEXT_ASSETS = {"js", "css"}
_MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
         "webp": "image/webp", "svg": "image/svg+xml", "woff2": "font/woff2", "woff": "font/woff",
         "ttf": "font/ttf", "json": "application/json"}

# What the assembled document may do. Scripts and styles must be inline (they are: core inlines
# them); images and fonts only from data: URIs; no network of any kind.
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "img-src data: blob:; font-src data:; media-src data: blob:; connect-src 'none'; "
       "form-action 'none'; base-uri 'none'")


class BlockError(ValueError):
    """A reference that cannot be rendered. The message is shown in the tile, so it says what is
    wrong and what to do — and nothing about objects the viewer may not see."""


@dataclass(frozen=True)
class Ref:
    module_id: str
    block: str
    version: str | None = None
    draft: str | None = None

    @property
    def label(self) -> str:
        return f"{self.module_id}/{self.block}" + (f" {self.version}" if self.version else "")


@dataclass
class Package:
    module_id: str
    block: str
    version: str
    manifest: dict
    entry: str
    assets: dict = field(default_factory=dict)     # path -> bytes (declared assets only)
    schema: dict | None = None
    draft: bool = False


# --------------------------------------------------------------------------- #
# References
# --------------------------------------------------------------------------- #
def is_reference(block: Any) -> bool:
    """True for a raw_html block spec that refers to an external block."""
    return (isinstance(block, dict) and block.get("type") == "raw_html"
            and isinstance((block.get("config") or {}).get("extension"), dict))


def parse_ref(value: Any) -> Ref:
    if not isinstance(value, dict):
        raise BlockError("`extension` must be an object: {\"module_id\": …, \"block\": …, \"version\": …}.")
    module_id, block, version = value.get("module_id"), value.get("block"), value.get("version")
    if not (isinstance(module_id, str) and MODULE_RE.match(module_id)):
        raise BlockError("`extension.module_id` must be the id of the installed module that provides the block.")
    if not (isinstance(block, str) and BLOCK_RE.match(block)):
        raise BlockError("`extension.block` must be a block id (lowercase letters, digits, underscores).")
    if version is not None and not (isinstance(version, str) and VERSION_RE.match(version)):
        raise BlockError("`extension.version` must look like 1.2.3 (or be left out to follow the latest).")
    draft = value.get("draft")
    if draft is not None and not isinstance(draft, str):
        raise BlockError("Invalid block preview reference.")
    return Ref(module_id, block, version, draft or None)


def prefix_for(module_id: str, block: str, version: str) -> str:
    return f"{PREFIX}/{module_id}/{block}/{version}/"


def _version_key(version: str) -> tuple:
    return tuple(int(p) for p in version.split("."))


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #
_rows: dict = {}
_rows_lock = threading.Lock()


def _row_ttl() -> float:
    try:
        return max(0.0, float(os.getenv("STRATABI_EXTERNAL_BLOCKS_CACHE_SECONDS", "30")))
    except ValueError:
        return 30.0


def registry_table():
    name = os.getenv("STRATABI_EXTERNAL_BLOCKS_TABLE")
    if not name:
        return None
    from stratabi.core.s3_loader import _get_dynamodb

    return _get_dynamodb().Table(name)


def clear_cache() -> None:
    with _rows_lock:
        _rows.clear()
    with _packages_lock:
        _packages.clear()


def _query_block(table, module_id: str, block: str) -> list:
    rows, kwargs = [], {
        "KeyConditionExpression": "module_id = :m AND begins_with(block_version, :b)",
        "ExpressionAttributeValues": {":m": module_id, ":b": f"{block}#"},
    }
    while True:
        page = table.query(**kwargs)
        rows.extend(page.get("Items", []))
        if not page.get("LastEvaluatedKey"):
            return rows
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def find_row(ref: Ref) -> dict:
    """The registry row a reference resolves to. Pinned: that version exactly. Not pinned: the
    highest active version. Raises BlockError for everything else."""
    cache_key = (ref.module_id, ref.block, ref.version)
    now = time.monotonic()
    with _rows_lock:
        hit = _rows.get(cache_key)
        if hit and hit[0] > now:
            return hit[1]

    table = registry_table()
    if table is None:
        raise BlockError("External blocks are not enabled here: no block registry is configured "
                         "(STRATABI_EXTERNAL_BLOCKS_TABLE).")

    if ref.version:
        row = table.get_item(Key={"module_id": ref.module_id,
                                  "block_version": f"{ref.block}#{ref.version}"}).get("Item")
        if not row:
            raise BlockError(f"Block {ref.label} is not installed. Install that version of the module, "
                             "or change the version this tile asks for.")
    else:
        rows = [r for r in _query_block(table, ref.module_id, ref.block)
                if r.get("status") == "active" and VERSION_RE.match(str(r.get("version") or ""))]
        if not rows:
            raise BlockError(f"Block {ref.label} is not installed (or every installed version is disabled).")
        row = max(rows, key=lambda r: _version_key(str(r["version"])))

    _check_row(row, ref)
    with _rows_lock:
        _rows[cache_key] = (now + _row_ttl(), row)
    return row


def _check_row(row: dict, ref: Ref) -> None:
    from stratabi.core.s3_loader import get_system_bucket

    version = str(row.get("version") or "")
    name = f"{ref.module_id}/{ref.block} {version}".strip()
    if row.get("module_id") != ref.module_id or row.get("block_id") != ref.block or not VERSION_RE.match(version):
        raise BlockError(f"The registry entry for {ref.label} is malformed; reinstall the module.")
    if ref.version and version != ref.version:
        raise BlockError(f"The registry entry for {ref.label} is malformed; reinstall the module.")
    status = row.get("status")
    if status != "active":
        raise BlockError(f"Block {name} is {status or 'not active'} on this deployment.")
    try:
        contract = int(row.get("contract"))
    except (TypeError, ValueError):
        contract = None
    if contract not in SUPPORTED_CONTRACTS:
        raise BlockError(f"Block {name} needs block contract {row.get('contract')}; this StrataBI "
                         f"supports {', '.join(map(str, sorted(SUPPORTED_CONTRACTS)))}. Update StrataBI or "
                         "pin a version of the block built for this contract.")
    # The row says where its files are; core decides where they may be.
    expected = prefix_for(ref.module_id, ref.block, version)
    if row.get("s3_bucket") != get_system_bucket() or row.get("s3_prefix") != expected:
        raise BlockError(f"The registry entry for {name} points outside this deployment's block "
                         "storage and was refused; reinstall the module.")
    files = row.get("files")
    if not isinstance(files, list) or not files:
        raise BlockError(f"The registry entry for {name} lists no files; reinstall the module.")
    for f in files:
        if not (isinstance(f, dict) and isinstance(f.get("path"), str) and PATH_RE.match(f["path"])
                and re.fullmatch(r"[0-9a-f]{64}", str(f.get("sha256") or ""))):
            raise BlockError(f"The registry entry for {name} is malformed; reinstall the module.")


# --------------------------------------------------------------------------- #
# Installed files
# --------------------------------------------------------------------------- #
_packages: "OrderedDict[tuple, Package]" = OrderedDict()
_packages_lock = threading.Lock()
_PACKAGE_CACHE = 32


def _read_object(bucket: str, key: str) -> bytes:
    from stratabi.core.s3_loader import s3

    obj = s3.get_object(Bucket=bucket, Key=key)
    if int(obj.get("ContentLength") or 0) > MAX_FILE_BYTES:
        raise BlockError("A file of this block is larger than a block file may be.")
    return obj["Body"].read(MAX_FILE_BYTES + 1)


def load_package(row: dict) -> Package:
    """Read an installed version's files (the ones a render needs) and verify them. Versions are
    immutable, so a verified package is cached by its content digest."""
    module_id, block, version = row["module_id"], row["block_id"], str(row["version"])
    name = f"{module_id}/{block} {version}"
    cache_key = (module_id, block, version, row.get("content_digest"))
    with _packages_lock:
        hit = _packages.get(cache_key)
        if hit:
            _packages.move_to_end(cache_key)
            return hit

    bucket, prefix = row["s3_bucket"], row["s3_prefix"]
    recorded = {f["path"]: f["sha256"] for f in row["files"]}
    total = 0

    def read(path: str) -> bytes:
        nonlocal total
        if path not in recorded:
            raise BlockError(f"Block {name} refers to `{path}`, which was not installed with it; reinstall the module.")
        try:
            body = _read_object(bucket, prefix + path)
        except BlockError:
            raise
        except Exception as exc:  # noqa: BLE001 — NoSuchKey, AccessDenied, …
            logger.warning("external block %s: cannot read %s: %s", name, path, exc)
            raise BlockError(f"Block {name} is registered but its file `{path}` is missing from "
                             "storage; reinstall the module.") from None
        if hashlib.sha256(body).hexdigest() != recorded[path]:
            raise BlockError(f"Block {name}: `{path}` does not match what was installed (checksum "
                             "mismatch) and was not rendered; reinstall the module.")
        total += len(body)
        if total > MAX_PACKAGE_BYTES:
            raise BlockError(f"Block {name} is larger than a block may be.")
        return body

    manifest = _manifest(read(MANIFEST), name)
    if manifest.get("block") != block or str(manifest.get("version")) != version:
        raise BlockError(f"Block {name}: the installed manifest is for a different block or version; reinstall the module.")
    package = _package(module_id, manifest, read, name)
    with _packages_lock:
        _packages[cache_key] = package
        while len(_packages) > _PACKAGE_CACHE:
            _packages.popitem(last=False)
    return package


def _manifest(body: bytes, name: str) -> dict:
    try:
        manifest = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise BlockError(f"Block {name}: {MANIFEST} is not valid JSON.") from None
    if not isinstance(manifest, dict):
        raise BlockError(f"Block {name}: {MANIFEST} is not an object.")
    return manifest


def _package(module_id: str, manifest: dict, read, name: str, draft: bool = False) -> Package:
    """Build a Package from a manifest and a `read(path) -> bytes` for its files."""
    try:
        contract = int(manifest.get("contract"))
    except (TypeError, ValueError):
        contract = None
    if contract not in SUPPORTED_CONTRACTS:
        raise BlockError(f"Block {name} needs block contract {manifest.get('contract')}; this StrataBI "
                         f"supports {', '.join(map(str, sorted(SUPPORTED_CONTRACTS)))}.")
    entry_path = manifest.get("entry")
    assets = manifest.get("assets") or []
    schema_path = manifest.get("schema")
    paths = [entry_path, *assets] + ([schema_path] if schema_path else [])
    if not isinstance(assets, list) or not all(isinstance(p, str) and PATH_RE.match(p) for p in paths):
        raise BlockError(f"Block {name}: {MANIFEST} names a file path that is not allowed.")
    try:
        entry = read(entry_path).decode("utf-8")
    except UnicodeDecodeError:
        raise BlockError(f"Block {name}: `{entry_path}` is not UTF-8 text.") from None
    schema = None
    if schema_path:
        try:
            schema = json.loads(read(schema_path).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise BlockError(f"Block {name}: `{schema_path}` is not valid JSON.") from None
        if not isinstance(schema, dict):
            raise BlockError(f"Block {name}: `{schema_path}` is not a JSON Schema object.")
    return Package(module_id=module_id, block=str(manifest.get("block")), version=str(manifest.get("version")),
                   manifest=manifest, entry=entry, assets={p: read(p) for p in assets}, schema=schema,
                   draft=draft)


# --------------------------------------------------------------------------- #
# Options, data, theme
# --------------------------------------------------------------------------- #
def validated_options(package: Package, options: Any) -> dict:
    options = {} if options is None else options
    if not isinstance(options, dict):
        raise BlockError("`options` must be an object.")
    if package.schema is None:
        return options
    try:
        import jsonschema
    except Exception:  # noqa: BLE001 — not installed: the block validates for itself
        logger.warning("jsonschema unavailable; options for %s not validated", package.block)
        return options
    try:
        validator = jsonschema.validators.validator_for(package.schema)(package.schema)
        errors = sorted(validator.iter_errors(options), key=lambda e: list(map(str, e.path)))
    except Exception as exc:  # noqa: BLE001 — a broken schema is the block's fault, say so
        raise BlockError(f"Block {package.block} {package.version} ships an invalid options schema: {exc}") from None
    if errors:
        shown = "; ".join(f"{'/'.join(map(str, e.path)) or 'options'}: {e.message}" for e in errors[:3])
        more = f" (+{len(errors) - 3} more)" if len(errors) > 3 else ""
        raise BlockError(f"`options` are not valid for {package.block} {package.version} — {shown}{more}")
    return options


def _decimals(df) -> int:
    """pandas writes 10 decimals, which turns 1.2e-12 into 0. 15 are written where such a small fraction is, and only
    there: they make ordinary fractions a third longer, against a block's size limit."""
    small = False
    if hasattr(df, "select_dtypes"):
        for _, column in df.select_dtypes("float").items():
            size = column.abs()
            small = small or bool(((size > 0) & (size < 1e-6)).any())
    return 15 if small else 10


def data_payload(result: Any) -> Any:
    """What a block receives as `data`: the tile's own result, as JSON.

    A dataframe (Athena, cache, a Lambda's CSV/Parquet) becomes {"columns": [...], "rows": [[...]]}
    with ISO-8601 timestamps and nulls for missing values; a column with a whole number beyond 2^53 is
    text, which a browser would round (core/exact.py). JSON results pass through as the module wrote them. A tile with
    no exec has no data (null): the block draws from its options alone."""
    if result is None:
        return None
    if hasattr(result, "to_json") and hasattr(result, "columns"):        # pandas.DataFrame
        if hasattr(result, "isetitem"):
            from stratabi.core import exact
            result, _ = exact.for_browser(result)
        split = json.loads(result.to_json(orient="split", date_format="iso", index=False, double_precision=_decimals(result)))
        return {"columns": [str(c) for c in split.get("columns", [])], "rows": split.get("data", [])}
    if isinstance(result, (dict, list, str, int, float, bool)):
        return result
    raise BlockError("This tile's result is not something an external block can take (expected rows or JSON).")


def _max_data_bytes() -> int:
    try:
        return max(1024, int(os.getenv("STRATABI_EXTERNAL_BLOCK_MAX_DATA_BYTES", str(8 * 1024 * 1024))))
    except ValueError:
        return 8 * 1024 * 1024


_FALLBACK = {
    "dark": {"text": "#e6edf3", "background": "#0d1117", "border": "rgba(127,127,127,.35)",
             "muted": "#8b949e", "primary": "#4aa3ff", "secondary": "#8b949e", "success": "#3fb950",
             "info": "#39c5cf", "warning": "#d29922", "danger": "#f85149"},
    "light": {"text": "#212529", "background": "#ffffff", "border": "rgba(127,127,127,.35)",
              "muted": "#6c757d", "primary": "#0d6efd", "secondary": "#6c757d", "success": "#198754",
              "info": "#0dcaf0", "warning": "#ffc107", "danger": "#dc3545"},
}
_DARK_THEMES = {"guildmaster", "cyborg", "darkly", "slate", "solar", "superhero", "vapor"}
_SAFE_CSS_VALUE = re.compile(r"^[A-Za-z0-9 #(),.%'\"_+-]{1,200}$")


def _luminance(color: str) -> float | None:
    c = (color or "").strip()
    m = re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", c)
    if m:
        h = m.group(1)
        h = "".join(ch * 2 for ch in h) if len(h) == 3 else h
        rgb = [int(h[i:i + 2], 16) for i in (0, 2, 4)]
    else:
        m = re.fullmatch(r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+).*\)", c)
        if not m:
            return None
        rgb = [float(m.group(i)) for i in (1, 2, 3)]
    return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255.0


def theme() -> dict:
    """The deployment's theme as a block sees it: a name, light or dark, and a handful of colors.
    One theme per deployment (STRATABI_THEME), so this is fixed for the life of a page."""
    from stratabi.core import theme_colors

    name = theme_colors.active_theme()
    palette = theme_colors.palette(name) or {}
    lum = _luminance(palette.get("body-bg", ""))
    mode = ("dark" if lum < 0.5 else "light") if lum is not None else ("dark" if name in _DARK_THEMES else "light")
    colors = dict(_FALLBACK[mode])
    for key, source in (("text", "body-color"), ("background", "body-bg"), ("border", "border-color"),
                        ("muted", "secondary-color"), ("primary", "primary"), ("secondary", "secondary"),
                        ("success", "success"), ("info", "info"), ("warning", "warning"), ("danger", "danger")):
        value = palette.get(source)
        if isinstance(value, str) and _SAFE_CSS_VALUE.match(value.strip()):
            colors[key] = value.strip()
    font = palette.get("body-font-family") or palette.get("font-sans-serif") or ""
    if not (isinstance(font, str) and _SAFE_CSS_VALUE.match(font.strip())):
        font = "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"
    return {"name": name, "mode": mode, "colors": colors, "font": font.strip(),
            # series colors in the order charts should use them
            "series": [colors[k] for k in ("primary", "info", "success", "warning", "danger")]}


# --------------------------------------------------------------------------- #
# Assembly
# --------------------------------------------------------------------------- #
_SCRIPT_END = re.compile(r"</(script)", re.I)
_STYLE_END = re.compile(r"</(style)", re.I)
_LEFTOVER = re.compile(r"<script\b[^>]*\bsrc\s*=\s*[\"']?([^\"'\s>]+)|"
                       r"<link\b(?=[^>]*\brel\s*=\s*[\"']?stylesheet)[^>]*\bhref\s*=\s*[\"']?([^\"'\s>]+)", re.I)

# Runs first inside the frame. Publishes the INIT payload as window.StrataBlock and turns any
# script failure into a visible message in the tile (textContent only — never markup).
_BOOTSTRAP = r"""(function () {
  var init = JSON.parse(document.getElementById("stratabi-init").textContent);
  function show(message) {
    var box = document.getElementById("stratabi-block-error");
    if (!box) {
      box = document.createElement("div");
      box.id = "stratabi-block-error";
      box.setAttribute("role", "alert");
      var title = document.createElement("strong");
      title.textContent = "This block could not be drawn";
      var detail = document.createElement("pre");
      box.appendChild(title); box.appendChild(detail);
      (document.body || document.documentElement).appendChild(box);
    }
    box.lastChild.textContent = String(message);
  }
  function fail(message) {
    if (document.body) show(message);
    else document.addEventListener("DOMContentLoaded", function () { show(message); });
  }
  window.StrataBlock = Object.freeze({
    contract: init.contract, instance: init.instance, block: init.block,
    options: init.options, data: init.data, theme: init.theme, assets: init.assets,
    fail: fail,
    onResize: function (fn) {
      var timer = null;
      function run() { fn(document.documentElement.clientWidth, document.documentElement.clientHeight); }
      window.addEventListener("resize", function () { clearTimeout(timer); timer = setTimeout(run, 60); });
    }
  });
  window.addEventListener("error", function (e) { fail(e.message || "Script error"); });
  window.addEventListener("unhandledrejection", function (e) {
    fail(e.reason && e.reason.message ? e.reason.message : String(e.reason));
  });
})();"""

_BASE_CSS = ("html,body{margin:0;padding:0;background:transparent;color:var(--sb-text);"
             "font-family:var(--sb-font);font-size:14px}"
             "#stratabi-block-error{margin:8px;padding:10px 12px;border:1px solid var(--sb-danger);"
             "border-radius:6px;color:var(--sb-danger);font-size:13px}"
             "#stratabi-block-error pre{margin:6px 0 0;white-space:pre-wrap;font:12px ui-monospace,monospace;"
             "color:var(--sb-text)}")


def _json_island(value: Any) -> str:
    """JSON that is safe inside a <script type="application/json"> element."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return (text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def _inline(entry: str, package: Package) -> tuple[str, dict]:
    """Replace the entry's references to declared .js / .css assets with their contents, and
    return the other assets (images, fonts, JSON) as data: URIs for StrataBlock.assets."""
    data_uris = {}
    for path, body in package.assets.items():
        ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
        quoted = re.escape(path)
        if ext in _TEXT_ASSETS:
            try:
                text = body.decode("utf-8")
            except UnicodeDecodeError:
                raise BlockError(f"Block {package.block}: `{path}` is not UTF-8 text.") from None
            if ext == "js":
                pattern = re.compile(r"<script\b[^>]*\bsrc\s*=\s*([\"'])(?:\./)?" + quoted + r"\1[^>]*>\s*</script\s*>", re.I)
                # The two sequences that would end, or change the parsing of, a script element
                # (HTML "restrictions for contents of script elements"); both are no-ops in JS.
                text = _SCRIPT_END.sub(lambda m: "<\\/" + m.group(1), text).replace("<!--", "<\\!--")
                inline = "<script>" + text + "</script>"
            else:
                pattern = re.compile(r"<link\b[^>]*\bhref\s*=\s*([\"'])(?:\./)?" + quoted + r"\1[^>]*>", re.I)
                inline = "<style>" + _STYLE_END.sub(lambda m: "<\\/" + m.group(1), text) + "</style>"
            entry = pattern.sub(lambda _m, inline=inline: inline, entry)
        else:
            mime = _MIME.get(ext, "application/octet-stream")
            data_uris[path] = f"data:{mime};base64,{base64.b64encode(body).decode('ascii')}"
    leftover = next((m.group(1) or m.group(2) for m in _LEFTOVER.finditer(entry)), None)
    if leftover:
        raise BlockError(f"Block {package.block} {package.version} loads `{leftover[:120]}`, which is not one "
                         f"of the files it declares in {MANIFEST}. Blocks cannot load scripts or styles "
                         "from anywhere else.")
    return entry, data_uris


def bridge_kinds(package: Package) -> list[str]:
    """What an installed block asked for on the host bridge ("bridge": ["params"]); [] for a draft, an
    app package, or anything else. Blocks never get `call`."""
    asked = package.manifest.get("bridge")
    if package.draft or package.manifest.get("kind", "block") != "block" or not isinstance(asked, list):
        return []
    return ["params"] if "params" in asked else []


_PARAMS_BOOTSTRAP = ("fail: fail, setParam: window.__strataParams && window.__strataParams.setParam, "
                     "onParam: window.__strataParams && window.__strataParams.onParam,")


def _with_head(entry: str, head: str) -> str:
    m = re.search(r"<head\b[^>]*>", entry, re.I)
    if m:
        return entry[:m.end()] + head + entry[m.end():]
    m = re.search(r"<html\b[^>]*>", entry, re.I)
    if m:
        return entry[:m.end()] + "<head>" + head + "</head>" + entry[m.end():]
    return "<!doctype html><html><head>" + head + "</head><body>" + entry + "</body></html>"


def assemble(package: Package, options: dict, data: Any, instance: str | None,
             bridge_nonce: str | None = None) -> str:
    """One self-contained HTML document for the sandboxed frame. `bridge_nonce`: the block opted in to
    the page's inputs; StrataBlock gains setParam / onParam (core/html_app.py has the bridge)."""
    entry, data_uris = _inline(package.entry, package)
    look = theme()
    init = {
        "contract": CONTRACT,
        "instance": str(instance or ""),
        "block": {"module_id": package.module_id, "block": package.block, "version": package.version,
                  "name": package.manifest.get("name") or package.block, "preview": package.draft},
        "options": options,
        "data": data,
        "theme": look,
        "assets": data_uris,
    }
    bootstrap, client = _BOOTSTRAP, ""
    if bridge_nonce:
        init["bridge"] = {"kind": "params", "nonce": bridge_nonce}
        from stratabi.core.html_app import frame_client_js
        client = f"<script>{frame_client_js()}</script>"
        bootstrap = _BOOTSTRAP.replace("fail: fail,", _PARAMS_BOOTSTRAP, 1)
    try:
        island = _json_island(init)
    except (TypeError, ValueError):
        raise BlockError("This tile's result or options contain a value that cannot be sent to a block "
                         "(not JSON: NaN, Infinity or a non-serialisable type).") from None
    if len(island.encode("utf-8")) > _max_data_bytes():
        raise BlockError(f"This tile would send {len(island) / 1048576:.1f} MB to the block; the limit is "
                         f"{_max_data_bytes() / 1048576:.0f} MB. Aggregate or filter in the query.")
    variables = "".join(f"--sb-{k}:{v};" for k, v in look["colors"].items()) + f"--sb-font:{look['font']};"
    head = (
        '<meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        # color-scheme goes on <body>, not the root: a frame whose ROOT declares a scheme other
        # than its parent's gets an opaque canvas, and the block would stop blending into its card.
        f"<style>:root{{{variables}}}body{{color-scheme:{look['mode']}}}{_BASE_CSS}</style>"
        f'<script type="application/json" id="stratabi-init">{island}</script>'
        f"{client}<script>{bootstrap}</script>"
    )
    return _with_head(entry, head)


# --------------------------------------------------------------------------- #
# Entry point for the raw_html block
# --------------------------------------------------------------------------- #
def render_document(extension: Any, options: Any = None, result: Any = None,
                    tile_id: str | None = None, info: dict | None = None) -> tuple[str, str | None]:
    """(HTML document for the frame, the block's default height or None) for an `extension`
    reference. Raises BlockError with a message fit for the tile. `info`, when given, receives
    {"bridge": "params", "nonce": ...} for a block that opted in to the page's inputs."""
    ref = parse_ref(extension)
    if ref.draft:
        raise BlockError(f"{ref.module_id}/{ref.block} is a draft preview reference; install the "
                         "block in your data plane to render it here.")
    package = load_package(find_row(ref))
    if package.manifest.get("kind", "block") != "block":
        raise BlockError(f"{ref.module_id}/{ref.block} is an app, not a block: show it with an html_app tile "
                         f"({{\"type\": \"html_app\", \"config\": {{\"module_id\": \"{ref.module_id}\"}}}}).")
    options = validated_options(package, options)
    data = data_payload(result)
    height = package.manifest.get("height")
    nonce = None
    if info is not None and bridge_kinds(package):
        import secrets
        nonce = secrets.token_urlsafe(18)
        info.update(bridge="params", nonce=nonce)
    return assemble(package, options, data, tile_id, bridge_nonce=nonce), (height if isinstance(height, str) else None)
