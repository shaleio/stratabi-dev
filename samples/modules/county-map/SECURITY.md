# Security — County Map (`county_map`)

This file records the security posture of the County Map example module as built: what it is allowed to
do, who may use it, where data can go, the choices we made and why, and what to check and configure
yourself. It is for your own due diligence; where the code does not settle a point it says
**not determined**. It describes County Map 1.9.1 (see section 14).

County Map is an **example on synthetic data**, for learning and demos. Review it before any use with
real data, and keep it out of production accounts unless you have reviewed it.

## 1. What it is, and its trust boundaries

A US county choropleth of synthetic public-health rates, drawn with no basemap. Clicking a county sets a
page input, and four native tiles follow: the county against its state and the nation, its age bands and
its rank in the state. Small counts are suppressed inside the function. `module_type` is `html_app`.

| Component | Name or location | What it does |
|---|---|---|
| Function `data` | `<name_prefix>-county_map-data` | the app operation `county_map` (one rate per county) and the four tiles |
| App package | `blocks/county_app/`, installed to `external-blocks/county_map/county_app/<version>/` in the system bucket | the map, rendered by StrataBI in a sandboxed frame |
| Manifest | `analyst/modules/county_map/module.json` and `llm_context.txt` in the system bucket | the page, the operation, the function |
| Registry row | the deployment's `<name_prefix>_module_registry` | the module's function name and ARN |

Trust boundaries:

- **Who calls it.** The StrataBI runtime invokes the function as sync tile calls and as the app operation
  (in the StrataBI SDK, the local app with your AWS credentials). Any principal in the account
  allowed `lambda:InvokeFunction` on it can also invoke it; the module declares no resource policy.
- **What it calls.** Amazon S3 only: each call writes its result to the location in its event's
  `status_context`. The handler can report through the status writer on an asynchronous run, but this
  module's tiles are sync and its role has no permission to invoke the status writer.
- **What it trusts.** The event's `status_context` for where to write (the role limits writes to the
  results prefix of the system bucket), and page inputs, which the handler checks (section 6).
- **The app.** Runs in StrataBI's sandboxed frame and reaches the module only through StrataBI's host
  bridge (section 7).

## 2. Identities and permissions

`tofu/main.tf` creates one IAM role, `<name_prefix>-county_map-data`, trusted by `lambda.amazonaws.com`,
with one inline policy:

| Statement | Actions | Resources | Why |
|---|---|---|---|
| `WriteOwnLogs` | `logs:CreateLogStream`, `logs:PutLogEvents` | the function's own log group | the function's logs |
| `WriteTileResults` | `s3:PutObject` | `<system bucket>/<runtime_result_prefix>/*` (default `runtime/results/`) | tile results |

No wildcard resource beyond those prefixes, and no managed policy is attached. The role sets
`permissions_boundary = var.permissions_boundary`; the variable defaults to `null`, so the role has no
boundary unless you set one.

**Install manifest** (`stratabi-module.json`, `required_permissions`), which StrataCI turns into the
session policy for the deploy:

| Service | Actions | Resources |
|---|---|---|
| Lambda | `lambda:*` | `arn:aws:lambda:*:*:*:*-county_map-*` |
| Lambda | `lambda:GetLayerVersion`, `lambda:ListLayerVersions` | `*` |
| IAM | `iam:CreateRole`, `DeleteRole`, `GetRole`, `PassRole`, `TagRole`, `ListInstanceProfilesForRole`, `iam:*RolePolic*` | `arn:aws:iam::*:role/*-county_map-*` |
| S3 | `s3:GetObject`, `PutObject`, `DeleteObject`, `GetObjectTagging`, `PutObjectTagging` | `arn:aws:s3:::*-system-*/analyst/modules/county_map/*`, `arn:aws:s3:::*-system-*/external-blocks/county_map/*` |
| DynamoDB | `dynamodb:*Item`, `DescribeTable` | `arn:aws:dynamodb:*:*:table/*_module_registry` |
| DynamoDB | `GetItem`, `PutItem`, `UpdateItem`, `Query` | `arn:aws:dynamodb:*:*:table/*_external_blocks` |
| CloudWatch Logs | `logs:*` | `arn:aws:logs:*:*:log-group:/aws/lambda/*-county_map-*` |
| CloudWatch Logs | `logs:DescribeLogGroups` | `*` |

The patterns follow the default names (`<name_prefix>-system-<account>`, `<name_prefix>_module_registry`);
if you set other names in `tofu/variables.tf`, check that they still match. **Resource policies:** none;
the module declares no `aws_lambda_permission` and no function URL.

## 3. Authentication and authorization

The module authenticates no one and does no authorization of its own; it does not read `actor`.

