# Changelog — StrataBI SDK

All notable changes. Versions follow `stratabi/__init__.py`.

## [1.9.10] — 2026-12-11

### Product names
- The licensed product is the **StrataBI Platform** and the free, source-available runtime the **StrataBI SDK**,
  everywhere: pages, messages, documents and licenses. Nothing else changes: package names, module ids, commands and
  settings are the same.

**License: SGCL 1.0.2.** The same text with the new names; "StrataBI SDK" replaces both names the definitions had for
this software. No term changes.

### Added
- **The data-plane bundle is on the GitHub release.** Each version's release carries
  `stratabi_dev-<version>-module.zip`, its SHA-256 and `stratabi_dev-release.json`, and the current StrataCTL's
  `stratactl dev install` fetches it from there (`pipx upgrade stratactl`): nothing has to be built or put in a bucket
  first. The bundle carries its version and cannot be built without the Lambda layer.
- `stratabi lint <module dir>` checks that no block or app frame can send its data out, as the StrataBI Platform
  1.9.2 enforces in the browser:
  - `frame-policy` (error): the package's page must begin `<!doctype html><html><head>`, with nothing but comments
    before `<head>`, so that the frame's no-network policy comes before everything else in it.
  - `frame-navigation` (error; a warning inside a bundled library): the frame navigating (`location` assignments,
    `location.assign` / `replace`, `<meta http-equiv="refresh">`), opening a window (`window.open`; `target="_blank"`
    is a warning) or submitting a form (`form.submit()`, `requestSubmit`). The Platform refuses each; an app uses
    `StrataApp.openExternal` or `StrataApp.navigate` instead.
  - Both rules run on an html_app's own package and on every other block package in a module folder (a custom
    block such as `samples/modules/uplot-blocks`), printed as `block lint`. The nine example modules pass.

### Security
- **The Lambda layer is built from a hash-pinned lock.** `<name_prefix>-awswrangler-py313-arm64` is no longer the AWS
  SDK for pandas release zip: `infra/lambda/layer/build_layer.py` (standard library only) builds it from
  `infra/lambda/layer/requirements.lock`: awswrangler 3.18.0 without extras, certifi 2026.11.20, numpy 2.5.5,
  pandas 3.1.2, pyarrow 26.0.1 and four small dependencies, each wheel pinned by sha256; nothing from a package runs
  during the build. It leaves out tests, headers, Arrow Flight and Arrow's S3 filesystem, checks every shared
  library's dependencies, and writes the same zip on any OS: 163.8 MiB unzipped (the old one was 188.7 MiB). It reads
  every Parquet codec (the old one read only Snappy and gzip).
- **Deployed data planes:** run `stratactl dev install` again (or `tofu apply` in `infra/`) to get the layer. Its name
  is unchanged, so the example modules pick it up at their next apply.
- **Run the build before `tofu plan`:** `python infra/lambda/layer/build_layer.py` from the repository root (README,
  `infra/README.md`). A plan without the zip stops with that command. The release workflow builds it into the
  data-plane bundle (the bundle had no layer zip before, since `*.zip` is not in git).
- **Dependency floors raised:** pyarrow 23.0.1, python-dotenv 1.2.2, and scikit-learn 1.5.0 in the `[lambda]` extra.
  `requirements.txt` pins pyarrow 25.0.1 (26 needs NumPy 2; this file pins NumPy 1.26.4), python-dotenv 1.2.4 and
  scikit-learn 1.9.1.
- The data-plane bundle holds only files git tracks, and the Lambda layer.

### Fixed
- **Numbers from a synchronous Athena tile are numbers.** Athena's API answers every value as text, and the tile passed
  it on: a chart drew numbers as labels in the order they came, and a template's `{revenue:,.0f}` did nothing. Whole
  numbers, fractions, decimals and booleans now have the type they have on an asynchronous tile; dates stay ISO text. Two
  things look different, as on an asynchronous tile: a boolean in a card reads `True`, not `true`, and a decimal in a table
  without a `format` reads 12.5.
- **Long ids keep every digit.** A browser holds whole numbers up to 2^53 (about 16 digits) and rounds longer ones, so two
  ids such as 1234567890123456789 and 1234567890123456790 showed as the same number. A column with a number that long now
  reaches the browser as text: in tables (which still sort it as numbers, and write it with separators under `integer`,
  `number` and `currency`; their default filter is a text filter, which finds one exact id), in an external block's or
  embedded app's rows, in a chart's labels, hover text, table cells and `customdata`, on an axis declared
  `"type": "category"`, and as the values of a dropdown that a module fills. Other axes keep numbers. Beside a missing value
  such a column was rounded already while the result was read; it is not any more. `docs/module-lambda-contract.md`, "Long
  ids": JSON you write yourself, and how to compare a value that comes back from the page.
- A figure's `filter` takes a number or a boolean written as text (`"value": "2024"`, `"true"`) on a column of that kind,
  and a number on a text one.
- An external block's or embedded app's rows carry 15 decimals, not 10, when a column holds a fraction smaller than a
  millionth.
- `stratabi dashboards push --name` refuses a name with a folder in it: the app could not list it.
- **The app lists pushed dashboards.** `stratabi dashboards push` and the AWS demo keep one key per dashboard at the
  top of `analyst/dashboards/`; the picker and `/dashboard/<name>` showed only what the Builder had saved.
- **The AWS demo's date columns can be queried.** Its tables now use LazySimpleSerDe, which reads ISO dates (two tiles
  showed a `BAD_DATA` error), the install reads every column of every table before it reports success, and it replaces an
  earlier version's tables: run `stratabi demo aws install` again. Headline numbers are cards, and the tables have
  headers and formats.

## [1.9.9] — 2026-12-06

**Fixes for two 1.9.8 examples**, found by installing all five in a live deployment: the county map would not
install and the clinical-labs trend page was withheld where StrataIndex screens page text. `stratabi lint` now
catches the first kind before an install does. No runtime change.

### Fixed
- `samples/modules/county-map` 1.9.1: the app package listed `THIRD_PARTY_NOTICES.md` as an asset, which the
  installer refuses (assets are scripts, styles, data, images and fonts), so 1.9.8's county map would not install.
  Its four libraries are now `third_party` entries in `block.json`, with their notices under `licenses/`.
