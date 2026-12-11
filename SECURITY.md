# Security — StrataBI SDK (`stratabi_dev`)

This file records the security posture of StrataBI SDK as built: what it is allowed to do, who may use
it, where data can go, the choices we made and why, and what to check and configure yourself. It is for
your own due diligence; where the code does not settle a point it says **not determined**. It describes
StrataBI SDK 1.9.10 as of 2026-12-11 (section 14). Each example module in `samples/modules/` has its own
`SECURITY.md`.

## 1. What it is, and its trust boundaries

StrataBI SDK is a source-available local runtime: the `stratabi` Python package (a
Dash/Flask app in `stratabi/`) that you run on your own machine, and an OpenTofu data plane (`infra/`)
that you deploy into your own AWS account. The app serves `http://127.0.0.1:8050` by default and calls
AWS with your credentials. It is a developer and evaluation tool for one person, with no sign-in. It is
not a module and has no `module_type`; StrataCI installs the data plane as the bundle `stratabi_dev`
(`bundle/stratabi-module.json`).

| Component | Where | What it does |
|---|---|---|
| Local app | `stratabi/` (the `stratabi` command) | Dashboard, Builder and module pages; runs tiles (S3 reads, Athena queries, module Lambda calls); serves the app bridge route `POST /_strata/app/op` |
| CLI tools | `stratabi validate`, `preview`, `lint`, `design`, `dashboards`, `demo`, `--check` | Schema check, local preview, design and `html_app` lint, packaged guides, dashboard upload, the ForgeWorks demo, a preflight |
| Async Athena function | `infra/lambda/athena_async/` as `<name_prefix>-athena-async` | Runs a tile's Athena SQL, writes the result as Parquet to the system bucket, reports run status |
| Status writer | `infra/lambda/status_writer/` as `<name_prefix>-status-writer` | Writes run status that functions report (and Lambda failure records) to the tile status table |
| Lambda layer | `<name_prefix>-awswrangler-py313-arm64` | AWS SDK for pandas (awswrangler) for the async Athena function and module functions |
| Storage | system bucket `<name_prefix>-system-<account>`; DynamoDB `<name_prefix>_tile_status`, `_module_registry`, `_source_registry`, `_external_blocks`; Glue database `stratabi`; Athena workgroups `<name_prefix>-wg-NN` | Dashboards, themes, module manifests, installed blocks, results; run status; registries |
| Mock S3 | `samples/mock-aws/serve.py` | In-memory S3 (moto) on 127.0.0.1, for work without an AWS account |
| Example modules | `samples/modules/` | Synthetic-data examples with their own OpenTofu |

Trust boundaries:

- **Browser to local app.** The app does not authenticate requests. Anyone who can reach its port uses
  it with the full rights of the process's AWS credentials (section 3).
- **Local app to AWS.** The app calls S3, DynamoDB, Lambda, Athena and Glue (and STS for
  `stratabi --check --online`) through the standard AWS credential chain. It trusts what it reads from
  your account: dashboard JSON under `analyst/dashboards/`, module manifests under `analyst/modules/`,
  the module registry (which names the Lambda functions it invokes), the external block registry and
  the tile status table. Whoever can write those can change what the app renders and which functions
  it calls.
- **Local app to module functions.** Tile and app-operation events carry page inputs and a
  `status_context` (where to write the result, run keys). Module functions write results to the system
  bucket and report status; the app acts on those reports (section 11).
- **Async Athena function.** Runs the SQL in its event (`resolved_sql`) in the workgroup and database
  the event names, with its own role, and writes the result to the location in `status_context`. Any
  principal allowed to invoke it can do the same.
- **Status writer.** Accepts reports from any principal allowed to invoke it, under the checks in
  section 6.
- **Frames.** Inline HTML, installed blocks and embedded apps run in sandboxed frames inside the page
  (section 7).

No Shaleio service is in any of these paths. The app makes no network calls other than to AWS APIs and
makes no model calls.

## 2. Identities and permissions

The app has no identity of its own: it acts as whatever the AWS credential chain resolves (a profile,
an SSO session, environment variables, or keys you put in `.env`). With administrator credentials it can
do what an administrator can. `infra/main.tf` creates a narrower identity for it and one role for the two
functions. No role in `infra/` takes a permissions boundary, and there is no variable for one.

**Local runtime: the managed policy and the role `<name_prefix>-local-runtime`** (the same permissions;
attach the policy to your own IAM identity, or assume the role).

