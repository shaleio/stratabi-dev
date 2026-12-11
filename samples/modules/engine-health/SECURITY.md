# Security — Engine Health (`engine_health`)

This file records the security posture of the Engine Health example module as built: what it is allowed
to do, who may use it, where data can go, the choices we made and why, and what to check and configure
yourself. It is for your own due diligence; where the code does not settle a point it says
**not determined**. It describes Engine Health 1.9.0 (see section 14).

Engine Health is an **example on synthetic data**, for learning and demos. Review it before any use with
real data, and keep it out of production accounts unless you have reviewed it.

## 1. What it is, and its trust boundaries

A fictional turbofan fleet with synthetic data: a Three.js 3D engine that the reader clicks to select a
component, and native tiles that follow the selection (life used, remaining life, sensor trends, fleet and
parts tables). `module_type` is `html_app`. All numbers come from a deterministic model in the
functions (`src/engine/model.py`); there is no data store.

| Component | Name or location | What it does |
|---|---|---|
| Function `state` | `<name_prefix>-engine_health-state` | the app operation `engine_state` (colours for the 3D view), the fleet and parts tables |
| Function `analysis` | `<name_prefix>-engine_health-analysis` | the sensor trend tile |
| Function `kpis` | `<name_prefix>-engine_health-kpis` | the three KPI cards |
| App package | `blocks/engine_app/`, installed to `external-blocks/engine_health/engine_app/<version>/` in the system bucket | the 3D view, rendered by StrataBI in a sandboxed frame |
| Manifest | `analyst/modules/engine_health/module.json` and `llm_context.txt` in the system bucket | the page, the operation, the functions |
| Registry row | the deployment's `<name_prefix>_module_registry` | the module's function names and ARNs |

Trust boundaries:

- **Who calls it.** The StrataBI runtime invokes the functions as sync tile calls and as the app
  operation (in the StrataBI SDK, the local app with your AWS credentials). Any principal in the
  account allowed `lambda:InvokeFunction` on them can also invoke them; the module declares no resource
  policy.
- **What it calls.** Amazon S3 only: each call writes its result to the location in its event's
  `status_context`. The handlers can report through the status writer on an asynchronous run, but this
  module's tiles are sync and its roles have no permission to invoke the status writer.
- **What it trusts.** The event's `status_context` for where to write (the role limits writes to the
  results prefix of the system bucket), and page inputs, which the handlers check (section 6).
- **The app.** Runs in StrataBI's sandboxed frame and reaches the module only through StrataBI's host
  bridge (section 7).

## 2. Identities and permissions

`tofu/main.tf` creates one IAM role per function, `<name_prefix>-engine_health-<function_id>`, trusted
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
| Lambda | `lambda:*` | `arn:aws:lambda:*:*:*:*-engine_health-*` |
| Lambda | `lambda:GetLayerVersion`, `lambda:ListLayerVersions` | `*` |
| IAM | `iam:CreateRole`, `DeleteRole`, `GetRole`, `PassRole`, `TagRole`, `ListInstanceProfilesForRole`, `iam:*RolePolic*` | `arn:aws:iam::*:role/*-engine_health-*` |
| S3 | `s3:GetObject`, `PutObject`, `DeleteObject`, `GetObjectTagging`, `PutObjectTagging` | `arn:aws:s3:::*-system-*/analyst/modules/engine_health/*`, `arn:aws:s3:::*-system-*/external-blocks/engine_health/*` |
| DynamoDB | `dynamodb:*Item`, `DescribeTable` | `arn:aws:dynamodb:*:*:table/*_module_registry` |
| DynamoDB | `GetItem`, `PutItem`, `UpdateItem`, `Query` | `arn:aws:dynamodb:*:*:table/*_external_blocks` |
| CloudWatch Logs | `logs:*` | `arn:aws:logs:*:*:log-group:/aws/lambda/*-engine_health-*` |
| CloudWatch Logs | `logs:DescribeLogGroups` | `*` |