- In the StrataBI SDK there is no sign-in: anyone who can reach the local app can open the page and
  run the function, and every event carries `actor: "anonymous"` and `actor_verified: false`.
- In a StrataBI Platform deployment, core's RBAC decides who may open the module and its page.
- The module has no admin settings and does not use the identity handoff.

## 4. Data: what it handles, where it stays, where it can go

- **Reads:** the county list packaged with the function (`src/county/counties.json`: FIPS code, name,
  state, map position). Every rate is generated in the function from a seeded generator
  (`src/county/model.py`); the county shapes in the app are real US Census Bureau cartographic boundaries
  (through `us-atlas`), the rates are not.
- **Suppression:** a cell is suppressed when its numerator, its denominator or (for a share) its
  non-event count is 1 to 10. Nothing the function returns is a count, except the number of patients of a
  published county, which is then 11 or more. It is cell-size suppression only: not complementary
  suppression or differential privacy (`README.md`).
- **Stores:** each tile result under the results prefix of the system bucket (the StrataBI SDK data
  plane expires `runtime/results/` after 2 days; another deployment's lifecycle rules apply there); the
  manifest and `llm_context.txt` under `analyst/modules/county_map/`; the app package under
  `external-blocks/county_map/`; one module registry row and one external block registry row. The module
  sets no encryption of its own: objects get the bucket's default encryption.
- **Returns:** synthetic rates, names and text, and the app operation's JSON.
- **Network:** the function has no VPC configuration and calls only the S3 regional endpoint
  (`s3.<region>.amazonaws.com`). The map uses no tile server or basemap. No outside host is called and no
  data leaves your AWS account.

## 5. Secrets

None. The module uses no credentials, keys or tokens. The function's environment holds only
`STRATABI_SYSTEM_BUCKET` and `STRATABI_FUNCTION_ID`.

## 6. Input handling and validation

- **Page inputs** (`county`, `metric`, `year`) arrive in the event under `inputs`. The handler keeps a
  county only if it is five digits and a known county, a metric or year only from its fixed lists, else
  the default (`_county`, `_metric`, `_year` in `src/county/handler.py`); text is cut to 64 characters.
- **App operation.** StrataBI checks the call against `app.operations` in `module.json`: `county_map`
  only, with `args` matching its `input_schema` (a `metric` from three names, a `year` from 2019 to 2024,
  no other property).
- There is no SQL, upload or free text.

## 7. Frames and content security

The app package (`blocks/county_app/`: `index.html`, `county.js`, `app.css`, `block.json` with
`"kind": "app"`, and `licenses/`) is rendered by StrataBI, not by the module:

- the installer records each file's SHA-256 in the external block registry, and StrataBI checks every file
  against it when it renders; `index.html` references only `app.css` and `county.js`, which StrataBI
  inlines into one document;
- the frame has `sandbox="allow-scripts"` and a Content Security Policy with `connect-src 'none'` and
  `default-src 'none'` (the full policy is in the root `SECURITY.md`, section 7);
- through the host bridge the app calls the `county_map` operation and sets and follows the page input it
  declares (`county`). The manifest lists no `app.open_external_hosts`, so `openExternal` is refused for
  every address.

## 8. Dependencies and supply chain

- **Function:** `src/county/handler.py`, `model.py` and `counties.json`, copied into `tofu/pkg/county`
  by `scripts/build.sh` and zipped by the OpenTofu `archive` provider. numpy, pandas and pyarrow come
  from the deployment's awswrangler layer (`<name_prefix>-awswrangler-py313-arm64`), or from the layer
  you name in `pandas_layer_arn`. No other Python package is vendored and there is no requirements file.
- **Front end:** d3-geo, d3-array, topojson-client and the us-atlas county shapes, all ISC licensed (d3-geo
  also carries an MIT notice), vendored unchanged in `app-src/vendor/` and bundled with `app-src/main.js`
  into `blocks/county_app/county.js` by `build_app.sh` (esbuild). Notices: `THIRD_PARTY_NOTICES.md`,
  `app-src/vendor/LICENSE-*`, and, shipped in the app package, `blocks/county_app/licenses/`, each named
  by a `third_party` entry in `block.json` with its version and source.
- **OpenTofu:** `tofu/main.tf` sets the provider constraints; the lock file is git-ignored, so providers
  resolve at `tofu init`. `tofu/tests/plan.tftest.hcl` plans the module offline against mocked providers.
- **Packaging:** `stratabi-module.json` is the runner manifest. This repository has no workflow that
  builds or signs a bundle of the module; a bundle StrataCI installs is checked by its runner.
- **Scanning:** Shaleio scans each release's dependency sets against public advisory databases (OSV.dev)
  before publishing; scanner reports or an SBOM are available on request. Scan the layer and function
  with Amazon Inspector and the bundle with your own SCA tool.

## 9. Logging and audit

- The function logs to `/aws/lambda/<name_prefix>-county_map-data`, created by `tofu/` with
  `retention_in_days = var.log_retention_days` (default 30), in text format.
- Each call writes one JSON line with the run id, the tile id and the time taken, and a line when a call
  fails.
- StrataBI records every run in the deployment's tile status table (run id, status, message, result
  location).