| Statement (`Sid`) | Actions | Resources | Why |
|---|---|---|---|
| `S3Bucket` | `s3:ListBucket`, `GetBucketLocation`, `ListBucketMultipartUploads` | the system bucket | listing objects such as saved dashboards |
| `S3Objects` | `s3:GetObject`, `PutObject`, `DeleteObject`, `AbortMultipartUpload`, `ListMultipartUploadParts` | every object in the system bucket | dashboards (Builder Save, `stratabi dashboards push` and `rm`), results, artifacts |
| `InvokeRuntimeAndModuleLambdas` | `lambda:InvokeFunction` | `*` | the comment in `infra/main.tf`: module functions have names resolved from the module registry; narrow it to ARNs or a name prefix |
| `DynamoDB` | `GetItem`, `Query`, `Scan`, `PutItem`, `UpdateItem`, `DeleteItem` | the tile status, module registry and source registry tables and their indexes | run status rows the app writes and reads; module and source lookups |
| `ExternalBlockRegistryRead` | `dynamodb:GetItem`, `Query` | the external block registry | the app only reads it; the installer writes it |
| `Glue` | read the catalog; `CreateTable`, `UpdateTable`, `DeleteTable`, partition batch actions | `*` | source macros create tables; the `*` resource: **not determined** (no comment in the code) |
| `Athena` | `StartQueryExecution`, `GetQueryExecution`, `GetQueryResults`, `GetWorkGroup`, `StopQueryExecution` | `*` | Athena tiles; the `*` resource: **not determined** |

The role's trust policy names the principals in `local_runtime_assume_principals`. Left empty (the
default), it trusts the account root: any IAM principal in the account whose own policy allows
`sts:AssumeRole` on the role. Bedrock is deliberately not in the policy.

**Function role `<name_prefix>-lambda-role`** (both functions), trusted principal `lambda.amazonaws.com`:

- the AWS managed policy `AWSLambdaBasicExecutionRole` (create log groups and write logs, resource `*`);
- `dynamodb:PutItem`, `UpdateItem`, `GetItem` on the tile status, module registry and source registry
  tables and their indexes;
- S3 bucket listing on the system bucket, and `PutObject`, `GetObject`, `DeleteObject` and multipart
  actions on every object in it;
- Athena `StartQueryExecution`, `GetQueryExecution`, `GetQueryResults`, `GetWorkGroup`,
  `StopQueryExecution` on `*`, and Glue catalog reads, `CreateDatabase`, `CreateTable`, `UpdateTable`,
  `DeleteTable` and partition batch actions on `*` (the `*` resources: **not determined**);
- `lambda:InvokeFunction` on the status writer only, so the async function can report through it.

**Resource policies.** `infra/` declares no Lambda resource policy (`aws_lambda_permission`), function
URL or bucket policy. Who may invoke the functions or read the bucket is decided by IAM policies in your
account. The async function's event invoke configuration allows no retries and sends failures to the
status writer.