- `stratabi lint <module dir>` (app-package) reports an asset or package file of a type the installer refuses,
  before the install does.
- `samples/modules/clinical-labs` 1.9.8: the patient picker lists the 40 patients with the most kinds of flag
  (and the walkthrough's two) instead of all 2,000. Where StrataIndex screens page text, a page is screened up
  to 400 text values and the rest withheld, so 1.9.8's trend page showed "(withheld)". Any patient still opens
  with `?patient=<id>`.

## [1.9.8] — 2026-12-06

**Five more example modules** in `samples/modules/`: finance, healthcare operations, messy clinical data, a map
and a marketing dashboard. Each runs locally with `run_local.py` (`--port` / `--s3-port` to move it) and ships
OpenTofu with offline `tofu test` runs. All data comes from seeded generators in each module; nothing is real.
No runtime change.

### Added
- `samples/modules/cost-forecast`: financial projections for a fictional manufacturer's monthly cost ledger.
  SARIMA with order search, seasonal decomposition, a log-log regression of cost on drivers (headcount,
  production volume, CPI, energy price) with HAC intervals, scenario projections and a holdout backtest, all in
  numpy in the module's Lambdas and cross-checked against statsmodels in its tests. A scenario-designer
  `html_app` sets a driver path by dragging; every other control is native. Lambdas pin numpy to one thread.
- `samples/modules/ed-forecast`: emergency-department arrivals and a midnight bed census on the same SARIMA
  (a weekly season), turned into beds through a length-of-stay model and 1,000 simulated admission paths.
  Native sliders for an arrivals surge, staffed beds and a length-of-stay change; the chance of each day going
  over an alert level; blind two-week backtests.
- `samples/modules/clinical-labs`: a messy synthetic lab feed (censored values, text results, mixed units,
  decimal commas, corrections, duplicates, local codes, timestamps with no zone across a DST change) harmonised
  row by row: nothing is dropped, every forced value is flagged on its row and the raw value is kept. Three
  pages: a patient trend against its reference band, data quality, and a cohort summary where counts of 1 to 10
  are suppressed inside the Lambda. The README covers the hardening points (and that `?input_id=value` in a
  URL sets an initial value, so a shared link can carry an identifier).
- `samples/modules/county-map`: a US county choropleth `html_app` with no basemap and no network (d3-geo,
  topojson-client and us-atlas, ISC, notices included) over synthetic public-health rates. Clicking a county
  sets a page input and four Lambda tiles follow; small counts are suppressed in the Lambda.
- `samples/modules/seo-tracker`: a two-page SEO dashboard for a fictional brand on module Lambdas: KPI cards,
  keyword ranks, landing pages, content decay, Core Web Vitals and backlinks, with five filters.
- The suite runs the clinical-labs and seo-tracker module tests when the real numpy, pandas and pyarrow are
  installed.

### Changed
- `CLAUDE.md` and `docs/claude/scientific-apps.md` list cost-forecast and ed-forecast with the earlier examples.

## [1.9.7] — 2026-12-05

**`stratabi lint` checks html_app modules.** Run on a module folder, it reviews the embedded app and the
tiles it drives through the app bridge before you install anything.

### Added
- `stratabi lint <module dir>`: when the folder is an `html_app` module (module.json with an app package), runs
  the html_app lint and prints `file:line  severity  rule  message`; exit 1 on an error (`--strict`: warnings too;
  `--all`: notes). Rules: app-package, param-undeclared, param-unwired, trigger-load-mode, op-undeclared,
  op-unknown-function, op-no-schema, op-not-handled, op-computed, network, licence, version, harness, theme.
  The dashboards in the folder get the design lint too (vendored and build folders are skipped). Code: `stratabi/core/html_app_lint.py`.

### Changed
- Agent steering (`CLAUDE.md`, `docs/claude/scientific-apps.md`) presents StrataBI as an application platform and a
  BI runtime, and sends agents to `stratabi lint <module dir>` before they install an `html_app` module.

## [1.9.6] — 2026-12-04

**Example modules**: three complete modules in `samples/modules/` that go beyond dashboards, each with a
local runner and OpenTofu. No runtime change. Publishing the engine-health app package needs stratactl 1.9.0 or
later (`stratactl blocks publish`, app packages).

### Added
- `samples/modules/engine-health`: a Three.js `html_app` (three.js r170 vendored, MIT notice included) whose
  part clicks set a page input through the app bridge (`StrataApp.setParam`) and re-run six native Lambda tiles;
  the colours come from an app operation (`StrataApp.call`). Creep, thermal-fatigue and cycle-fatigue life
  models, remaining life with an 80% range, a trend fit with a 95% band. `run_local.py --app` renders the real
  app and bridge locally on a mocked data plane.
- `samples/modules/vibration-lab`: a synthetic gearbox vibration signal (4.1 M samples locally, 51.2 M with
  `VIB_CHUNKS=50`) written as a prefix result; the full waveform in the uPlot extension with `downsample`, a
  slice in the native resampler block, and the spectrum, envelope spectrum and spectrogram computed from every
  sample. Async tiles.
- `samples/modules/reservoir-lab`: native inputs driving sync Lambda tiles: a tank-model reservoir, Arps
  decline-curve fits and NPV at six extraction rates.
- Each example ships OpenTofu for its Lambdas, one least-privilege role per function, log groups and the module
  registration, with offline `tofu test` runs on mocked providers. All data is synthetic.
- `docs/claude/scientific-apps.md`: steering for coding agents on tying an `html_app` to native tiles, sync and
  async tiles, big prefix results, external block extensions and the resampler. `CLAUDE.md` now sends agents
  there when a developer wants more than a dashboard.

## [1.9.5] — 2026-12-03

**Big results straight from S3, and the design pieces the SDK was missing** — dashboard schema
**1.16.0**, as in StrataBI core. Deployed data planes: apply the infrastructure again (`stratactl dev install`,
or `tofu apply` in `infra/`) for the status writer's new fields and the multipart-upload cleanup.

### Added
- **Two result layouts.** A module's dataframe result is one object at `result_s3_key` (`"single"`, the default,
  unchanged), or Parquet parts in a folder of the execution that wrote them, `STEM/<execution_id>/`, plus a
  manifest written last (`"prefix"`, which a tile may ask for with `exec.result_layout`). The manifest is the
  whole result: StrataBI never lists the prefix. A missing manifest or counts that do not add up show "Result
  not finished"; a part outside the execution's folder, a repeated part or another run's key show "Result
  refused", and nothing is read. The status writer keeps `result_layout` and `result_manifest_key`.