- CloudTrail records the deploy's IAM and Lambda configuration calls as management events; S3 writes,
  DynamoDB item writes and Lambda invocations are data events, recorded only if you enable them.

## 10. Cost and abuse controls

- The function: 1,024 MB (`memory_mb`, the install's one setting, at most the manifest's value), 20 s
  timeout, arm64. Each tile declares a 20 s sync budget.
- A click re-runs four sync tiles at once. The function has no reserved concurrency; set it if you need a
  ceiling, and mind the account's Lambda concurrency quota.
- The app bundle is about 770 KB, under StrataBI's 2 MB per-file limit.
- No data store, no Athena and no scheduled work. Results expire with the deployment's lifecycle rules.

## 11. Design choices and why

- **Installs through StrataCI use a broad deploy role.** StrataCI's runner deploys `tofu/` with a session
  policy from `required_permissions`; StrataCI's deploy roles are broad by design and
  administrator-equivalent, a template meant to be replaced. You can also apply `tofu/` yourself or in
  your own CI/CD, then publish the app package with `stratactl blocks publish`.
- **StrataBI trusts the status this module reports.** The function writes each result where the event says
  and reports the run's state and message in its answer; StrataBI acts on that report without re-checking
  it. Why: a module reaches a production account only as a reviewed package installed through the
  approved pipeline, so the trust decision is made once, at install. For you: install only modules you
  have reviewed, and keep this example out of production accounts.
- **Synthetic rates on real shapes.** Why: it is an example of a map app; the page and each tooltip say
  the rates are synthetic.
- **No basemap.** Why (`README.md`): a basemap would need an external service and an allow-list; shapes
  alone work in a locked-down account.
- **Small counts never leave the function.** Why: suppression applied before any result is written keeps
  small numbers out of the results in S3 and out of the page. For you: with real data, keep `suppress()` between the
  counts and everything the function returns, and treat differencing across published cells as well.
- **One least-privilege role.** Why: the function needs only its logs and its results.

## 12. Customer hardening checklist

- [ ] Install it only in a sandbox or development account; keep it out of production accounts unless reviewed.
- [ ] Review `stratabi-module.json` before an install through StrataCI: it lets the deploy create and pass roles named `*-county_map-*`, edit their policies, and manage functions named `*-county_map-*`.
- [ ] Set `permissions_boundary` if your account requires a boundary on new roles.
- [ ] Keep the default resource names, or check that custom names still match the manifest's patterns.
- [ ] Restrict who may invoke the function: there is no resource policy, and the StrataBI SDK's local-runtime policy allows `lambda:InvokeFunction` on `*`.
- [ ] In StrataBI Platform, grant module access only to the roles that need it.
- [ ] Set reserved concurrency on the function if you need a ceiling, and an AWS Budgets alert.
- [ ] Set `log_retention_days` to your retention policy.
- [ ] Run `stratabi lint samples/modules/county-map` before installing a changed copy.
- [ ] Before any use with real counts, review the suppression rule against your disclosure policy, and review the handler end to end (inputs, results, logs, error messages).
- [ ] Remove it when you are done (`tofu destroy` in `tofu/`, or `stratactl uninstall`), and check `external-blocks/county_map/` in the system bucket.

## 13. Reporting a vulnerability

Email **info@shaleio.com** with details and steps to reproduce. Please do not open a public issue for a
security report. We aim to acknowledge within a few business days. There is no paid bug-bounty program.
Shaleio also provides security assessments of the StrataBI runtime and of modules on request, and a
customer summary of our security findings register, scanner reports or an SBOM for a specific release,
at the same address.

## 14. Version and date

This file describes County Map 1.9.1 (from `module.json`; `stratabi-module.json` and
`blocks/county_app/block.json` state the same), shipped in StrataBI SDK 1.9.9, the `main`
branch at commit `515b409`, as of 2026-12-09. Check the version you install against this one; a later
version updates this file. `module.json` states `schema_version` 1.0 and no minimum StrataBI version;
`tofu/` needs OpenTofu 1.6.0 or newer and a StrataBI data plane (system bucket, module and external block
registries, awswrangler layer) named from `name_prefix`.