The patterns follow the default names (`<name_prefix>-system-<account>`, `<name_prefix>_module_registry`);
if you set other names in `tofu/variables.tf`, check that they still match. **Resource policies:** none;
the module declares no `aws_lambda_permission` and no function URL.

## 3. Authentication and authorization

The module authenticates no one and does no authorization of its own; it does not read `actor`.

- In the StrataBI SDK there is no sign-in: anyone who can reach the local app can open the page and
  run the functions, and every event carries `actor: "anonymous"` and `actor_verified: false`.
- In a StrataBI Platform deployment, core's RBAC decides who may open the module and its page.
- The module has no admin settings and does not use the identity handoff.

## 4. Data: what it handles, where it stays, where it can go

- **Reads:** nothing outside the function. The fleet, its components and its sensor history are generated
  in the function from a fixed model; none of it is real fleet data.
- **Stores:** each tile result under the results prefix of the system bucket (the StrataBI SDK data
  plane expires `runtime/results/` after 2 days; another deployment's lifecycle rules apply there); the
  manifest and `llm_context.txt` under `analyst/modules/engine_health/`; the app package under
  `external-blocks/engine_health/`; one module registry row and one external block registry row. The
  module sets no encryption of its own: objects get the bucket's default encryption.
- **Returns:** synthetic frames and the app operation's JSON. The parts table offers a download (a
  presigned S3 link).
- **Network:** the functions have no VPC configuration and call only the S3 regional endpoint
  (`s3.<region>.amazonaws.com`). No outside host is called and no data leaves your AWS account.

## 5. Secrets

None. The module uses no credentials, keys or tokens. The functions' environment holds only
`STRATABI_SYSTEM_BUCKET` and `STRATABI_FUNCTION_ID`.

## 6. Input handling and validation

- **Page inputs** (`engine`, `component`) arrive in the event under `inputs`. The handlers keep a value
  only if it names a known engine or component (`_engine` and `_component` in `src/engine/handler.py`),
  else use the default; text is cut to 64 characters.
- **App operation.** StrataBI checks the call against `app.operations` in `module.json`: `engine_state`
  only, with `args` matching its `input_schema` (an `engine` that is null or matches `^TF-[0-9]{6}$`, no
  other property). The handler answers only `engine_state` and the tiles it knows.
- There is no SQL, upload or free text.

## 7. Frames and content security

The app package (`blocks/engine_app/`: `index.html`, `engine.js`, `app.css`, `block.json` with
`"kind": "app"`) is rendered by StrataBI, not by the module:

- the installer records each file's SHA-256 in the external block registry, and StrataBI checks every file
  against it when it renders; `index.html` references only `app.css` and `engine.js`, which StrataBI
  inlines into one document;
- the frame has `sandbox="allow-scripts"` and a Content Security Policy with `connect-src 'none'` and
  `default-src 'none'` (the full policy is in the root `SECURITY.md`, section 7);
- through the host bridge the app sets and follows the page inputs it declares (`component`, `engine`)
  and calls the `engine_state` operation. The manifest lists no `app.open_external_hosts`, so
  `openExternal` is refused for every address.

## 8. Dependencies and supply chain

- **Functions:** `src/engine/handler.py` and `model.py`, copied into `tofu/pkg/engine` by
  `scripts/build.sh` and zipped by the OpenTofu `archive` provider. numpy, pandas and pyarrow come from the
  deployment's awswrangler layer (`<name_prefix>-awswrangler-py313-arm64`), or from the layer you name in
  `pandas_layer_arn`. No other Python package is vendored and there is no requirements file.
- **Front end:** Three.js (MIT) with its OrbitControls and RoomEnvironment examples, vendored unchanged
  in `app-src/vendor/` and bundled with `app-src/main.js` into `blocks/engine_app/engine.js` by
  `build_app.sh` (esbuild, which keeps the licence comment). Notices: `THIRD_PARTY_NOTICES.md` and
  `app-src/vendor/LICENSE-three`; `block.json` has no `third_party` entry.
- **OpenTofu:** `tofu/main.tf` sets the provider constraints; the lock file is git-ignored, so providers
  resolve at `tofu init`. `tofu/tests/plan.tftest.hcl` plans the module offline against mocked providers.
