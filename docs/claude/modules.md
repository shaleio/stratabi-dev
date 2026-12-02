# Modules: the seams, and testing one locally

A module adds code to StrataBI without touching it: Python Lambda functions that tiles call, and
optionally dashboard pages. Read these first, in this order:

- `stratabi design module`: when a module is (and is not) needed, the module types, the tile
  Lambda contract (the event, where the result goes, how to report), infrastructure, and the
  `llm_context.txt` manual that tells other people's agents how to call it;
- https://shaleio.com/docs/build-a-module (a worked example end to end),
  https://shaleio.com/docs/modules and https://shaleio.com/docs/module-templates.

Some commands in the module guide (`strataforge ...`) belong to StrataBI's hosted developer
environment. In this edition you create the files by hand and test them as below.

## The seams

| Seam | Where | What must match |
|---|---|---|
| Tile → function | the tile's `"exec": {"type": "lambda", "module_id": ..., "lambda_index": n}` | `module_id` and the order of `lambdas[]` in `module.json` |
| Inputs → function | the event's `inputs` (every dashboard input by `input_id`) | the input ids the function reads, with defaults |
| Function → tile | the result written to `status_context.result_s3_key` | the columns the block binds (`@col`, `{col}`, `column_defs`) |
| Module → StrataBI | `module.json` (module schema) and its registration | `stratabi validate module.json` |
| Module → other agents | `llm_context.txt` | inputs, columns and a working tile, kept current |

## Test it locally, with no AWS

1. **Pure logic first.** Put the work in `build(inputs, ctx)` returning a DataFrame (or Markdown
   text) and unit-test it with pytest: edge cases, column names and types.
2. **The handler against the mock.** Start the mock (`python samples/mock-aws/serve.py` in the
   background, port 5055, or the Docker mock of `local-mocks.md`). Then a small `run_local.py`
   points boto3 at it **before** importing the handler, and calls the handler with an event shaped
   like the contract:

   ```python
   import os, sys
   os.environ.update({"AWS_ENDPOINT_URL": "http://127.0.0.1:5055", "AWS_ACCESS_KEY_ID": "testing",
                      "AWS_SECRET_ACCESS_KEY": "testing", "AWS_DEFAULT_REGION": "us-east-1"})
   os.environ.pop("AWS_PROFILE", None)
   sys.path.insert(0, "src/<function_id>")
   import handler
   print(handler.handler({
       "inputs": {"days": 7}, "tile_id": "ma_chart", "run_id": "local-1", "invocation": "sync",
       "status_context": {"system_bucket": "stratabi-mock",
                          "result_s3_key": "modules/<module_id>/ma_chart.parquet",
                          "result_kind": "dataframe", "result_format": "parquet",
                          "run_id": "local-1", "tile_id": "ma_chart"}}))
   ```

   A sync call returns its status; async reporting (the status writer) only exists on AWS, so keep
   it behind the `invocation` check. Real events also carry `budget_ms` and `deadline_epoch_ms` (stop
   before the deadline and answer `{"status": "TIMEOUT", "message"}`) and `status_context.execution_id`
   (echo the whole `status_context` in every report); `stratabi design module` has the full contract.
3. **Render the result.** A local stand-in of the page has the same tile with
   `"exec": {"type": "cache", "cache_s3_uri": "s3://stratabi-mock/modules/<module_id>/ma_chart.parquet"}`.
   Check it against the running mock:
   `python samples/mock-aws/serve.py --check --endpoint-url http://127.0.0.1:5055 --dashboards ./local-pages`.
4. **Check the files.** `stratabi validate module.json pages/` (the manifest against the module
   schema, the pages against the dashboard schema) and `stratabi lint pages/`.

Report which of these ran, and that the deployed path (Terraform, registration, a real
`exec.type: lambda` call, async status) needs the AWS data plane (CLAUDE.md section 7).

## A custom block example: uPlot (`samples/modules/uplot-blocks/`)

StrataBI draws charts with Plotly, but a module can bring another library as a **custom block**: a
self-contained HTML/JavaScript visualization that any dashboard uses through the ordinary `raw_html`
block, installed (hash-checked, versioned) into the developer's own data plane. This folder is a
complete one, a uPlot time-series chart (uPlot 1.6.32, MIT, bundled unmodified with its notice), with
no Lambdas. Read it before writing a block of your own:

| File | What it shows |
|---|---|
| `README.md`, `docs/external-blocks.md` | the module, and the full guide to custom blocks: `block.json`, the `window.StrataBlock` contract, the sandbox, validation, packaging, install, upgrade |
| `llm_context.txt` | how a dashboard uses the block: the tile JSON, the data it expects, every option |
| `blocks/timeseries/block.json` | the block manifest: entry, assets, options schema, an example, the third-party inventory |
| `blocks/timeseries/renderer.html` | the block itself: reads `StrataBlock.options`, `.data` (the tile's rows) and `.theme`, draws with uPlot, redraws on resize |
| `blocks/timeseries/options.schema.json` | what a dashboard may pass in `options` (checked at every render) |
| `module.json`, `dashboards/well-performance.json` | a module page and an ordinary dashboard that use the block |
| `tofu/`, `stratahq-bundle/`, `scripts/stage_bundle.py` | registering the module and staging its bundle for an install |
| `THIRD_PARTY.md`, `blocks/timeseries/licenses/` | the license inventory for the bundled library |

**Look at it without AWS.** `renderer.html` opens straight from disk: without StrataBI it draws its
built-in demo data, so a browser (or your browser tool) shows the chart, its zoom (drag) and reset
(double-click). A browser tool that cannot open `file://` pages can load it from
`python -m http.server 8399 --bind 127.0.0.1` run in `blocks/timeseries/` (then
`http://127.0.0.1:8399/renderer.html`; stop the server after). `stratabi validate
samples/modules/uplot-blocks` checks `module.json` and the dashboard against the schemas.

**Use it in a dashboard.** Point a `raw_html` tile at the installed block and give the tile an
`exec` that returns rows; no `html`:

```json
"block": {"type": "raw_html", "config": {
  "extension": {"module_id": "uplot_blocks", "block": "timeseries", "version": "1.0.0"},
  "options": {"x": "date", "series": ["oil_rate", "water_rate"], "y_label": "bbl/d"},
  "height": "360px"}}
```

**Install it (AWS, CLAUDE.md section 7).** The block renders once it is installed in the data plane:
its files in the system bucket and a row in the external block registry. With StrataCTL, stage the
bundle (`python scripts/stage_bundle.py . <build dir>`) and install it from your own bucket, or run
the module's OpenTofu and `stratactl blocks publish`, as the module's `README.md` shows. The local
mock does not install blocks.

**Choosing it.** The block demonstrates the mechanism. For an ordinary time series, Plotly (with
`plotly_resampler` for long ones) reaches parity, so a uPlot tile in a real dashboard needs a reason
from the HTML rule in CLAUDE.md, like any extension. To write your own block, copy this folder, rename
the module and the block, keep a `third_party` entry and notice for every library you bundle, and
keep it free of network calls: data reaches a block only through its tile.
