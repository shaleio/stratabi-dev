# External blocks — reusable HTML visualizations as modules

An **external block** is a self-contained HTML/JavaScript visualization — a uPlot time series, for
example — that a module ships and any dashboard can use through StrataBI's ordinary HTML block
(`raw_html`). Nothing is added to StrataBI for a new library: the block's files are installed to
your own S3 bucket, one row in the external block registry says they are there, and StrataBI
draws the block in the same sandboxed frame it uses for inline HTML.

A complete, working module is this folder ([`../`](../)). Copy it.

Needs: StrataBI with dashboard schema ≥ 1.9.0 (and its `<name_prefix>_external_blocks` table),
`stratactl` with `blocks` support.

## 1. Create

```
my-module/
  module.json                       the module manifest, as for any module
  llm_context.txt
  blocks/
    timeseries/                     one directory per block; the name is the block id
      block.json                    the block's manifest
      renderer.html                 its entry document
      assets/…                      scripts, styles, images, fonts — bundled, never fetched
      options.schema.json           JSON Schema for the options a dashboard may pass (optional)
      licenses/…                    license / notice files for third-party code
  tofu/                             registers the module; declares two outputs (step 4)
  stratahq-bundle/stratabi-module.json
```

`block.json`:

| Field | |
|---|---|
| `contract` | `1` — the contract below. StrataBI refuses a block written for a contract it does not speak. |
| `block` | The id: lowercase letters, digits, underscores. Must equal the directory name. |
| `version` | `1.2.3`. **Immutable once installed** — change the block, change the version. |
| `name`, `description`, `publisher` | For people. |
| `entry` | The HTML document. |
| `assets` | Every other file the entry uses. `.js` and `.css` are inlined where the entry loads them; anything else (images, fonts, JSON) reaches the block as a `data:` URI in `StrataBlock.assets`. |
| `schema` | JSON Schema for `options`. Checked when the block is published and every time a tile renders. |
| `height` | Default tile height (`"360px"`). A dashboard's `config.height` wins. |
| `example` | `{"options": {…}, "data": {…}}` — validated against the schema at publish; what a preview shows. |
| `third_party` | One entry per bundled dependency: `name`, `version`, `license`, `files`, `notice` (a file in the package), optionally `source`. Required for anything you did not write. |

Write `renderer.html` as a normal page: `<link rel="stylesheet" href="assets/x.css">`,
`<script src="assets/x.js"></script>`, then your own inline script. It then also opens straight
from disk in a browser, which is the quickest way to work on it.

### What the block gets: `window.StrataBlock`

```js
StrataBlock.options    // what the dashboard author wrote, already validated
StrataBlock.data       // the tile's result: {columns: [...], rows: [[...], ...]} for a table,
                       // the JSON value for a JSON result, null when the tile has no exec
StrataBlock.theme      // {name, mode: "light" | "dark", colors: {text, background, border, muted,
                       //  primary, secondary, success, info, warning, danger}, series: [...], font}
StrataBlock.assets     // {"assets/logo.png": "data:image/png;base64,…"}
StrataBlock.block      // {module_id, block, version, name, preview}
StrataBlock.instance   // the tile id
StrataBlock.onResize(function (width, height) { … })
StrataBlock.fail("message")     // show a failure in the tile
```

The same colors are CSS variables in the frame: `--sb-text`, `--sb-background`, `--sb-border`,
`--sb-muted`, `--sb-primary` … `--sb-danger`, `--sb-font`. The page background is transparent, so
the block sits on its card. An uncaught error or rejected promise is shown in the tile for you.

That is the whole contract. A refresh gives the block a fresh document with new data; there is
nothing to tear down and no messages to exchange with the page.

### What the block cannot do

It runs in a sandboxed frame with no origin and a content security policy that allows inline
script and style only. So: no network (`fetch`, XHR, WebSocket, remote images, fonts, scripts
or workers are all blocked), no cookies or storage, no access to the dashboard page or other
tiles, no popups, no forms. **Data reaches a block only through its tile**: give the tile an
`exec` (Athena, a module Lambda, a cache object) and the result arrives as `StrataBlock.data`.

Limits: 2 MB per file, 5 MB per block version, 200 files; 8 MB of options + data per render
(`STRATABI_EXTERNAL_BLOCK_MAX_DATA_BYTES`) — aggregate in the query, not in the browser.

## 2. Validate

```bash
stratactl blocks validate my-module
```

Offline. It lists every problem at once: a script or stylesheet loaded from the network or not
listed under `assets`, a listed asset the entry never loads, a minified library with no
`third_party` entry, a missing notice file, an example that does not match the schema, a file
type that does not belong in a block, a symbolic link, a file over the size limit.

## 3. Preview — before anything is installed

