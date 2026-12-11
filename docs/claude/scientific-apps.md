# Example modules: interactive apps and big-data results

Read this when your task is a module that is more than a Lambda behind a table: an embedded
application, tiles that follow it, long series, or results too big for one object. Five example
modules in `samples/modules/` are the references. All of them use synthetic data, run on the
local mock with no AWS, and ship the OpenTofu that deploys them properly (`tofu/`: Lambdas, least-privilege
IAM, module and block registration; `tofu test` runs offline). Run one with `python run_local.py --check`
in its folder (`pip install "moto[server]>=5"` first). Each README says exactly what the local run does and does not show.

| Example | Read it for |
|---|---|
| `engine-health/` | an `html_app` tied to native tiles: `setParam`, `triggered_by`, `call` |
| `reservoir-lab/` | native inputs driving sync Lambda tiles, with no HTML extension |
| `vibration-lab/` | async tiles, a shared cache, a prefix result, an extension with `downsample`, `plotly_resampler` |
| `cost-forecast/` | model fitting in Lambda (SARIMA, a driver regression, a backtest) behind native controls, each tile triggered by exactly the controls it reads; an `html_app` that reads those controls with `onParam` and sets one page input from a drawn shape; a forecasting function other modules can call or copy |
| `ed-forecast/` | forecasting and Monte Carlo simulation in Lambda behind native sliders (no HTML extension), each tile triggered by exactly the controls it reads and history tiles that load once; a model checked by blind backtests |

The module contract itself (Lambda event, result keys, manifest, install) is `stratabi design module`
and `docs/claude/modules.md`. This guide only adds how the examples use it.

## Choose the pattern first

Start with the native blocks. The HTML rule from `CLAUDE.md` applies to everything below:

> Use an HTML extension when the existing blocks cannot reach parity, when it adds a view or
> interaction they cannot offer and the reader gains from it, or when the developer explicitly
> overrides the choice. Never use one to restyle or rebuild what a native block already does. Say
> which reason applies.

`engine-health` uses an app because clicking a part of a 3D model is an interaction Plotly does not
offer. `cost-forecast` uses one for its scenario designer because dragging a driver's path over the
horizon sets a shape, not one number, and keeps every other control native. `vibration-lab` uses the
uPlot block for its waveform to show the extension path, and says so;
for an ordinary long line, `plotly_resampler` already reaches parity (it draws the slice tile). Say
which reason applies in your reply, as the rule asks.

## html_app and the app bridge

An `html_app` module has `"module_type": "html_app"` and an `app` section in `module.json`:
`entry` (the front end), `operations` (the only calls the app may make), and an optional `layout`
that puts native tiles on the app's own page. The front end is a packaged block (`"kind": "app"` in
`block.json`) with its scripts bundled: the frame has no network. Its only way out is
`window.StrataApp`.

| Call | Use |
|---|---|
| `StrataApp.setParam(name, value)` | set a page input. `engine-health/app-src/main.js` calls it with the clicked component |
| `StrataApp.onParam(name, fn)` | read a page input, including changes made elsewhere on the page |
| `StrataApp.call(op, args)` | run a declared operation. A sync op resolves to its JSON result; an async op returns a handle for `watch` |
| `StrataApp.watch(handle, onUpdate)` | wait for an async operation |
| `StrataApp.theme(fn)` | theme colours, so the app matches the page |

How the pieces fit, using `engine-health/build.py` as the reference:

1. **Declare the params.** The app tile lists the inputs it sets: `{"type": "html_app", "config":
   {"params": ["component", "engine"]}}`. A param the app sets but the tile does not list is not a
   page input.
2. **Wire the tiles.** Each native tile that should follow the app lists those names in
   `triggered_by` and uses `"load": {"mode": "input"}`. When the app calls `setParam`, they re-run;
   the Lambda reads the values from the tile event's `inputs`.
3. **Declare operations.** Each `app.operations` entry has `op`, `function_id`, `mode` (`sync` or
   `async`) and an `input_schema` (a JSON Schema for `args`, checked before your Lambda runs; still
   validate what you act on). `engine_state` returns the colours the app paints.
4. **Handle the op.** The Lambda receives the ordinary tile event plus `"app": {"op", "args"}`.
   Dispatch on `app.op`, write JSON to `status_context.result_s3_key`, return
   `{"status": "SUCCEEDED"}`. A sync result is at most 1 MB.
5. **Keep it self-contained.** Bundle three.js or any library into the entry (`build_app.sh`); never
   fetch from a CDN. Keep a notice for each library (`THIRD_PARTY_NOTICES.md`).

Locally: the StrataBI SDK has the renderer and the bridge route; what a local run lacks is an
installed module. `engine-health/run_local.py --app` supplies one against the mock (module row and
`module.json`, the app package with its checksums in the external block registry, handlers called in
process in place of AWS Lambda) and serves the real app with the real bridge: `setParam` re-runs the
tiles and `call` returns the colours. Copy `install_app_locally()` to test your own app. It is a
stand-in for the install, so a real deployment still needs `tofu/` (IAM, Lambdas, registration) in an
AWS data plane (`CLAUDE.md` section 7); say that in your reply.

## Sync and async Lambda tiles