**Install manifest.** `bundle/stratabi-module.json` declares `required_permissions` in the simple,
service-wide form: `s3`, `dynamodb`, `lambda`, `athena`, `glue`, `logs`, `iam`, `sts`. In this simple form
StrataCI applies no session policy: the deploy runs with StrataCI's deploy role's full permissions
(StrataCTL's SECURITY.md, section 2), one reason section 11 treats that role as administrator-equivalent.

## 3. Authentication and authorization

- There is no sign-in, no RBAC, no admin role and no Raw HTML permission in the SDK. Anyone who can
  reach the port can view, edit and save dashboards (the Builder's Save writes to the system bucket), run
  every tile and app operation, and download results, all with the process's AWS credentials.
- That is why the app binds to loopback (`127.0.0.1`) by default. Do not bind it to a public interface
  (`--host 0.0.0.0`) or expose it to untrusted networks. Sign-in, RBAC and module access are StrataBI
  Platform features.
- Module functions learn nothing about the person. Every event carries `actor: "anonymous"`,
  `actor_verified: false` and `auth_mode: "none"` (`_actor_fields` in `stratabi/core/runner.py`). There
  is no platform assertion (identity handoff) in the SDK.
- Who can change the data plane is decided by IAM in your account: who may write the system bucket, the
  registries and the status table, and who may invoke the two functions.

## 4. Data: what it handles, where it stays, where it can go

**Reads.** Dashboard JSON (from the system bucket, or from a local folder with `stratabi preview` and
`stratabi demo quick`), module manifests, and tile data: S3 objects a tile names (`exec.cache_s3_uri`,
any location your credentials can read), Athena query results, and module results under
`runtime/results/`. In `preview`, tiles with an `exec` still run against whatever AWS credentials or
mock endpoint the environment provides.

**Stores, in your account** (`infra/main.tf`):

| Where | What | Retention |
|---|---|---|
| system bucket `runtime/results/` | tile results | lifecycle rule: 2 days |
| system bucket `tmp/` | temporary objects | lifecycle rule: 1 day |
| system bucket `athena/` | Athena query output | no lifecycle rule |
| system bucket `analyst/dashboards/`, `analyst/themes/`, `analyst/modules/`, `analyst/source_values/`, `runtime/tables/`, `external-blocks/`, `lambda-layers/` | dashboards, themes, module manifests, installed block files, the layer archive | no lifecycle rule |
| incomplete multipart uploads (whole bucket) | | aborted after 1 day |
| `<name_prefix>_tile_status` | one row per run: tile and run keys, status, message, result location, `actor`; a failed async Athena run also stores its error message and traceback | DynamoDB TTL, 86,400 s (`STRATABI_STATUS_TTL_SECONDS`) |
| module, source and external block registries | pointers and SHA-256 checksums (the block registry holds no HTML, data or credentials) | none |
| Glue database `stratabi` | tables that source macros create | none |

The AWS demo (`stratabi demo aws install`) adds CSVs under `demo/forgeworks/v1/` and the Glue database
`stratabi_dev_demo`; `stratabi demo aws remove` deletes only those.

**Encryption and bucket settings.** `infra/` declares no encryption settings, versioning, access logging,
bucket policy or public-access-block resource, so AWS's defaults for new resources apply unless your
account changes them: S3 default encryption (SSE-S3) and S3 Block Public Access on new buckets, and
DynamoDB encryption at rest with an AWS owned key. The bucket and the three registry tables (module,
source, external block) carry `prevent_destroy`; the tile status table, whose rows expire, does not.

**On your machine.** Results are held in the app's memory and sent to your browser. Long line series
for the resampler spill to a local folder (`STRATABI_RESAMPLE_DIR`, default `<temp>/stratabi-resample`;
`STRATABI_RESAMPLE_TTL_SECONDS` 7,200 and `STRATABI_RESAMPLE_MAX_MB` 2,048 bound it). On Linux the
memory check keeps a small ledger of reservations (sizes and process ids, no data). `stratabi demo quick`
writes synthetic files under `~/.cache/stratabi/demo/`.

**Where data can go.**

- No data goes to Shaleio. The app calls only AWS APIs (S3, DynamoDB, Lambda, Athena, Glue, and STS for
  `--check --online`) at their regional endpoints, for example `s3.<region>.amazonaws.com` and
  `athena.<region>.amazonaws.com`, over HTTPS (the AWS SDK default).
- The two functions run outside any VPC (no `vpc_config`) and call the S3, DynamoDB, Athena, Glue and
  Lambda endpoints.
- The browser loads the app's scripts and stylesheets from the local server. Downloads come straight from
  S3 through presigned URLs. If set, `STRATABI_THEME_URL` makes the browser load the theme stylesheet
  from that address. Dashboard content can make the browser load addresses it names (an `image` block's
  `src`, inline `raw_html`).
- Installing the package downloads it and its dependencies from PyPI. Building the Lambda layer for an
  install by hand downloads the pinned wheels from PyPI. `stratactl dev install` downloads the data-plane
  bundle from this repository's GitHub release.

## 5. Secrets

- StrataBI stores no secret. It uses no Secrets Manager, SSM Parameter Store or KMS key, and the data
  plane holds no credentials.
- AWS credentials come from the standard credential chain. At start the app loads `.env` from the
  current folder or the nearest parent folder that has one. `.env` may hold access keys if you put them
  there (`.env.example`, option b); `stratactl dev configure-local` and `tofu output env_file_preview`
  write only non-secret settings. Prefer a named profile or an SSO session with short-lived credentials.
- `.env`, `.env.*` (except `.env.example`), `terraform.tfvars`, `*.auto.tfvars`, `*.tfstate*` and
  `*.tfplan` are git-ignored. In a git checkout `build_module_bundle.py` packs only files git tracks,
  and the Lambda layer; it never packs state, plans, `*.tfvars` or `.terraform`, and the release
  workflow fails if the bundle contains state, `.terraform` or `terraform.tfvars`.
- Presigned download URLs are bearer links signed with the app's credentials until they expire: 1 hour
  for tile downloads, 5 minutes for app downloads.
- `samples/mock-aws/serve.py` and the examples' `run_local.py` replace AWS credentials with dummy values
  and point the AWS SDK at a local mock.
- The `publish-pypi` job publishes through PyPI Trusted Publishing (OIDC); no PyPI token is stored in the
  repository. The data-plane bundle is not signed (section 8), so there is no signing key to keep.

## 6. Input handling and validation

- **Dashboard JSON.** `stratabi validate` and `stratabi dashboards push` check it against
  `dashboard.schema.json` (push refuses an invalid file); the Builder saves and then reports schema
  errors; `stratabi lint` reviews design. Dashboard JSON carries SQL, inline HTML and scripts for frames:
  treat dashboards from others as code.
- **Athena SQL.** The SQL is the dashboard's and runs as written: the app has no read-only check on it.
  The control is what the credentials and the function role may do in Athena, Glue, Lake Formation and
  S3.
- **SQL `:params`.** Page inputs enter SQL only through `query.params` (`_prepare_sql` and
  `_replace_sql_params` in `stratabi/core/runner.py`). Source macros (`!parquet("s3://...")`,
  `!csv(...)`) are resolved on the dashboard's own SQL first, never on input values, and then every
  `:param` is replaced in one pass by a SQL literal: text in single quotes with each `'` doubled,
  numbers and booleans as written, `NULL` for null, a list as `(a, b)`. A substituted value is not read
  again. Tests: `tests/test_sql_params.py`. Place `:params` where a value literal belongs (section 12).
- **Lambda tile inputs** reach module functions in the event; validating them is the module's job.
- **URL query.** `?input_id=value` sets the initial value of an input the page declares.
- **App bridge requests** (`stratabi/core/html_app.py`): JSON only, at most 256 KB, with the
  `X-Strata-App` header and an `Origin` or `Referer` checked; the tile must be an `html_app` tile naming
  a module; the operation must be declared in that module's `app.operations` and answered by one of its
  own functions; `args` must be a JSON object valid against the operation's `input_schema` (refused when
  the schema itself cannot be used); results over 1 MB are refused; errors return no stack trace.
- **Page inputs set from a frame:** only names the page declares; a string, number, boolean, null or a
  flat list of those; at most 8 KB.
- **Markdown.** Plain Markdown shows tags as text. Basic HTML is sanitized on the server (section 7); in
  that mode template values are HTML-escaped.
- **External blocks.** Options are validated against the block's JSON Schema; registry rows and files
  are checked (section 7).
- **Status reports.** The status writer accepts only known statuses, requires `runtime_tile_key` and
  `run_id`, never lets an active status replace a final one and, with an `execution_id`, writes only to
  that execution's row. It keeps `result_layout` and `result_manifest_key` only as short strings. When
  the app loads a result in the prefix layout, it reads only parts inside that run's own result folder of
  the system bucket and refuses a row that names another bucket.
- **Big results.** A memory check runs before a big load ("Too large to load"); a table sends at most
  `STRATABI_TABLE_MAX_ROWS` (100,000) rows to the browser and pages the rest from S3.
- **Infrastructure input.** `name_prefix` must be lowercase letters, digits and hyphens, at most 21
  characters (`infra/variables.tf`).

## 7. Frames and content security

**Inline `raw_html`** (`stratabi/blocks/raw_html.py`). The HTML (from the tile's `config.html`, or an
HTML result from S3 or a module) is placed in an `<iframe srcdoc>` as written; the sandbox attribute is
StrataBI's control for it. The default is `allow-scripts allow-popups`. A dashboard's `config.sandbox`
may ask for `allow-scripts`, `allow-popups`, `allow-popups-to-escape-sandbox`, `allow-forms`,
`allow-modals`, `allow-downloads`, `allow-pointer-lock`, `allow-presentation`,
`allow-orientation-lock` and `allow-same-origin`; any other flag is dropped, and `allow-same-origin` is
dropped whenever `allow-scripts` is present, so the frame's scripts run in an opaque origin. An empty
string is the strictest sandbox. The operator setting `STRATABI_RAW_HTML_TRUSTED` (off by default) uses
a dashboard's `sandbox` value as written, including none. The SDK has no Raw HTML permission: every
dashboard may use inline HTML.

**Installed blocks** (`raw_html` with `config.extension`, `stratabi/core/external_blocks.py`) and
**embedded apps** (`html_app`, `stratabi/core/html_app.py`):

- The block or app package is resolved from the external block registry. A row must point into this
  deployment's system bucket under `external-blocks/<module_id>/<block>/<version>/`, list its files with
  SHA-256 checksums, and be `active`; every file read is checked against its recorded SHA-256. Files are
  at most 2 MB each and 5 MB per package.
- Scripts and styles are inlined into one document; a script or stylesheet reference to anything the
  package does not declare is refused. Images and fonts reach the frame as `data:` URIs.
- The frame gets `sandbox="allow-scripts"` and no other flag; a dashboard cannot change it.
- The document carries a Content Security Policy `<meta>`:
  `default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; connect-src 'none'; form-action 'none'; base-uri 'none'`.
  The SDK places it directly after the package's `<head>` tag, so a package's page must begin
  `<!doctype html><html><head>` with nothing but comments before it; `stratabi lint` checks that
  (`frame-policy`). The SDK's own page sends no `frame-src`, so a frame that navigates itself is for
  `stratabi lint` (`frame-navigation`) and your review of the package to catch.
- A block receives its validated options, its own tile's data as JSON (at most 8 MB,
  `STRATABI_EXTERNAL_BLOCK_MAX_DATA_BYTES`) and theme colours, in an escaped JSON element. Draft
  (uninstalled) block references are refused in the SDK.