- **Reading with pyarrow.** Both layouts, and a single Parquet object of 64 MB or more, are read with pyarrow's
  dataset reader: only the columns the tile binds, row groups in parallel, and a chart's filter applied while
  reading when every trace shares it. pandas is built column by column and Arrow returns freed memory at once.
- **The memory check.** Before a big load StrataBI estimates the memory it needs (from the manifest and the
  Parquet footers) and compares it with what is free: the machine's memory, or a container's limit. A load that
  does not fit shows "Too large to load: ..." with the numbers and what to change, instead of running out of
  memory. Worker processes share their reservations through a small ledger file on Linux.
- **Tables page from S3.** A table whose result has more rows than its `max_rows` (100,000) is no longer cut to
  its first rows: AG Grid asks for rows as the reader pages, and only the row groups holding them are read.
  Sorting and filtering are off for such a table; the note above it says so.
- **External blocks:** `raw_html` `config.downsample {x, y, max_points}` sends a long series to the block
  downsampled (MinMaxLTTB) and reads only x and y.
- **Downloads** of a prefix result: its manifest and a link per part, straight from S3.
- **A result the module cut is shown as cut.** When a module marks its result truncated (in the manifest, a
  Parquet footer's metadata, the status row, or as a fallback the object's S3 metadata), the tile draws a notice
  above the block, for example "Showing the first 50,000 rows: ... cut the result at its row limit (max_rows)".
- The settings are environment variables (`STRATABI_TABLE_MAX_ROWS`, `STRATABI_RESULT_MEMORY_MB`, ...):
  `docs/result-layouts.md`, with `docs/module-lambda-contract.md` for the function's side.
- `card.badge` (schema 1.13.0) is drawn: a short pill at the right of a tile's header, its `detail` on hover. The
  schema accepted it before, but the SDK did not draw it.
- A tile's content slides in as it appears (motion reduced when the system asks for it).
- Infrastructure: the system bucket aborts a multipart upload left incomplete for a day.

### Fixed
- A dropdown no longer opens underneath the tiles after it: page and tile animations fill backwards only, so
  they leave no stacking context behind.

### Changed
- The packaged AI context (schema, LLM contract, module guide, digest) is in step with core again;
  `ai_context.lock.json` records it.
- Tests: `tests/test_big_results.py` (needs the real numpy, pandas and pyarrow: in the unit suite it skips
  itself, so run it on its own; its two shared-ledger tests run only on Linux), `tests/test_result_layouts.py`,
  `tests/test_card_badge.py`, and the dropdown and slide-in cases in `tests/test_page_fade.py`.

## [1.9.4] — 2026-12-03

A security release: upgrade if any dashboard runs Athena SQL with `query.params`.

**Security: SQL `:params` are replaced in one pass, after source macros.** Source macros (`!parquet("s3://...")`) are
resolved on the dashboard's own SQL first, never on what is typed into an input. Then every `:param` is replaced in
one pass, so a value is never read again, and is quoted exactly as before (`O'Brien` becomes `'O''Brien'`; lists,
numbers and booleans are unchanged). A backslash in a value stays a backslash. Tests: `tests/test_sql_params.py`.

## [1.9.3] — 2026-12-02

**Cards sit on the page surface**, as in StrataBI core. Dashboard schema 1.15.0 is unchanged.

### Changed
- Every outlined card (the default for every tile, dashboards included) fills with the page's own background
  (`var(--bs-body-bg)`), its header is transparent, and the AG Grid tables and Plotly charts inside it paint no
  background of their own, so the contents match the card. A solid card (`"card": {"outline": false}`) keeps its
  color fill, and an app module's `ui.card_style` keeps its look.
- Application-style modules (`app`, `multi_page_app`, `html_app`) that set no `ui.card_style` put their cards on the
  app surface by default. `STRATABI_APP_CARD_DEFAULT` (in `.env`) chooses: `all` (the default, every tile as
  `match`), `content` (Markdown, raw HTML and embedded-app tiles only) or `off` (the look app pages had before).
  Dashboards are never affected. The module schema's `ui.card_style` description and the module guide say so.
- Design guide: header cards at the top of a dashboard (the intro, a page title, a one-line caveat) are
  recommended invisible, with no border: `"card": {"show_header": false, "visible": false}`; its example
  dashboard's intro tile does that. Guidance only: nothing enforces it. CLAUDE.md's first dashboard and the
  mock-S3 sample dashboards follow it.
- The packaged AI context (schema, LLM contract, design, module and table guides, digest, design lint, gallery)
  is in step with core again, and `ai_context.lock.json` records it (1.9.2 shipped the new copies with the old
  lock, which still named schema 1.14.0).
- Tests: `tests/test_dashboard_targeted.py`.

## [1.9.2] — 2026-12-02

**Async tiles: a finished run no longer shows as running, and an older run no longer overwrites a newer
one** — dashboard schema **1.15.0**, as in StrataBI core. Deployed data planes: apply the infrastructure
again (`stratactl dev install`, or `tofu apply` in `infra/`) to get the new status writer, the async
Athena Lambda's change and its invoke config.

### Fixed
- A finished async tile could go back to RUNNING. A module reports RUNNING and then its final status as two
  separate asynchronous invokes of the status writer; Lambda does not order them and retries a throttled one
  for hours, so a late RUNNING could overwrite SUCCEEDED. The status writer now never lets an active status
  replace a final one.
