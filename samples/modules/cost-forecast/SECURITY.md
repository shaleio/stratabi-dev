# Security — Cost Forecast (`cost_forecast`)

This file records the security posture of the Cost Forecast example module as built: what it is allowed
to do, who may use it, where data can go, the choices we made and why, and what to check and configure
yourself. It is for your own due diligence; where the code does not settle a point it says
**not determined**. It describes Cost Forecast 1.9.0 (see section 14).

Cost Forecast is an **example on synthetic data**, for learning and demos. Review it before any use with
real data, and keep it out of production accounts unless you have reviewed it.

## 1. What it is, and its trust boundaries

Financial projections for a fictional manufacturer's monthly cost ledger: SARIMA forecasts, a seasonal
decomposition, a log-log regression of cost on four drivers, scenario projections and a holdout
backtest, all fitted in numpy in the module's functions. A scenario-designer app lets the reader drag
driver paths; every other control is native. `module_type` is `html_app`.

| Component | Name or location | What it does |
|---|---|---|
| Function `forecast` | `<name_prefix>-cost_forecast-forecast` | five tiles (forecast, decomposition, backtest, two KPI cards); also answers a direct invoke with a series of its own (section 6) |
| Function `drivers` | `<name_prefix>-cost_forecast-drivers` | the app operation `scenario` and three tiles (elasticities, scenario card, projection table) |
| App package | `blocks/scenario_app/`, installed to `external-blocks/cost_forecast/scenario_app/<version>/` in the system bucket | the scenario designer, rendered by StrataBI in a sandboxed frame |
| Manifest | `analyst/modules/cost_forecast/module.json` and `llm_context.txt` in the system bucket | the page, the operation, the functions |
| Registry row | the deployment's `<name_prefix>_module_registry` | the module's function names and ARNs |

Trust boundaries:

- **Who calls it.** The StrataBI runtime invokes the functions as sync tile calls and as the app
  operation (in the StrataBI SDK, the local app with your AWS credentials). Any principal in the
  account allowed `lambda:InvokeFunction` on them can also invoke them; the module declares no resource
  policy.
- **What it calls.** Amazon S3 only: each tile call writes its result to the location in its event's
  `status_context`. The handlers can report through the status writer on an asynchronous run, but this
  module's tiles are sync and its roles have no permission to invoke the status writer.
- **What it trusts.** The event's `status_context` for where to write (the role limits writes to the
  results prefix of the system bucket), and page inputs, which the handlers check (section 6).
- **The app.** Runs in StrataBI's sandboxed frame and reaches the module only through StrataBI's host
  bridge (section 7). It does no maths of its own.

## 2. Identities and permissions

`tofu/main.tf` creates one IAM role per function, `<name_prefix>-cost_forecast-<function_id>`, trusted
by `lambda.amazonaws.com`, each with one inline policy:

| Statement | Actions | Resources | Why |
|---|---|---|---|
| `WriteOwnLogs` | `logs:CreateLogStream`, `logs:PutLogEvents` | the function's own log group | the function's logs |
| `WriteTileResults` | `s3:PutObject` | `<system bucket>/<runtime_result_prefix>/*` (default `runtime/results/`) | tile results |

No wildcard resource beyond those prefixes, and no managed policy is attached. Each role sets
`permissions_boundary = var.permissions_boundary`; the variable defaults to `null`, so the roles have no
boundary unless you set one.

**Install manifest** (`stratabi-module.json`, `required_permissions`), which StrataCI turns into the
session policy for the deploy:

| Service | Actions | Resources |
|---|---|---|
| Lambda | `lambda:*` | `arn:aws:lambda:*:*:*:*-cost_forecast-*` |
| Lambda | `lambda:GetLayerVersion`, `lambda:ListLayerVersions` | `*` |
| IAM | `iam:CreateRole`, `DeleteRole`, `GetRole`, `PassRole`, `TagRole`, `ListInstanceProfilesForRole`, `iam:*RolePolic*` | `arn:aws:iam::*:role/*-cost_forecast-*` |
| S3 | `s3:GetObject`, `PutObject`, `DeleteObject`, `GetObjectTagging`, `PutObjectTagging` | `arn:aws:s3:::*-system-*/analyst/modules/cost_forecast/*`, `arn:aws:s3:::*-system-*/external-blocks/cost_forecast/*` |
| DynamoDB | `dynamodb:*Item`, `DescribeTable` | `arn:aws:dynamodb:*:*:table/*_module_registry` |
| DynamoDB | `GetItem`, `PutItem`, `UpdateItem`, `Query` | `arn:aws:dynamodb:*:*:table/*_external_blocks` |
| CloudWatch Logs | `logs:*` | `arn:aws:logs:*:*:log-group:/aws/lambda/*-cost_forecast-*` |
| CloudWatch Logs | `logs:DescribeLogGroups` | `*` |

