# Security — ED Forecast (`ed_forecast`)

This file records the security posture of the ED Forecast example module as built: what it is allowed
to do, who may use it, where data can go, the choices we made and why, and what to check and configure
yourself. It is for your own due diligence; where the code does not settle a point it says
**not determined**. It describes ED Forecast 1.9.0 (see section 14).

ED Forecast is an **example on synthetic data**, for learning and demos. Review it before any use with
real data, and keep it out of production accounts unless you have reviewed it.

## 1. What it is, and its trust boundaries

Emergency-department arrivals and a midnight bed census for a fictional regional hospital: a SARIMA
forecast of arrivals with a weekly season, turned into beds through a length-of-stay model and 1,000
simulated admission paths, with blind backtests. Native sliders and dropdowns drive it; there is no HTML
extension. `module_type` is `app`.

| Component | Name or location | What it does |
|---|---|---|
| Function `forecast` | `<name_prefix>-ed_forecast-forecast` | five tiles (census and arrivals charts, two KPI cards, projection table) |
| Function `history` | `<name_prefix>-ed_forecast-history` | three tiles (backtest accuracy, season chart, pattern heatmap) |
| Manifest | `analyst/modules/ed_forecast/module.json` and `llm_context.txt` in the system bucket | the page and the functions |
| Registry row | the deployment's `<name_prefix>_module_registry` | the module's function names and ARNs |

Trust boundaries:

- **Who calls it.** The StrataBI runtime invokes the functions as sync tile calls (in the StrataBI
  SDK, the local app with your AWS credentials). Any principal in the account allowed
  `lambda:InvokeFunction` on them can also invoke them; the module declares no resource policy.
- **What it calls.** Amazon S3 only: each call writes its result to the location in its event's
  `status_context`. The handlers can report through the status writer on an asynchronous run, but this
  module's tiles are sync and its roles have no permission to invoke the status writer.
- **What it trusts.** The event's `status_context` for where to write (the role limits writes to the
  results prefix of the system bucket), and page inputs, which the handlers check (section 6).

## 2. Identities and permissions

`tofu/main.tf` creates one IAM role per function, `<name_prefix>-ed_forecast-<function_id>`, trusted by
`lambda.amazonaws.com`, each with one inline policy:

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
| Lambda | `lambda:*` | `arn:aws:lambda:*:*:*:*-ed_forecast-*` |
| Lambda | `lambda:GetLayerVersion`, `lambda:ListLayerVersions` | `*` |
| IAM | `iam:CreateRole`, `DeleteRole`, `GetRole`, `PassRole`, `TagRole`, `ListInstanceProfilesForRole`, `iam:*RolePolic*` | `arn:aws:iam::*:role/*-ed_forecast-*` |
| S3 | `s3:GetObject`, `PutObject`, `DeleteObject`, `GetObjectTagging`, `PutObjectTagging` | `arn:aws:s3:::*-system-*/analyst/modules/ed_forecast/*`, `arn:aws:s3:::*-system-*/external-blocks/ed_forecast/*` |
| DynamoDB | `dynamodb:*Item`, `DescribeTable` | `arn:aws:dynamodb:*:*:table/*_module_registry` |
| DynamoDB | `GetItem`, `PutItem`, `UpdateItem`, `Query` | `arn:aws:dynamodb:*:*:table/*_external_blocks` |
| CloudWatch Logs | `logs:*` | `arn:aws:logs:*:*:log-group:/aws/lambda/*-ed_forecast-*` |
| CloudWatch Logs | `logs:DescribeLogGroups` | `*` |

The module ships no blocks, but the manifest also declares the external block statements. The patterns
follow the default names (`<name_prefix>-system-<account>`, `<name_prefix>_module_registry`); if you set
other names in `tofu/variables.tf`, check that they still match. **Resource policies:** none; the module
declares no `aws_lambda_permission` and no function URL.

## 3. Authentication and authorization

The module authenticates no one and does no authorization of its own; it does not read `actor`.

- In the StrataBI SDK there is no sign-in: anyone who can reach the local app can open the page and
  run the functions, and every event carries `actor: "anonymous"` and `actor_verified: false`.
- In a StrataBI Platform deployment, core's RBAC decides who may open the module and its page.
- The module has no admin settings and does not use the identity handoff.

## 4. Data: what it handles, where it stays, where it can go

- **Reads:** nothing outside the function. Hourly arrivals, admissions, stays and the midnight census
  (January 2024 to November 2026) are generated in the function from a seeded generator
  (`src/edfc/hospital.py`); they carry no patient identifiers and describe no real hospital or outbreak.