- An older run could overwrite a newer one. Every Lambda invocation now carries `status_context.execution_id`,
  and the status writer applies a report only to the row of the same execution and never over its final
  status. A late report from an older execution is dropped and logged as superseded (the writer answers
  `{"ok": true, "applied": false, "reason": "superseded"}`). A report without an execution id is written as
  before.
- The async Athena Lambda no longer raises after it reports FAILED: with Lambda's default of two retries the
  same SQL ran again and could turn the FAILED row back to RUNNING. Its event invoke config (`infra/main.tf`)
  allows no retries and names the status writer as its `on_failure` destination.

### Added
- The status writer reads Lambda failure-destination records: a Lambda timeout becomes `TIMEOUT`, an error
  `FAILED` ("did not start" for an event that expired), with a message StrataBI writes itself, never the
  payload or the provider's error text. Module functions that tiles invoke asynchronously should set no
  retries and the status writer as their `on_failure` destination (`stratabi design module`).
- Deadlines. Every sync Lambda tile event, and an async one whose tile sets `exec.timeout_seconds`, carries
  `budget_ms` and `deadline_epoch_ms`; a module stops before the deadline and answers
  `{"status": "TIMEOUT", "message"}`. `TIMEOUT` is a status of its own, and the tile shows
  "Timed out: <message>".
- Sync Lambda tiles (`exec.sync`): the default wait is 25 s (`STRATABI_SYNC_LAMBDA_TIMEOUT` in `.env`; it was
  a fixed 30 s), which a tile's `exec.timeout_seconds` may lower or raise up to 120. StrataBI waits the budget
  plus 5 s, then fails the tile with its own "Timed out" message instead of a raw read timeout. A sync answer
  of `RUNNING` fails with a clear message.
- Sync tiles that read data (`load_once`, `input`, `interval`) reuse their last SUCCEEDED result for the same
  inputs on a page load, an input change or a tick of the page clock. ▷, Refresh, actions, embedded-app
  operations, and `manual` and `always` tiles call the Lambda every time.
- Async Lambda tiles: StrataBI sets no time limit. With a declared `exec.timeout_seconds` (no maximum),
  polling fails a run not finished 60 s after its deadline as "Timed out"; without one, the 15-minute
  no-report rule stays.
- Dashboard schema 1.15.0: `exec.timeout_seconds` has no fixed default and no maximum (a sync tile still waits
  at most 120 s). The packaged module guide, LLM contract and digest describe the deadline, TIMEOUT, the
  execution lock and the failure destination (byte-identical to core).
- Tests: `tests/test_lambda_deadline.py`, `tests/test_status_writer_executions.py`.

## [1.9.1] — 2026-12-01

Documentation and packaging only; the runtime, the CLI and the dashboard schema (1.14.0) are unchanged.

### Changed
- Coding-agent steering no longer tells the agent how to answer "why would I need the StrataBI Platform?". The section in
  `docs/claude/license.md` (what to say, the paid catalog, and to close with pricing and a sales call) is removed,
  with its pointer in `CLAUDE.md` and its row in `docs/claude/SOURCES.md`. The license facts stay: what you may,
  may not and must do, and that a commercial license exists for what the SGCL does not allow.
- README: the StrataBI Platform is described as what it is, installed into your own AWS account and not SaaS, instead of as
  hosted. Agents had read that as "buying it lets you host or resell StrataBI
  for others"; what a commercial license allows is set by its own terms.
- Package classifier: `Development Status :: 5 - Production/Stable` (was `4 - Beta`).

## [1.9.0] — 2026-12-01

**License: SGCL 1.0.1.** Four cross-references now point where they were meant to: Article 2's definition of an
Authorized Developer Environment (Section 12), the trademark clause in Article 5 (Article 10), Article 7 Section 1
(Section 2, module independence) and the remedy for non-compliant distribution in Article 8 (Article 19). No
other wording changed. The license's "Last revised" and "Effective Date" are this release's date.

**Markdown with basic HTML** — dashboard schema **1.14.0**, as in StrataBI core.

### Added
- A markdown block can opt in to a safe, non-executable subset of HTML with `"html": "basic"` in its config: line
  breaks, two- and three-column notes, callouts, badges, `<details>`, tables with `colspan` / `rowspan`, links and
  inline images. Without it (or with `"html": "none"`) Markdown renders exactly as before, every tag shown as text.
- It runs on the server in three independent layers: markdown-it-py turns the Markdown into HTML, nh3 sanitizes it
  against a fixed allowlist, and the result is built into Dash components (no innerHTML). Anything unknown is dropped.
- Layout and colour through a class vocabulary drawn from the theme's tokens, light and dark: `md-cols-2`,
  `md-cols-3`, `md-callout-info|warn|ok|bad`, `md-badge`, status pills `md-badge-info|ok|warn|bad|muted` (alone or
  with `md-badge`, also inside Markdown table cells), `md-muted`, `md-accent`, `md-left`, `md-center`, `md-right`,
  `md-nowrap`. No `id`, `name`, `data-*`, event handlers or other classes.
- Inline `style` attributes are kept, filtered declaration by declaration: colour, background-color, opacity, font,
  text, spacing, padding, margin, border, width and display properties, with values only from non-negative bounded
  lengths, `#hex`, `rgb()`/`hsl()`, `var(--bs-*)` and keywords. No `url()` or other function, `position`, `z-index`,
  `transform`, `!important`, quotes, escapes or comments; the container clips its own painting.
- A Markdown table column's alignment `:--` / `:-:` / `--:` becomes `md-left` / `md-center` / `md-right`, and
  `markdown.config.style` puts a style dict on the block's container, as on the other blocks.
- Markdown tables (plain and basic HTML) get a quiet header over a rule, hairlines between rows, a hover tint and
  tabular figures; a wide table scrolls inside its tile.
- Links only to `http`, `https`, `mailto` and paths on the same site, opened in a new tab with
  `rel="noopener noreferrer nofollow"`; images only as `data:` PNG, JPEG, GIF or WebP.
- Template values from data rows are HTML-escaped before they fill the template, so data cannot add markup; results
  from Lambda modules and S3 go through the same sanitizer. Limits: 200,000 characters and 10,000 tags per block;
  content whose links, images, autolinks, emphasis or tags would take too long to read is refused before it is read,
  as are more lines outside fenced code, or table cells, than the tag limit allows.