In the IDE (StrataForge, StrataBI Enterprise's development environment), open any file of the
block and press **Preview in StrataBI** (or right-click the block's folder). From the terminal:

```bash
strataforge preview blocks/timeseries                        # on its own, with example options + data
strataforge preview blocks/timeseries --in wells.dashboard.json   # inside a dashboard of yours
```

The block's manifest and the files it names are packed into your private preview folder
(`tmp/dev/<you>/…`, gone within a day); StrataBI draws the block from there in the same frame an
installed block gets. Save a file and the preview refreshes. Nothing is written to the registry
and nobody else can open it. Because a draft is code nobody installed, a deployment with RBAC on
shows it only to users with the **Raw HTML** permission (the rule for inline HTML).

A dashboard or module page that uses an *installed* block previews like any other
(`strataforge preview my.dashboard.json`): the reference resolves through the registry.

In the Developer Edition, `stratabi preview` serves dashboards but not uninstalled blocks: open the
block's `renderer.html` from disk, which draws its built-in demo data.

## 4. Package

The module's OpenTofu registers the module as usual and declares two outputs, which tell the
installer where the blocks go:

```hcl
output "stratabi_system_bucket" { value = local.system_bucket }          # the StrataBI system bucket
output "external_block_registry_table" { value = local.block_registry }  # <name_prefix>_external_blocks
```

It does **not** upload the block's files: installed versions must survive a module update, and
state-managed objects would be deleted when their key changes.

The publish step copies `module.json`, `llm_context.txt` and `blocks/` into the bundle directory
next to `stratabi-module.json`, and the catalog's publish step zips and signs the lot (from your
own bucket, `scripts/stage_bundle.py` stages and zips the same bundle, unsigned).
The blocks are therefore covered by the bundle's checksum and signature.

`required_permissions` in `stratabi-module.json` must let the installer write the blocks. The
simple form (`["s3", "dynamodb"]`) is for first-party modules. A third-party module declares
exactly what it needs:

```json
"required_permissions": [
  {"service": "s3",
   "actions": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:GetObjectTagging", "s3:PutObjectTagging"],
   "resources": ["arn:aws:s3:::*/analyst/modules/my_module/*", "arn:aws:s3:::*/external-blocks/my_module/*"]},
  {"service": "s3list", "actions": ["s3:ListBucket", "s3:GetBucketLocation"], "resources": ["arn:aws:s3:::*"]},
  {"service": "dynamodb",
   "actions": ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem",
               "dynamodb:Query", "dynamodb:DescribeTable"],
   "resources": ["arn:aws:dynamodb:*:*:table/*_module_registry", "arn:aws:dynamodb:*:*:table/*_external_blocks"]}
]
```

(Written from what the installer and the AWS provider call; not yet exercised against a real
account — if an apply is denied, the error names the missing action.)

## 5. Install

```bash
stratactl install my_module
```

The installer validates `blocks/*` from the verified bundle before it plans anything, refuses a
changed copy of a version that is already installed, applies the module's OpenTofu, then for
each block: uploads **every file** to

```
s3://<system bucket>/external-blocks/<module_id>/<block>/<version>/
```

checks they arrived, and only then writes the registry row
(`module_id`, `block_version = "<block>#<version>"`, status `active`, the file list with SHA-256
checksums, license inventory, where the files are). A version that failed half-way has no row and
cannot be used; running the install again finishes it. `stratactl uninstall` disables the
module's rows first, destroys the module, then deletes the files and rows.

In a pipeline of your own, the same steps are `stratactl blocks publish <bundle> --bucket … --table …`
after your apply, and `stratactl blocks list | disable | enable | remove`.

## 6. Use it in a dashboard

```json
{"id": "wells", "title": "Oil and water",
 "position": {"row": 1, "order": 0, "width": 12},
 "exec": {"type": "athena", "database": "prod", "async": true},
 "query": {"sql": "SELECT day, oil_rate, water_rate FROM well_daily ORDER BY day"},
 "block": {"type": "raw_html", "config": {
   "extension": {"module_id": "my_module", "block": "timeseries", "version": "1.0.0"},
   "options": {"x": "day", "series": ["oil_rate", "water_rate"]},
   "height": "360px"}}}
```

- `extension.module_id` is the installed module — the id tiles already use in `exec.module_id`.
  For a Facies it is the Facies' id: each Facies publishes, and resolves, its own copy.
- `version` pinned: that version exactly, or a clear error. Left out: the highest active version.
  Pin it in saved dashboards.
- No `html`. A tile with an `exec` gets rows by default (`result_kind: dataframe`).
- Viewers need access to the module under RBAC, as for its Lambdas. They do not need the Raw HTML
  permission: an installed block is governed code.

## 7. Upgrade

Change the block → raise `version` in `block.json` → raise the module version → publish →
`stratactl update my_module`. The new version is installed beside the old one. Dashboards pinned
to `1.0.0` keep rendering `1.0.0`; unpinned ones move to the newest. Retire an old version when
nothing uses it: `stratactl blocks remove --module-id my_module --block timeseries --version 1.0.0 …`.

## What a tile says when something is wrong

| Message | Cause |
|---|---|
| *Block … is not installed* | No registry row for that module / block / version. |
| *Block … is disabled on this deployment* | `stratactl blocks disable`, or an uninstall in progress. |
| *Restricted: you do not have access to the module that provides this block* | RBAC. |
| *needs block contract N; this StrataBI supports …* | The block is newer than the runtime. |
| *`options` are not valid for … — …* | The dashboard's options do not match the block's schema. |
| *… is missing from storage* / *checksum mismatch* | The installed files were changed or deleted; reinstall the module. |
| *points outside this deployment's block storage* | The registry row was edited by hand; reinstall. |
| *External blocks are not enabled on this deployment* | The StrataBI release has no block registry yet. |
| *This block could not be drawn* + a JavaScript error | The block's own code failed; the message is its error. |

## Trust

Sandboxing keeps a block away from the session, the page and the network. It does not make an
untrusted block safe to install: a block sees the data of the tiles that use it, and a frame can
always navigate itself away. Install blocks from publishers you trust — they arrive only inside a
signed module bundle, with their license inventory, under module RBAC.