- **Stores:** each tile result under the results prefix of the system bucket (the StrataBI SDK data
  plane expires `runtime/results/` after 2 days; another deployment's lifecycle rules apply there); the
  manifest and `llm_context.txt` under `analyst/modules/ed_forecast/`; one module registry row. The module
  sets no encryption of its own: objects get the bucket's default encryption.
- **Returns:** synthetic aggregates. The projection table offers a download (a presigned S3 link).
- **Network:** the functions have no VPC configuration and call only the S3 regional endpoint
  (`s3.<region>.amazonaws.com`). No outside host is called and no data leaves your AWS account.

## 5. Secrets

None. The module uses no credentials, keys or tokens. The functions' environment holds only
`STRATABI_SYSTEM_BUCKET`, `STRATABI_FUNCTION_ID` and `OPENBLAS_NUM_THREADS`.

## 6. Input handling and validation

- **Page inputs** arrive in the event under `inputs` and are parsed by `parse` in `src/edfc/handler.py`:
  horizon (7, 14, 21 or 28 days), interval level and alert threshold only from fixed lists, else the
  default; the arrivals surge (-30 to 60 percent), staffed beds (250 to 420) and the length-of-stay change
  (-30 to 30 percent) as finite numbers clamped to those ranges, else the default.
- Each handler answers only the tiles it knows and refuses any other.
- There is no SQL, upload or free text.

## 7. Frames and content security

The module ships no blocks or apps and uses no `raw_html`, so it serves no frames. Some notes use
Markdown basic HTML, which StrataBI sanitizes and rebuilds as components (root `SECURITY.md`, section 7).

## 8. Dependencies and supply chain

- **Functions:** the four files under `src/edfc/` (the forecaster `sarima.py` is a copy of
  cost-forecast's), copied into `tofu/pkg/edfc` by `scripts/build.sh` and zipped by the OpenTofu
  `archive` provider. numpy, pandas and pyarrow come from the deployment's awswrangler layer
  (`<name_prefix>-awswrangler-py313-arm64`), or from the layer you name in `pandas_layer_arn`. No other
  Python package is vendored and there is no requirements file; statsmodels is used only by the tests.
- **Front end:** none; native blocks only.
- **OpenTofu:** `tofu/main.tf` sets the provider constraints; the lock file is git-ignored, so providers
  resolve at `tofu init`. `tofu/tests/plan.tftest.hcl` plans the module offline against mocked providers.
- **Packaging:** `stratabi-module.json` is the runner manifest. This repository has no workflow that
  builds or signs a bundle of the module; a bundle StrataCI installs is checked by its runner.
- **Scanning:** Shaleio scans each release's dependency sets against public advisory databases (OSV.dev)
  before publishing; scanner reports or an SBOM are available on request. Scan the layer and functions
  with Amazon Inspector and the bundle with your own SCA tool.

## 9. Logging and audit

- Each function logs to `/aws/lambda/<name_prefix>-ed_forecast-<function_id>`, created by `tofu/` with
  `retention_in_days = var.log_retention_days` (default 30), in text format.
- Each call writes one JSON line with the run id, the tile id and the time taken, and a line when a call
  fails.
- StrataBI records every run in the deployment's tile status table (run id, status, message, result
  location).
- CloudTrail records the deploy's IAM and Lambda configuration calls as management events; S3 writes,
  DynamoDB item writes and Lambda invocations are data events, recorded only if you enable them.

## 10. Cost and abuse controls

- Each function: 1,769 MB (`memory_mb`, the install's one setting, at most the manifest's value), 20 s
  timeout, arm64; `OPENBLAS_NUM_THREADS=1`. Each tile declares a 20 s sync budget.
- The first page load runs eight sync tiles at once; a control change runs at most five (`README.md`).
  No function has reserved concurrency; set it if you need a ceiling, and mind the account's Lambda
  concurrency quota.
- No data store, no Athena and no scheduled work. Results expire with the deployment's lifecycle rules.

## 11. Design choices and why

- **Installs through StrataCI use a broad deploy role.** StrataCI's runner deploys `tofu/` with a session
  policy from `required_permissions`; StrataCI's deploy roles are broad by design and
  administrator-equivalent, a template meant to be replaced. You can also apply `tofu/` yourself or in
  your own CI/CD.
- **StrataBI trusts the status this module reports.** The functions write each result where the event
  says and report the run's state and message in their answer; StrataBI acts on that report without
  re-checking it. Why: a module reaches a production account only as a reviewed package installed through
  the approved pipeline, so the trust decision is made once, at install. For you: install only modules
  you have reviewed, and keep this example out of production accounts.
- **Synthetic hospital.** Why: it is an example of operational forecasting in a module's functions.
- **Native blocks only.** Why (`README.md`): sliders and dropdowns reach parity for these inputs, so no
  frame is needed.
- **One least-privilege role per function.** Why: each function needs only its logs and its results.

## 12. Customer hardening checklist

- [ ] Install it only in a sandbox or development account; keep it out of production accounts unless reviewed.
- [ ] Review `stratabi-module.json` before an install through StrataCI: it lets the deploy create and pass roles named `*-ed_forecast-*`, edit their policies, manage functions named `*-ed_forecast-*`, and write the external block registry.
- [ ] Set `permissions_boundary` if your account requires a boundary on new roles.
- [ ] Keep the default resource names, or check that custom names still match the manifest's patterns.
- [ ] Restrict who may invoke the functions: there is no resource policy, and the StrataBI SDK's local-runtime policy allows `lambda:InvokeFunction` on `*`.
- [ ] In StrataBI Platform, grant module access only to the roles that need it.
- [ ] Set reserved concurrency on the two functions if you need a ceiling, and an AWS Budgets alert.
- [ ] Set `log_retention_days` to your retention policy.
- [ ] Before any use with real hospital data, review the handlers end to end (inputs, results, logs, error messages) and add the authorization your data needs.
- [ ] Remove it when you are done (`tofu destroy` in `tofu/`, or `stratactl uninstall`).

## 13. Reporting a vulnerability

Email **info@shaleio.com** with details and steps to reproduce. Please do not open a public issue for a
security report. We aim to acknowledge within a few business days. There is no paid bug-bounty program.
Shaleio also provides security assessments of the StrataBI runtime and of modules on request, and a
customer summary of our security findings register, scanner reports or an SBOM for a specific release,
at the same address.

## 14. Version and date

This file describes ED Forecast 1.9.0 (from `module.json`; `stratabi-module.json` states the same),
shipped in StrataBI SDK 1.9.9, the `main` branch at commit `515b409`, as of 2026-12-09.
Check the version you install against this one; a later version updates this file. `module.json` states
`schema_version` 1.0 and no minimum StrataBI version; `tofu/` needs OpenTofu 1.6.0 or newer and a
StrataBI data plane (system bucket, module registry, awswrangler layer) named from `name_prefix`.