- Tests: `tests/test_markdown_html_style.py` and `tests/test_markdown_html_limits.py` as well.
- `markdown.config.dangerously_allow_html` is marked deprecated in the schema: it was never honoured.
- New dependencies: `nh3`, `markdown-it-py`. Tests: `tests/test_markdown_html.py` and a browser test,
  `tests/test_markdown_html_browser.py` (Playwright; skipped without it).

### Embedded applications (`html_app`), schema 1.14.0 / module schema 1.6.0, AG Grid 35.3 pinned
As in StrataBI core (the schemas, docs and design lint are byte-identical copies).
- **`html_app` modules** run here: `/dashboard/apps/<module_id>` shows the module's own front end as one tile
  that fills the page, and the `html_app` block places it on any dashboard. The front end is installed like an
  external block (`"kind": "app"`), runs in the same sandbox (null origin, no network), and reaches its module only
  through the host bridge (`window.StrataApp`: `call`, `watch`, `setParam`, `onParam`, `download`, `navigate`,
  `openExternal`, `theme`, `copy`, `resize`; `assets/strata_app_bridge.js`).
- `POST /_strata/app/op` runs a declared operation as an ordinary tile run of the module's Lambda in your
  account, with `app: {op, args}` added to the event. The StrataBI SDK has no sign-in, RBAC or tile seal, so
  the route checks the `X-Strata-App` header and Origin, that the op is declared, the args against its
  `input_schema`, sizes (256 KB in, 1 MB out) and rates.
- Installed blocks may opt in to the page's inputs with `"bridge": ["params"]`; a block never calls a Lambda.
- Schema fixes: `raw_html.config.sandbox` is in the dashboard schema; an `app` module is described by its
  top-level `layout`.
- `dash-ag-grid==35.3.0` (AG Grid 35.3.1 Community) is pinned and the grid's CSS is served from the app itself
  (`stratabi/themes/ag-grid/`), not cdn.jsdelivr.net.
- New `data/docs/table_guide.txt`; the design guide's "Native, extended, embedded or standalone" section; design
  lint 1.14.0 warns on Enterprise-only grid options and on `raw_html` that rebuilds a table.