**The bridge.** The page script `stratabi/assets/strata_app_bridge.js` gives each bridge frame one
`MessageChannel` port, after a hello carrying the nonce the server rendered into that frame and its
`<iframe>` element, sent from that element's own window. Over the port:

- an installed block whose `block.json` lists `"bridge": ["params"]` may only set and follow page inputs
  (`setParam`, `onParam`);
- an app may also `call` its module's declared operations, `watch` an async run, `download` a result
  (a presigned link valid 300 s), `navigate` to a StrataBI path, `openExternal` an `https` address on a
  host its manifest lists in `app.open_external_hosts` (at most 20; opened with `noopener,noreferrer`),
  `copy` text to the clipboard (at most 1 MB) and `resize` its frame;
- server requests go to `POST /_strata/app/op` with the checks in section 6, at most 8 in flight per
  frame.

**Markdown basic HTML** (`stratabi/blocks/markdown_html.py`): markdown-it-py renders it, nh3 keeps an
allow-list of tags and attributes, and the result is rebuilt as Dash components, so no markup reaches
the browser as HTML. Classes are limited to the `md-*` vocabulary; inline `style` is limited to listed
properties with checked values; images only as `data:` URIs holding PNG, JPEG, GIF or WebP; links only
`http`, `https`, `mailto` and paths on this site. Inputs are bounded: 200,000 characters, 10,000 tags,
nesting depth 32, and a cost limit on inline text.