- **Packaging:** `stratabi-module.json` is the runner manifest. This repository has no workflow that
  builds or signs a bundle of the module; a bundle StrataCI installs is checked by its runner.
- **Scanning:** Shaleio scans each release's dependency sets against public advisory databases (OSV.dev)
  before publishing; scanner reports or an SBOM are available on request. Scan the layer and functions
  with Amazon Inspector and the bundle with your own SCA tool.

## 9. Logging and audit

- Each function logs to `/aws/lambda/<name_prefix>-engine_health-<function_id>`, created by `tofu/` with
  `retention_in_days = var.log_retention_days` (default 30), in text format.
- Each call writes one JSON line with the run id, the tile id and the time taken, and a line when a call
  fails.
- StrataBI records every run in the deployment's tile status table (run id, status, message, result
  location).
- CloudTrail records the deploy's IAM and Lambda configuration calls as management events; S3 writes,
  DynamoDB item writes and Lambda invocations are data events, recorded only if you enable them.

## 10. Cost and abuse controls

- Each function: 1,769 MB (`memory_mb`, the install's one setting, at most the manifest's value), 20 s
  timeout, arm64. Each tile declares a 20 s sync budget.
- A selection re-runs six sync tiles at once. No function has reserved concurrency; set it if you need a
  ceiling, and mind the account's Lambda concurrency quota.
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
- **Synthetic data, illustrative physics.** Why: it is an example of an `html_app` tied to native tiles;
  the model is illustrative, not engineering guidance.
- **An app only where native blocks cannot do it.** Why: the 3D view and part clicks are interactions the
  native blocks do not offer; everything else on the page is native tiles.
- **One least-privilege role per function.** Why: each function needs only its logs and its results.

## 12. Customer hardening checklist

- [ ] Install it only in a sandbox or development account; keep it out of production accounts unless reviewed.
- [ ] Review `stratabi-module.json` before an install through StrataCI: it lets the deploy create and pass roles named `*-engine_health-*`, edit their policies, and manage functions named `*-engine_health-*`.
- [ ] Set `permissions_boundary` if your account requires a boundary on new roles.
- [ ] Keep the default resource names, or check that custom names still match the manifest's patterns.
- [ ] Restrict who may invoke the functions: there is no resource policy, and the StrataBI SDK's local-runtime policy allows `lambda:InvokeFunction` on `*`.
- [ ] In StrataBI Platform, grant module access only to the roles that need it.
- [ ] Set reserved concurrency on the three functions if you need a ceiling, and an AWS Budgets alert.
- [ ] Set `log_retention_days` to your retention policy.
- [ ] Run `stratabi lint samples/modules/engine-health` before installing a changed copy.
- [ ] Review the vendored Three.js files against their published releases before you redistribute the app.
- [ ] Before any use with real data, review the handlers end to end (inputs, results, logs, error messages) and add the authorization your data needs.
- [ ] Remove it when you are done (`tofu destroy` in `tofu/`, or `stratactl uninstall`), and check `external-blocks/engine_health/` in the system bucket.

## 13. Reporting a vulnerability

Email **info@shaleio.com** with details and steps to reproduce. Please do not open a public issue for a
security report. We aim to acknowledge within a few business days. There is no paid bug-bounty program.
Shaleio also provides security assessments of the StrataBI runtime and of modules on request, and a
customer summary of our security findings register, scanner reports or an SBOM for a specific release,
at the same address.

## 14. Version and date

This file describes Engine Health 1.9.0 (from `module.json`; `stratabi-module.json` and
`blocks/engine_app/block.json` state the same), shipped in StrataBI SDK 1.9.9, the `main`
branch at commit `515b409`, as of 2026-12-09. Check the version you install against this one; a later
version updates this file. `module.json` states `schema_version` 1.0 and no minimum StrataBI version;
`tofu/` needs OpenTofu 1.6.0 or newer and a StrataBI data plane (system bucket, module and external block
registries, awswrangler layer) named from `name_prefix`.