- Found while building StrataLake's app (as in core):
  - An optional `app.layout` (module schema 1.6.0) places the app tile beside native tiles on the module's own
    page. Without it the page is the app alone.
  - `watch` passes the module's progress message while a run goes on.
  - `watch` returns a non-JSON result (CSV, Markdown, a file) as an `artifact` {format, name, bytes, text?}
    instead of an error. `download` names the file by what was written.
  - The route keeps the order of keys (Flask's `jsonify` sorted them).
- An embedded app's own parameters take their value from the link (as in core). The hidden input behind a
  parameter no control owns started empty, so `?run=<id>` never reached the app or the tiles that name it (the
  bridge prefers the page's inputs over the URL); it now starts with the URL's value. Tests:
  `tests/test_html_app.py`.
- `?page=<page_id>` on `/dashboard/apps/<module_id>` opens that page of a multi-page module first (as in core), so
  a link can land on one page; other `?name=value` parameters already set that page's inputs. An unknown id falls
  back to the default page, and a tab the person then picks wins. Tests: `tests/test_module_page_param.py`.

**Try it without AWS** — a guide for coding agents and a no-AWS authoring loop.

### Added
- `CLAUDE.md`: install, the Quick Demo, previewing and checking dashboard JSON, a first dashboard,
  what the renderer does and where to see it, and the optional AWS path, with expected output.
- `stratabi validate <file|dir>` — checks dashboard JSON against the packaged schema offline and
  lists every error with its path (a misspelt block type names the allowed types).
- `stratabi preview <dir|file>` — serves a folder of dashboard JSON in local mode (the mode the
  Quick Demo uses), with no data plane; files are re-read on each page load.
- `samples/mock-aws/`: `serve.py` runs the app against an in-memory S3 (moto) seeded with synthetic
  tables and artifacts (`--data` adds your own files, `--check` runs and renders every tile without
  a browser), and two dashboards of `cache` tiles: KPI templates and an indicator, `split_by`,
  transforms, a formatted AG Grid table, a 1,000,000-point series, artifacts, and the manual and
  interval load modes.
- CLI output is UTF-8 when piped: on Windows the `🐒🔨` sign-off raised `UnicodeEncodeError` (exit 1,
  after the work was done) when a coding agent or CI read the output.

**Dashboard schema 1.12.0** — the renderer matches StrataBI 1.12: `@col[i]`, `split_by`,
`transforms`, indicator scalars, bubble scaling, markdown `template`, table `column_defs[].format`,
and the slider trigger fix.

### Added
- `stratabi lint <file|dir>` — StrataBI's own design review, offline;
  `stratabi design guide|digest|contract|module|examples` — the design guide, compact contract,
  module guide and reference dashboards, for you or your own coding agent.
- The samples follow the design guide (live KPI cards, theme colors) and lint 100.

**Runtime parity with StrataBI core 1.8.0 + its unreleased large-data work** — dashboard schema
**1.11.0**. Dashboards and module pages written here render the way they will in the StrataBI Platform.

### Added
- **Compact controls** (schema 1.8.0): invisible cards (`card.visible: false`, `card.border` to box
  a group), the run button beside its control (`controls.run_position`), labels beside inputs
  (`label_position` / `label_width`).
- **External HTML blocks** (schema 1.9.0): a `raw_html` tile can name an installed block
  (`config.extension = {module_id, block, version}`), rendered in a sealed, network-less frame from
  checksummed files. New data-plane table `<prefix>_external_blocks` (read-only for the local
  runtime; `STRATABI_EXTERNAL_BLOCKS_TABLE` in the `.env` preview). There is no access control in
  the SDK, and a block renders once installed in your data plane (no draft previews).
- **`card.timestamp`** (schema 1.10.0): "Updated <time>" at the foot of a tile, in your clock.
- **`/dashboard/<id>` deep links** work (the route was parsed but never registered, so it 404'd).

### Performance (large data)
- Bound columns reach Plotly as NumPy arrays, not Python lists (5M points: 21 s → about 1 s).
- `plotly_resampler` is rebuilt on MinMaxLTTB (`tsdownsample`): at most `max_points` (2,000) per
  line trace, and **zooming redraws the visible window in full detail**. Spills for zoom go to
  `STRATABI_RESAMPLE_DIR` (default: your temp folder).
- `plotly` line traces longer than 200,000 points (`STRATABI_PLOTLY_AUTO_RESAMPLE`) are drawn the
  same way; `resample: false` keeps every point.
- `table`: at most `max_rows` (100,000; `STRATABI_TABLE_MAX_ROWS`) rows go to the browser, with a
  note.
- Only the columns a chart binds (or a table's plain `column_defs` name) are read from a parquet
  result, by ranged S3 GETs; `STRATABI_COLUMN_PROJECTION=0` turns it off.
- Dependencies: `plotly-resampler` removed; `tsdownsample`, `orjson`, `numpy` listed directly
  (they came in through it before).

### Fixed
- A tile slower than the page clock now shows its result (each tile takes ticks through a gate and
  answers one before the next is sent), and `load.mode: "always"` async tiles poll the run they
  started instead of starting another on every tick.
- No "nonexistent object" console errors from module controls when the dashboard page is not
  mounted.
- After a Dash upgrade, stale lazily-loaded component chunks no longer bounce navigation to `/`
  (unfingerprinted component assets revalidate).
- Page changes fade in, so the brief "Tile not found" / "config not loaded" states between pages
  are not flashed.
- Release workflow: the Windows smoke job failed on every tag from v1.7.4 to v1.7.9 although the package was
  fine. A PowerShell step ends with `exit $LASTEXITCODE`, so the preflight's expected non-zero exit (no AWS on
  the runner) failed the job. The job now fails only on a real problem (build, clean install, `--version`, an
  unexpected preflight failure, or `stratabi validate` on the packaged gallery), and the PyPI upload waits for
  it. The build also checks that the wheel ships every file git tracks under `stratabi/`. Only a version tag
  uploads to PyPI: a manual run of the workflow builds and tests, and skips the upload.

### Security
- `raw_html` frames keep their sandbox: a dashboard's `sandbox` can adjust flags but not drop the
  sandbox or combine `allow-scripts` with `allow-same-origin`, unless you set
  `STRATABI_RAW_HTML_TRUSTED`.
- Framing policy available (`STRATABI_FRAME_ANCESTORS`, e.g. `'self'` when serving on
  `--host 0.0.0.0`). Off by default here, so editor preview panes can show the local app.

### Removed
- **Git-registered dashboards (dashboards-as-code) are a StrataBI Platform feature** and are no
  longer part of the SDK: the data plane no longer manages the
  `<prefix>-dashboard-git-registry` table (an existing table is forgotten by OpenTofu, not
  deleted — remove it yourself if you no longer want it), `STRATABI_DASHBOARD_GIT_REGISTRY` and
  the `git_registry_table` output are gone, and every Builder save is a new artifact. Keep your
  dashboard JSON in your own repository and upload it with `stratabi dashboards push`. The data
  plane now needs OpenTofu 1.7+.

### Not in the SDK (unchanged)
- Sign-in verification (`auth_mode`, ALB / JWT tokens), RBAC, the `?dev=` developer preview and
  block drafts (StrataForge, in the Platform), public-demo mode, git-registered dashboards.
  `tests/test_sdk_boundary.py` now checks for these, and that the data plane creates no
  Platform registries or hosting resources.

## [1.7.9] — 2026-11-16

- **Design guide for AI-built dashboards** (`data/docs/design_guide.txt`): outlined cards, a color
  story (secondary = controls, primary = headline results, info = supporting charts/actions,
  warning/danger only for exceptions), left control stacks, size-to-content widths, native blocks
  over HTML (stored as minable data), input tiles with headers and defaults, refresh vs ▷ buttons,
  common validation mistakes — plus a worked example (validated in tests). Sent with every Builder
  / home AI request and included in **LLM Contract** for bring-your-own agents.

## [1.7.8] — 2026-11-16

- Failed tiles render as an outlined alert with a short title and the AWS code/operation as a detail
  line — same as core 1.7.29.

## [1.7.7] — 2026-11-15

- Dash 4.5; `controls.run_icon` (`refresh` ↻ / `play` ▷, schema 1.7.0); colored app cards keep their
  color on the module surface — same as core 1.7.27.

## [1.7.6] — 2026-11-15

- AG Grid icons (sort arrows, menus) no longer render as boxes; new `StrataCopyCell` cell renderer
  (`{"field": "Error", "cellRenderer": "StrataCopyCell"}`) — same as core 1.7.25.

## [1.7.5] — 2026-11-15

**Runtime parity with StrataBI core 1.7.23** — dashboard schema **1.6.0**, module schema **1.4.0**.
Same dashboard and app runtime as the StrataBI Platform, so what you build here behaves the same when it ships.
Platform-only surfaces stay out (see "Not in the SDK" below).

### Added
- **Apps playground.** `/dashboard/apps/<module_id>` routes are registered, so module apps open from
  the navbar. Module `ui` settings work: `show_refresh` / `show_status` (toolbar buttons on app
  pages) and `card_style` (`match` / `muted`). Page tabs keep input choices across tab switches,
  and `dashboard_source` pages reload on Refresh.
- **`exec.sync`** Lambda tiles (+ `exec.timeout_seconds`) and **`inline_html`** sync responses.
- **Module contract fields** `actor`, `actor_verified`, `auth_mode` and `trigger` in every Lambda
  event. The SDK has no sign-in, so the actor is always the unverified shared actor
  (`anonymous`, `false`, `none`) — exactly what a deployment without auth sends. Build modules to
  treat `actor_verified: false` as "no individual user".
- **Layout + loading:** `position.stack` (a column of tiles beside a tall one), reserved tile
  heights, `load.keep_previous` (last result stays up while a run is in flight; failures marked
  stale), static tiles rendered at build time, empty-result notes.
- **Building badge.** Loading tiles show a working-word badge (*Drilling…*, *Smelting…*,
  *Stratifying…*) with a quiet *Refresh to check* hint. Set your own per tile with
  **`tile.flavor_text`** (string or list, schema 1.6.0).
- **Theme-aware charts** — plotly `config.theme_colors: true` (or `STRATABI_PLOTLY_THEME_COLORS=1`).
- `/dashboard/<key>` and `?input_id=value` URLs select a dashboard and seed its inputs.
- Stale async runs (no completion within 15 min) are marked FAILED with a retry hint.

- **`triggered_by` can name an action tile:** when its ▷ run finishes, those tiles re-run (lists
  and dropdowns refresh after Create/Save/Delete).
- Markdown tiles take theme accents; wide markdown tables scroll inside the card.

### Fixed
- **`dashboard_source` session dashboards load** from the system bucket (`STRATABI_BUCKET` was read
  and is unset on standard installs).
- **`triggered_by`** matches an input tile id or its `input_id` (tile ids never matched before).
- **`input_range` sliders feed the input store** (their value never reached tiles) and show the
  chosen value on the handle.
- Builder schema validation uses draft 2020-12 and names the failing field
  of a block (e.g. `/layout/0/block/config/height`) instead of "not valid under any of the given
  schemas"; it is never silently skipped.

### Removed
- Leftover Platform code: dashboard recents (wrote to a table the SDK doesn't have and only
  the Platform home reads), the unreachable favorites/pins overlay logic and its ⭐/📌/🕘 option
  icons in the dashboard list, the empty `core/icons.py`, an unused status store, and the unused
  Bedrock model id / generation prompt in `ai_helpers` (now documented as the LLM-context +
  schema helpers for bring-your-own-AI).
- `infra/README.md` and `infra/smoke_test.sh` described the hosted Platform topology (ALB, ECS,
  favorites/pinned/recents tables); they now match this data-plane-only module.

### Not in the SDK (by design)
Favorites, pins, the git-registry toggle, RBAC, sign-in, the workspace home page, template previews
and direct AI generation are Platform features. Bring your own agent: the bundled LLM contract
and schemas (and **Copy LLM context** in the Builder) are the reference for building and testing
your tooling. `tests/test_sdk_boundary.py` keeps it that way.

## [1.7.4] — 2026-11-08

Fixes from the 1.7.3 retest (N11–N18), completing the partials from 1.7.3.

### Fixed
- **N7/N12 — the app now starts with only `AWS_REGION` set, and `import stratabi.core.runner`
  works without a region.** All import-time boto3 clients/resources (runner, status_store,
  lambda_runner, s3_loader, source_macros, app) are now created lazily with an explicit
  region, and the CLI normalizes `AWS_REGION → AWS_DEFAULT_REGION` before importing the app.
- **N11 — a failing tile shows the error instead of a blank 500.** `update_tile` catches
  execution exceptions and renders them (friendly text for missing/expired credentials),
  recording FAILED.
- **N15 — `table` blocks render with no config.** The AG Grid id defaults to a stable
  per-tile id instead of `None` (which Dash rejected); `grid_id` is now allowed by the schema.
- **N17 — the download button works for async Athena/Lambda tiles**, presigning the
  latest SUCCEEDED result; it now shows by default only where an artifact exists (cache
  and async tiles).
- **N18 — the download modal's Close button now closes it.**
- **N14 — async tiles no longer stick on "Processing…".** Dashboards with any async tile
  auto-enable status polling (5s) regardless of `interval_enabled`.
- **N4 — the demo "most delayed orders" gradient now actually appears** (bumped the demo
  cache version so the regenerated data ships).

### Changed
- **N16 — the Builder's Save now runs the same schema validation as the CLI** and warns
  (with the first error) when a dashboard won't pass `dashboards push`.
- Docs/schema: `depends_on` marked reserved; `interval_enabled` notes async auto-polling.

## [1.7.3] — 2026-11-08

Fixes from the 1.7.2 retest (Linux no-AWS, and Windows against live Athena).

### Fixed
- **N8 — parameterised tiles no longer 500 on first load.** A filtered tile ran before
  the input store was populated and raised "Missing input for SQL param". The tile now
  seeds input defaults from each `input_select`/`input_range` block's `value` on load,
  and shows "Waiting for input…" instead of raising when a value isn't available yet.
- **N1 — demo dashboard no longer throws a 500 from the status poller.** The poller hit
  DynamoDB in local mode (`NoCredentialsError`); it now returns early when `MODE=local`.
- **N7 — `import stratabi.core.runner` works without a region.** The Lambda client and
  module-registry table are created lazily instead of at import time.
- **N6 — the bundled LLM contract no longer leaks a foreign account or a placeholder
  URL.** Examples use `<your-system-bucket>` (substituted with `STRATABI_SYSTEM_BUCKET`
  at assembly time), and the schema link points at the real schema URL.

### Changed
- **N2** — in local/demo mode the startup log says `mode=local (demo)` instead of
  printing `STRATABI_SYSTEM_BUCKET=None`.
- **N3** — markdown-block tables (e.g. the demo "Key metrics" tile) get cell padding so
  labels and values no longer collide.
- **N4** — demo "days late" uses a skewed 1–30 spread so "most delayed orders" shows a
  gradient instead of every row tying at 9.
- **N9/N10** — `depends_on` marked reserved/not-enforced (schema + docs); the LLM
  contract now tells the model to set `triggered_by` on input-bound tiles.

## [1.7.2] — 2026-11-07

Fixes from a first-time new-user install test (pipx, Windows + Linux).

### Fixed
- **`.env` is now loaded when installed via pipx/pip.** `load_dotenv()` searched from
  the installed package directory (site-packages), so a `.env` in the user's working
  directory was ignored and `--check` reported missing `STRATABI_*` even when the file
  was correct. Both the CLI and the app now use `find_dotenv(usecwd=True)`, and
  `--check` prints which `.env` it loaded (or "none found in <cwd>").
- **`stratabi demo quick` (no-AWS demo) now shows its dashboard.** The dashboard/builder
  pickers always read from S3; in local mode they now read the on-disk demo dashboard
  directory, so the ForgeWorks demo lists and renders with no AWS configured.
- **Builder → "LLM Contract" no longer crashes.** Restored `load_core_contract()` /
  `load_local_schema_text()` (and the missing module `logger`) in `ai_helpers`, and the
  core LLM contract (`data/docs/llm_contract.txt`) now ships in the wheel.
- Fixed an undefined `get_s3_client` reference in `loader.load_dashboards_s3`.

### Changed
- Monaco editor assets are no longer auto-injected on every page (`assets_ignore`),
  eliminating the `define is not defined` console spam and duplicate worker definitions;
  the editor loads only on the Builder via its own loader.
- `--check` polish: each fix hint prints under its own line, aligned status tags, says
  when the region defaults to `us-east-1`, links the docs, and fixes the install hint
  (`stratabi`, not `stratabi-dev`). New `--check --online` runs `sts:GetCallerIdentity`
  and `s3:HeadBucket` on the system bucket.

### CI
- Added a gating `ruff --select F821` (undefined-name) lint and a Windows smoke job to
  the release workflow.

## [1.7.1] — 2026-11-06

### Security
- **Closed a remote-code-execution footgun in `python -m stratabi.app`.** The
  `__main__` block ran the dev server with `debug=True` on `0.0.0.0`, which exposes
  the Werkzeug interactive debugger (arbitrary code execution) on every interface.
  It now binds `127.0.0.1` with debug **off**, matching the `stratabi` CLI; opt in
  per-env with `STRATABI_HOST` / `STRATABI_DEBUG`. The supported entry point remains
  the `stratabi` command.
- **`raw_html` block now sandboxes its iframe** (`sandbox="allow-scripts allow-popups"`,
  omitting `allow-same-origin`) so embedded scripts run in a null origin and cannot
  reach the app's cookies/localStorage. Override per block via `sandbox` (or `null`
  to opt out). Brings the community block in line with the Platform runtime.

### Changed
- All dev-server launch paths (`stratabi`, `stratabi demo quick`, and the
  `stratabi.app` `__main__` fallback) now run the Flask server with `threaded=True`
  so a slow tile no longer blocks concurrent requests from the same browser.

### Changed (parity with the Platform runtime)
- Plotly and Plotly-resampler blocks now hide the Plotly logo (`displaylogo: false`)
  and show the mode bar on hover instead of always, matching the Platform's blocks.
- Responsive navbar: collapses to a hamburger below the `md` breakpoint so the app
  is usable in a narrow/portrait browser window (e.g. a tool opening `127.0.0.1`).

### Docs
- Reworked the architecture diagram (README) to drop the box verticals, which PyPI's
  web font rendered at a different width and misaligned. Now uses horizontal rules only.

## [1.0.3] — 2026-08-02

### Added
- **Quickstart** in the README: a 0-to-dashboard walkthrough (install → `--check`
  → `stratactl dev install` → `stratabi dashboards push`).
- Guidance on **`pipx` vs `pip`** for installing the StrataBI SDK, and how to
  uninstall the data plane via `bootstrap --destroy`.

### Changed
- README now points to the website Installation Guide as the canonical source;
  removed the superseded `QUICKSTART.md`.

## [1.0.2] — 2026-07-29

### Added
- StrataBI SDK **splash page** at `/` (`pages/home.py`): orients a developer
  and links to the Builder and Dashboard; the navbar logo now links home.
- **`stratabi dashboards {push,ls,rm}`** — a thin, AWS-native funnel that validates a
  dashboard against the packaged schema and uploads it to `analyst/dashboards/`.
  Added `jsonschema` dependency.
- Sample dashboards under `samples/dashboards/` (a static one and an Athena template).

### Fixed
- **Default dashboard renders again**: rewrote `infra/bootstrap/default.json` to the
  current schema (`block:{type,config}`, `position:{row,order,width}`) — the old shape
  was silently skipped by the renderer.
- Navbar "Builder" link pointed at the empty root (`/`); now points at `/builder`.
- Quieted werkzeug's per-request access log (override with `STRATABI_ACCESS_LOG=1`).

## [1.0.1] — 2026-07-26

### Fixed
- Resolve the navbar logo (and packaged assets) relative to the package rather than the
  working directory — fixes a startup crash after `pipx install` (`stratabi/assets/logo.png`
  not found when launched from outside the repo root).
- Use absolute imports in the `pages/` modules so Dash `use_pages` no longer raises
  "attempted relative import beyond top-level package" on an installed package.
- `build_module_bundle.py` ships the full `infra/` tree into the bundle's `tofu/`
  (Lambda sources, prebuilt Lambda/layer archives, seed JSON) so the StrataCI runner's
  `tofu plan` resolves every `${path.module}` file reference.

### Changed
- CLI help/hint text refers to the `stratabi` command (dropped stale `stratabi-dev`
  references).

## [1.0.0] — 2026-07-26

### Added
- `pyproject.toml` — pipx-installable as `stratabi-dev`; console script
  `stratabi-dev`; dynamic version; custom source-available license metadata (SGCL v1.0).
- `stratabi/cli.py` entrypoint: `--help`, `--version`, `--host` (loopback default),
  `--port`, `--debug` (off by default), `--check` preflight. `/healthz` retained.
- `build_module_bundle.py` — deterministic data-plane module bundle + SHA-256 +
  release manifest; resolves the theme-path coupling inside the bundle.
- `bundle/stratabi-module.json` runner manifest (data-plane, first-party permissions).
- `SECURITY.md`, `CONTRIBUTING.md` (SGCL-aligned), release CI scaffold.

### Changed
- README rewritten to lead with the SGCL notice, pipx + manual paths, cost/support
  notices, and the CLI.
- Dependencies split: local-runtime deps only in the default install; heavy Lambda/
  build libs (awswrangler, scikit-learn, fastparquet, numpy) moved to a `[lambda]` extra.

### Licensing
- Placed the authoritative SGCL v1.0 as `LICENSE.md` (+ canonical `LICENSE.docx`);
  removed the obsolete v0.3 draft.

### Housekeeping
- `.gitignore` now excludes `terraform.tfvars`/`*.auto.tfvars` and packaging caches.