**`stratabi lint`.** On dashboard JSON it runs the design lint. On a module folder with block packages
it checks every package's frame (`stratabi/core/html_app_lint.py`): `frame-policy` (the page must begin
`<!doctype html><html><head>`, so that the frame's policy comes first) and `frame-navigation` (the frame
assigning its `location`, `<meta http-equiv="refresh">`, opening a window, submitting a form). On a
module folder whose `module.json` is an `html_app`, it also runs the html_app lint (the same file),
which reads the folder's files and reports: `app-package` (entry and `block.json` mismatches, and asset
or package file types the installer refuses), `param-undeclared`, `param-unwired`, `trigger-load-mode`,
`op-undeclared`, `op-unknown-function`, `op-no-schema`, `op-not-handled`, `op-computed`, `network`
(`fetch`, `XMLHttpRequest`, `WebSocket`, `EventSource`, `sendBeacon`, dynamic `import`, remote
`src`/`href`/`url()`), `licence`, `version`, `harness` and `theme`. It is a review aid for those
mistakes; review a module's code yourself as well.

## 8. Dependencies and supply chain

- **Python package.** `pyproject.toml` declares the runtime dependencies, most as version ranges and a
  few pinned exactly, plus the `[lambda]` and `[dev]` extras. There is no lock file: `pip` or `pipx`
  resolves versions within those ranges at install time. The root `requirements.txt` holds exact pins
  but is not read by the package build or the release workflow.