- **Sync** (`"sync": true` in the tile's `exec`): the dashboard waits for the response. Use it for work
  that answers in seconds. `engine-health` and `reservoir-lab` set it on every tile, with
  `"timeout_seconds": 20`. Mind the account's Lambda concurrency: a page of many slow sync tiles
  can be throttled; keep them fast.
- **Async** (the default for a Lambda tile): the tile starts a run, shows a building badge and polls.
  The function reports progress and the result through `status_context` (a status writer; see the
  module guide). Use it when the work takes more than a few seconds. `vibration-lab` runs the 51.2 M
  sample generation this way.
- Several tiles that need the same expensive result should not each compute it. `vibration-lab`
  writes the run to S3 once under a lock created with a conditional put (`If-None-Match`); the other
  tiles wait for it and read the cache. Copy that pattern, not the constants.

## Big prefix results

When a result is millions of rows, do not write one object. Set `"result_layout": "prefix"` on the
tile's `exec`: the function writes Parquet parts under the result key and a `_manifest.json` last
(rows, parts, bytes). StrataBI reads parts in parallel and only the columns the tile binds. The
manifest records truncation, and an estimate of memory is made before a big load. Details:
`docs/result-layouts.md`. In the example, `run_local.py` reads the manifest and the parts back with
pyarrow and checks the row count.

## External block extensions and `downsample`

A custom block (`raw_html` with `config.extension`) draws what the page sends it, so never send it
millions of rows. Set `config.downsample` on the tile:
`{"x": "t", "y": ["a"], "max_points": 40000}`. StrataBI reduces the series (a min/max-preserving
downsample) before it reaches the block, and the reduction is for drawing only; the full result stays in
S3. See `samples/modules/uplot-blocks/` for the block itself and `docs/claude/modules.md` for how a
block is installed. In the SDK a block renders only once installed in an AWS data plane.

## The native resampler

`plotly_resampler` is a native block: a `scatter` line trace with `"x": "@t", "y": "@a"` and
`max_points`. It draws a reduced series and, as the reader zooms, re-samples the visible window from
the full series StrataBI holds locally. It renders in the SDK (`stratabi preview`, the mock),
which makes it the first choice for a long line. Plain `plotly` lines over 200,000 points are
downsampled automatically.

## Lint an html_app module

Before you install an `html_app` module, run `stratabi lint <module dir>` on its folder (the one with
`module.json`). It reads the folder as it is, needs no AWS and runs nothing; it prints each finding as
`file:line  severity  rule  message` and exits 1 when there is an error (`--strict` also fails on
warnings, `--all` shows the notes). The dashboards in the folder get the design lint in the same run.
Every mistake the html_app lint finds is silent until the module is installed.
What the rules catch:

| Rule | Catches |
|---|---|
| `app-package` | `app.entry` names no package, or its `block.json` is not `"kind": "app"` with the same entry |
| `param-undeclared` | the app sets a name no app tile lists in `config.params` and no input owns (an error once the module has a page with its app tile); listens to a name nothing declares |
| `param-unwired` | a declared param no tile lists in `triggered_by`, so nothing re-runs |
| `trigger-load-mode` | a tile that follows the app but is not `"load": {"mode": "input"}` |
| `op-undeclared`, `op-unknown-function`, `op-no-schema`, `op-not-handled`, `op-computed` | `call(op)` for an op `app.operations` lacks; an op whose `function_id` is not in `lambdas`; no `input_schema`; no Lambda source names the op; an op computed at run time, which cannot be checked |
| `network` | `fetch`, `XMLHttpRequest`, `WebSocket`, `EventSource`, `sendBeacon`, dynamic `import()`, remote `src`, `href` or `url()`: the frame has no network. Links go through `StrataApp.openExternal` with the host in `app.open_external_hosts` |
| `frame-policy` | the package's page does not begin `<!doctype html><html><head>`: nothing but comments may come before `<head>`, so that the frame's no-network policy comes before everything else |
| `frame-navigation` | the frame navigating (`location = …`, `location.href = …`, `location.assign` / `replace`, `<meta http-equiv="refresh">`), opening a window (`window.open`, `target="_blank"`) or submitting a form (`form.submit()`): the StrataBI Platform refuses each, so no data leaves in a URL. Use `StrataApp.openExternal(url)` or `StrataApp.navigate(path)` |
| `licence` | a vendored or bundled library with no notice in the project, or none that ships in the app package |
| `version` | app files changed since a git release tag published the block version: the stratactl installer refuses changed content under a published block version, so raise `block.json`'s version and the module's |
| `harness` | nothing renders the app locally with a bridge: copy the `engine-health` pattern (`run_local.py --app`) |
| `theme` | the app never reads `StrataApp.theme` (a note) |

The two frame rules also run on every other block package in a module folder (a custom block such as
`samples/modules/uplot-blocks`), printed as `block lint`.

Fix every error. Fix a warning or say why it stays. A lint pass does not show that the app works:
still render it with the local run and say what the run could not show.

## Finishing

Run `stratabi validate` and `stratabi lint` on the dashboards, and `run_local.py --check` for a
module. The `local-pages/` stand-ins show lint warnings that the real module does not have
(inputs that "drive no tile", because the cached stand-ins do not take inputs); do not "fix" the real
page to quiet them. Report what the local run could not show.