The patterns follow the default names (`<name_prefix>-system-<account>`, `<name_prefix>_module_registry`);
if you set other names in `tofu/variables.tf`, check that they still match. **Resource policies:** none;
the module declares no `aws_lambda_permission` and no function URL.

## 3. Authentication and authorization

The module authenticates no one and does no authorization of its own; it does not read `actor`.

- In the StrataBI SDK there is no sign-in: anyone who can reach the local app can open the page and
  run the functions, and every event carries `actor: "anonymous"` and `actor_verified: false`.
- In a StrataBI Platform deployment, core's RBAC decides who may open the module and its page.
- The direct invoke of `forecast` is open to any principal allowed to invoke the function.
- The module has no admin settings and does not use the identity handoff.

## 4. Data: what it handles, where it stays, where it can go

- **Reads:** nothing outside the function. The ledger (January 2019 to November 2026, four cost centers,
  six categories) and its four drivers are generated in the function from a seeded generator
  (`src/costfc/ledger.py`); nothing is real.
- **Stores:** each tile result under the results prefix of the system bucket (the StrataBI SDK data
  plane expires `runtime/results/` after 2 days; another deployment's lifecycle rules apply there); the
  manifest and `llm_context.txt` under `analyst/modules/cost_forecast/`; the app package under
  `external-blocks/cost_forecast/`; one module registry row and one external block registry row. The
  module sets no encryption of its own: objects get the bucket's default encryption. A direct invoke
  returns its answer and writes nothing.
- **Returns:** synthetic frames and the app operation's JSON. One table offers a download (a presigned S3
  link).
- **Network:** the functions have no VPC configuration and call only the S3 regional endpoint
  (`s3.<region>.amazonaws.com`). No outside host is called and no data leaves your AWS account.

## 5. Secrets

None. The module uses no credentials, keys or tokens. The functions' environment holds only
`STRATABI_SYSTEM_BUCKET`, `STRATABI_FUNCTION_ID` and `OPENBLAS_NUM_THREADS`.

## 6. Input handling and validation

- **Page inputs** arrive in the event under `inputs` and are parsed by `parse` in
  `src/costfc/handler.py`: cost center, category, horizon and interval level must be one of the allowed
  values, else the default; an ARIMA order only from the module's list (`sarima.parse_order`); the
  scenario is exactly 16 finite numbers, each clamped to ±50 percent, else no change.
- **App operation.** StrataBI checks the call against `app.operations` in `module.json`: `scenario`
  only, with `args` matching its `input_schema` (center, category, horizon and level from fixed lists, a
  `path` of 16 numbers between -50 and 50, no other property). The handler refuses any other operation
  and any tile it does not know.
- **Direct invoke.** `forecast` answers an event that has a `series` and no `status_context`: 2 to 600
  finite numbers, `period` 1 to 52, `horizon` 1 to 120, `level` 0.5 to 0.999, a holdout under a third of
  the series; anything else returns `FAILED` with the rule it broke.
- There is no SQL, upload or free text.

## 7. Frames and content security

The app package (`blocks/scenario_app/`: `index.html`, `app.js`, `app.css`, `block.json` with
`"kind": "app"`) is rendered by StrataBI, not by the module:

- the installer records each file's SHA-256 in the external block registry, and StrataBI checks every file
  against it when it renders; `index.html` references only `app.css` and `app.js`, which StrataBI inlines
  into one document;
- the frame has `sandbox="allow-scripts"` and a Content Security Policy with `connect-src 'none'` and
  `default-src 'none'` (the full policy is in the root `SECURITY.md`, section 7);
- through the host bridge the app calls the `scenario` operation and sets the page input it declares
  (`scenario`). The manifest lists no `app.open_external_hosts`, so `openExternal` is refused for every
  address.

## 8. Dependencies and supply chain

- **Functions:** the five files under `src/costfc/`, copied into `tofu/pkg/costfc` by `scripts/build.sh`
  and zipped by the OpenTofu `archive` provider. They use numpy, pandas and pyarrow from the deployment's
  awswrangler layer (`<name_prefix>-awswrangler-py313-arm64`), or from the layer you name in
  `pandas_layer_arn`, and the Python standard library. statsmodels is used only by the tests. No other
  Python package is vendored and there is no requirements file.
- **Front end:** plain JavaScript and SVG; no third-party library.
- **OpenTofu:** `tofu/main.tf` sets the provider constraints; the lock file is git-ignored, so providers
  resolve at `tofu init`. `tofu/tests/plan.tftest.hcl` plans the module offline against mocked providers.
- **Packaging:** `stratabi-module.json` is the runner manifest. This repository has no workflow that
  builds or signs a bundle of the module; a bundle StrataCI installs is checked by its runner.