- **Bundled front-end code**, served from the app's own origin: the Monaco editor, Plotly.js, AG Grid
  Community stylesheets, and Bootstrap and Bootswatch compiled into the themes. Versions and licences:
  `THIRD_PARTY_NOTICES.md` (and `stratabi/data/docs/ThirdPartyNotices.txt` for Monaco's own notices).
- **Functions.** `status_writer.py` uses only the AWS SDK of the Lambda runtime (Python 3.12).
  `athena_async.py` (Python 3.13, arm64) uses the AWS SDK and awswrangler from the layer. Neither
  vendors other packages.
- **Lambda layer.** `infra/lambda/layer/build_layer.py` builds `infra/lambda/pandas-layer-py3.13-arm64.zip`
  from the wheels pinned by SHA-256 in `infra/lambda/layer/requirements.lock`, without running code from any of
  them. It is uploaded to `lambda-layers/python/` in the system bucket and published as
  `<name_prefix>-awswrangler-py313-arm64`; the example modules use it for numpy, pandas and pyarrow. The zip is
  not tracked in git (`*.zip` is git-ignored): you build it yourself for an install by hand, and the release
  workflow builds it into the data-plane bundle, which cannot be built without it.
- **OpenTofu.** `infra/main.tf` requires OpenTofu or Terraform 1.7.0 or newer and constrains the
  `hashicorp/aws` and `hashicorp/archive` providers. `infra/.terraform.lock.hcl` is tracked for installs
  by hand; the bundle leaves it out (StrataCI's runner runs its own `tofu init`), so a StrataCI install
  resolves providers within the constraints.
- **Mock.** moto is not a dependency of the package; you install it yourself for `samples/mock-aws/`.
- **Build and release** (`.github/workflows/release.yml`, on a `v*` tag or a manual run): installs the
  build tooling, runs `ruff --select F821` and the test suite (including `tests/test_sdk_boundary.py`),
  builds the wheel and sdist, runs `twine check`, checks that every tracked file under `stratabi/` is in
  the wheel, installs the wheel into clean environments on Linux and Windows, builds the Lambda layer
  and the data-plane bundle, checks that the tag names this version, and fails if the bundle holds
  state, `.terraform` or `terraform.tfvars`. The `publish-pypi` job runs only for a `v*` tag, after both
  build jobs pass, in the `pypi` GitHub environment, and uploads only the wheel and sdist through
  Trusted Publishing. `publish-bundle` then creates the tag's GitHub release with the data-plane bundle;
  it never replaces the files of an existing one. The workflow's default permission is `contents: read`;
  `id-token: write` is granted to the PyPI job only and `contents: write` to the bundle job only.
  Actions are referenced by version tag (`actions/checkout@v4` and others) and
  `pypa/gh-action-pypi-publish@release/v1`.
- **Data-plane bundle.** `build_module_bundle.py` builds a deterministic zip (sorted files, fixed
  timestamps) with a `.sha256` and a release manifest (`stratabi_dev-release.json`) that pins the zip's SHA-256.
  All three are on the version's GitHub release. `stratactl dev install` reads the manifest over HTTPS and
  StrataCI's runner checks the zip against its SHA-256 before unpacking it. The bundle is **not signed**: the
  checksum proves the zip is the one the release names, not who published the release. To decide for yourself, build
  it from a reviewed checkout, put it in your StrataCI bucket and install it with `--source s3://...`. With
  `STRATA_REQUIRE_SIGNATURE=1` StrataCTL refuses any unsigned bundle, this one included, unless that one command also
  has `STRATA_ALLOW_UNSIGNED=1`.
- **Scanning.** Shaleio scans each release's dependency sets against public advisory databases (OSV.dev)
  before publishing; the release workflow itself runs no scanner. Customers can request scanner reports
  or an SBOM for a release at the contact address. Scan the installed environment and the bundle with your
  own SCA tool, and the functions with Amazon Inspector.

## 9. Logging and audit

- **Local app.** Logs to its console through Python logging at INFO. The per-request access log is off
  unless `STRATABI_ACCESS_LOG=1`; `STRATABI_TIMING_LOG=1` adds a timing line per tile. In AWS mode it
  logs the bucket and prefixes it uses at start. There is no audit log of who did what: there is no
  sign-in.
- **Functions.** They log to `/aws/lambda/<name_prefix>-athena-async` and
  `/aws/lambda/<name_prefix>-status-writer`, which Lambda creates on first run. `infra/` declares no log
  groups, so no retention is set (logs never expire) until you set one. The status writer logs a
  superseded report with its module id and a shortened run id.
- **Run record.** The tile status table holds one row per run (section 4), with a 24-hour TTL. A failure record
  from Lambda's failure destination is written with a message StrataBI composes; the event and error text
  are not copied into the row.
- **CloudTrail.** The app's and the functions' AWS calls are recorded as your trails are configured.
  Athena, Glue, IAM and Lambda configuration calls are management events; S3 object reads and writes,
  Lambda invocations and DynamoDB item calls are data events, recorded only if you enable them.
- The Athena workgroups publish CloudWatch metrics.

## 10. Cost and abuse controls

Bounded:

- Async Athena function: timeout 900 s, 1,024 MB, arm64, no retries (`maximum_retry_attempts = 0`).
  Status writer: timeout 10 s, 128 MB.
- Sync Lambda tiles: 25 s by default (`STRATABI_SYNC_LAMBDA_TIMEOUT`); a tile's `exec.timeout_seconds`
  may set up to 120 s.
- App bridge, per StrataBI process: 600 requests and 60 calls a minute (`STRATABI_APP_REQUESTS_PER_MINUTE`,
  `STRATABI_APP_CALLS_PER_MINUTE`), 8 in flight per frame, 256 KB a request, 1 MB a result.
- External blocks: 2 MB a file, 5 MB a package, 8 MB of data per tile.
- Results: rows sent to the browser per table, the memory check, downsampling of line traces over
  200,000 points (`STRATABI_PLOTLY_AUTO_RESAMPLE`), the resampler spill limits (section 4).
- Markdown basic HTML: the size, tag and cost limits in section 7.
- S3 lifecycle rules and the status table's TTL (section 4).

Not bounded, and the control for each:

- **Athena scan size.** The workgroups enforce their configuration but set no per-query limit on data
  scanned. Set a per-query data usage control on the `<name_prefix>-wg-NN` workgroups.
- **Async run time.** The app sets no time limit on an async run unless the tile declares
  `exec.timeout_seconds`; the Lambda timeout still applies.
- **Concurrency.** No function has reserved concurrency; a page runs its tiles at once, and interval
  tiles re-run while a page is open. Use reserved concurrency and your Lambda quotas.
- **Storage.** DynamoDB tables are on-demand; `athena/` output and the other prefixes in section 4 have no
  expiry. Add lifecycle rules and AWS Budgets alerts.

## 11. Design choices and why

- **A local, single-person tool with no sign-in, bound to loopback.** Why: the SDK runs on your
  own machine against your own AWS account, for development and evaluation; sign-in, RBAC and SSO are
  StrataBI Platform features, which the licence reserves. For you: keep it on `127.0.0.1`; anyone who
  reaches the port acts with your AWS credentials.
- **StrataCI is a template, meant to be replaced.** `stratactl dev install` runs `infra/` through
  StrataCI's CodeBuild runner, which assumes StrataCI's deploy role. This bundle declares its
  permissions service by service, so no session policy narrows that role (section 2). The role is broad
  by design and administrator-equivalent in the account. For you: restrict who may start the runner (the
  operator policy), or apply `infra/` with OpenTofu yourself or in your own CI/CD with its own review
  and approvals.
- **The runtime trusts the status that installed modules report.** Module functions report their runs
  (state, messages and where the result is stored) through the status writer or in a sync answer, and
  the app acts on those reports without re-checking who sent them; it reads a prefix result only inside
  the run's own result folder. Why: a module reaches a production account only as a reviewed package
  installed through the approved pipeline, and gating every report again was judged more invasive than
  the risk it removes, so the trust decision is made once, at install. For you: install only modules you
  have reviewed, and keep sample and example modules out of production accounts.
- **Inline HTML, blocks and apps in sandboxed frames.** Why: so their scripts run in an opaque origin,
  apart from the app's page (comment in `stratabi/blocks/raw_html.py`); installed code gets a fixed
  sandbox a dashboard cannot loosen. `STRATABI_RAW_HTML_TRUSTED` is an operator opt-out for deployments
  whose dashboards are all written by trusted people. For you: leave it unset.
- **Markdown basic HTML is rebuilt as components.** Why: content is rebuilt from an allow-list of tags,
  attributes, classes and link schemes, so no markup from content reaches the browser as HTML.
- **Front-end assets from the app's own origin.** Why: the theme and AG Grid stylesheets are bundled so
  styling needs no public CDN and works without internet access (comments in `stratabi/app.py`).
- **No retries on the async Athena function.** Why: a retry would run the same query again and could
  overwrite a newer run of the tile (`infra/main.tf`).
- **`prevent_destroy` on the bucket and the registry tables.** Why: they hold your data
  (`infra/README.md`). For you: `tofu destroy` refuses until you remove it, and a changed `name_prefix`
  cannot replace them. `stratactl dev uninstall` lists the data it would delete and stops;
  `--delete-data` deletes it for good.
- **Example modules on synthetic data.** Why: they are for learning and demos. For you: review one before
  any use with real data, and keep it out of production accounts unless reviewed.

## 12. Customer hardening checklist

- [ ] Run `stratabi` on loopback (the default); do not use `--host 0.0.0.0` or expose the port to untrusted networks.
- [ ] Keep `--debug` and `STRATABI_DEBUG` off except while developing on loopback.
- [ ] Run the app with the `<name_prefix>-local-runtime` role or policy, not administrator credentials, through a profile or SSO session with short-lived credentials rather than keys in `.env`.
- [ ] Set `local_runtime_assume_principals` to the principals that should assume the local-runtime role.
- [ ] Narrow `InvokeRuntimeAndModuleLambdas` (`lambda:InvokeFunction` on `*`) to your runtime and module function ARNs or a name prefix, and the Athena and Glue statements to your workgroups and databases.
- [ ] Restrict who may write the system bucket's `analyst/` prefixes, the module and external block registries and the tile status table, and who may invoke the two functions.
- [ ] Give the credentials only the Athena, Glue, Lake Formation and S3 access your dashboards need: the dashboard's SQL runs as written.
- [ ] Place SQL `:params` only where a value literal belongs, not inside quoted strings, quoted identifiers or comments.
- [ ] Leave `STRATABI_RAW_HTML_TRUSTED` unset, and review dashboard JSON and module folders from others as code before you preview, push or install them.
- [ ] Run `stratabi lint <module dir>` on every module that ships an app or a block, fix its
      `frame-policy` and `frame-navigation` findings, and review `app.operations`, their `input_schema`
      and `app.open_external_hosts` before installing.
- [ ] Install only modules you have reviewed; keep sample and example modules out of production accounts.
- [ ] Set a per-query data usage control on the Athena workgroups.
- [ ] Set reserved concurrency on `<name_prefix>-athena-async` and module functions, and an AWS Budgets alert for the account.
- [ ] Set log retention on `/aws/lambda/<name_prefix>-athena-async` and `/aws/lambda/<name_prefix>-status-writer`.
- [ ] Add a lifecycle rule for `athena/`, and check the system bucket against your account's standard (Block Public Access, default encryption, a bucket policy, access logging).
- [ ] Enable CloudTrail data events for the system bucket and the functions if you need object- and invoke-level records.
- [ ] Pin the version you install (`pipx install stratabi==<version>`), and scan the installed environment and the Lambda layer.
- [ ] Never commit `.env`, `*.tfvars` or state, and keep `.env` out of shared or parent folders the app might load.

## 13. Reporting a vulnerability

Email **info@shaleio.com** with details and steps to reproduce. Please do not open a public issue for a
security report. We aim to acknowledge within a few business days. There is no paid bug-bounty program.
Shaleio also provides security assessments of the StrataBI runtime and of modules on request, and a
customer summary of our security findings register, scanner reports or an SBOM for a specific release,
at the same address.

In scope: this repository's code (the runtime, the data-plane OpenTofu and functions, the samples).
Out of scope: your AWS account configuration, third-party dependencies' own advisories (report those
upstream), and StrataBI Platform and StrataHQ components (separate and private).

## 14. Version and date

This file describes StrataBI SDK 1.9.10 (from `stratabi/__init__.py`, which `pyproject.toml` reads) as of
2026-12-11. Check the version you install (`stratabi --version`) against this one; a later version updates
this file. This version uses dashboard schema 1.16.0 and module schema 1.6.0 (`stratabi/data/schemas/`)
and design lint 1.14.0, and needs Python 3.11 or newer; `infra/` needs OpenTofu or Terraform 1.7.0 or
newer. The data-plane bundle's runner manifest, `stratabi-module.json`, carries the version the bundle was
built for.

The StrataBI SDK is provided without an SLA. Fixes land on `main` and in new releases; there is no
back-port guarantee for older tags.