- **Scanning:** Shaleio scans each release's dependency sets against public advisory databases (OSV.dev)
  before publishing; scanner reports or an SBOM are available on request. Scan the layer and functions
  with Amazon Inspector and the bundle with your own SCA tool.

## 9. Logging and audit

- Each function logs to `/aws/lambda/<name_prefix>-cost_forecast-<function_id>`, created by `tofu/` with
  `retention_in_days = var.log_retention_days` (default 30), in text format.
- Each tile call writes one JSON line with the run id, the tile id and the time taken, and a line when a
  call fails.
- StrataBI records every tile run in the deployment's tile status table (run id, status, message, result
  location). A direct invoke is not a tile run and leaves no row.
- CloudTrail records the deploy's IAM and Lambda configuration calls as management events; S3 writes,
  DynamoDB item writes and Lambda invocations are data events, recorded only if you enable them.

## 10. Cost and abuse controls

- Each function: 1,769 MB (`memory_mb`, the install's one setting, at most the manifest's value), 20 s
  timeout, arm64; `OPENBLAS_NUM_THREADS=1`. Each tile declares a 20 s sync budget. A warm function caches
  fitted models in memory.
- A change of cost center runs eight sync tiles at once. No function has reserved concurrency; set it if
  you need a ceiling, and mind the account's Lambda concurrency quota.
- A direct invoke is bounded by its input limits (600 values, a horizon of 120) and the 20 s timeout.
- No data store, no Athena and no scheduled work. Results expire with the deployment's lifecycle rules.

## 11. Design choices and why

- **Installs through StrataCI use a broad deploy role.** StrataCI's runner deploys `tofu/` with a session
  policy from `required_permissions`; StrataCI's deploy roles are broad by design and
  administrator-equivalent, a template meant to be replaced. You can also apply `tofu/` yourself or in
  your own CI/CD, then publish the app package with `stratactl blocks publish`.
- **StrataBI trusts the status this module reports.** The functions write each result where the event
  says and report the run's state and message in their answer; StrataBI acts on that report without
  re-checking it. Why: a module reaches a production account only as a reviewed package installed through
  the approved pipeline, so the trust decision is made once, at install. For you: install only modules
  you have reviewed, and keep this example out of production accounts.
- **Synthetic data.** Why: it is an example of financial models in a module's functions.
- **An app for one interaction only.** Why (`README.md`): drawing a driver's path over the horizon is an
  interaction no native block offers; the app does no maths and every other control is native.
- **The forecaster is reusable by direct invoke.** Why: `sarima.py` is generic; `forecast` accepts any
  regular series of a few hundred values. For you: anyone who may invoke the function can use it.
- **One least-privilege role per function.** Why: each function needs only its logs and its results.

## 12. Customer hardening checklist

- [ ] Install it only in a sandbox or development account; keep it out of production accounts unless reviewed.
- [ ] Review `stratabi-module.json` before an install through StrataCI: it lets the deploy create and pass roles named `*-cost_forecast-*`, edit their policies, and manage functions named `*-cost_forecast-*`.
- [ ] Set `permissions_boundary` if your account requires a boundary on new roles.
- [ ] Keep the default resource names, or check that custom names still match the manifest's patterns.
- [ ] Restrict who may invoke the functions, including the direct invoke of `forecast`: there is no resource policy, and the StrataBI SDK's local-runtime policy allows `lambda:InvokeFunction` on `*`.
- [ ] In StrataBI Platform, grant module access only to the roles that need it.
- [ ] Set reserved concurrency on the two functions if you need a ceiling, and an AWS Budgets alert.
- [ ] Set `log_retention_days` to your retention policy.
- [ ] Run `stratabi lint samples/modules/cost-forecast` before installing a changed copy.
- [ ] Before any use with real data, review the handlers end to end (inputs, results, logs, error messages) and add the authorization your data needs.
- [ ] Remove it when you are done (`tofu destroy` in `tofu/`, or `stratactl uninstall`), and check `external-blocks/cost_forecast/` in the system bucket.

## 13. Reporting a vulnerability

Email **info@shaleio.com** with details and steps to reproduce. Please do not open a public issue for a
security report. We aim to acknowledge within a few business days. There is no paid bug-bounty program.
Shaleio also provides security assessments of the StrataBI runtime and of modules on request, and a
customer summary of our security findings register, scanner reports or an SBOM for a specific release,
at the same address.

## 14. Version and date

This file describes Cost Forecast 1.9.0 (from `module.json`; `stratabi-module.json` and
`blocks/scenario_app/block.json` state the same), shipped in StrataBI SDK 1.9.9, the `main`
branch at commit `515b409`, as of 2026-12-09. Check the version you install against this one; a later
version updates this file. `module.json` states `schema_version` 1.0 and no minimum StrataBI version;
`tofu/` needs OpenTofu 1.6.0 or newer and a StrataBI data plane (system bucket, module and external block
registries, awswrangler layer) named from `name_prefix`.
