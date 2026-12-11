# Security — Vibration Lab (`vibration_lab`)

This file records the security posture of the Vibration Lab example module as built: what it is allowed
to do, who may use it, where data can go, the choices we made and why, and what to check and configure
yourself. It is for your own due diligence; where the code does not settle a point it says
**not determined**. It describes Vibration Lab 1.9.0 (see section 14).

Vibration Lab is an **example on synthetic data**, for learning and demos. Review it before any use with
real data, and keep it out of production accounts unless you have reviewed it.

## 1. What it is, and its trust boundaries

A vibration-analysis page over one synthetic accelerometer on a gearbox shaft: 51.2 million samples per
run, five machine conditions and four shaft speeds. The first tile to run for a (condition, speed)
generates the run once and caches it in the system bucket; every tile then answers from the cache. It
shows async Lambda tiles, a big prefix result, the uPlot block from `samples/modules/uplot-blocks/` with
`downsample`, and the native resampler. `module_type` is `app`.

| Component | Name or location | What it does |
|---|---|---|
| Function `vib` | `<name_prefix>-vibration_lab-vib` | every tile: generates and caches a run, then answers from the cache |
| Waveform cache | `analyst/modules/vibration_lab/cache/<model>/<condition>_<rpm>/` in the system bucket | Parquet parts of the waveform, a slice, analysis arrays, `meta.json`, `lock.json` |
| Manifest | `analyst/modules/vibration_lab/module.json` and `llm_context.txt` in the system bucket | the page and the function |
| Registry row | the deployment's `<name_prefix>_module_registry` | the module's function name and ARN |
| Dependency | the `uplot_blocks` module (block `timeseries` 1.0.0) | draws the full waveform tile |

Trust boundaries:

- **Who calls it.** The StrataBI runtime invokes the function asynchronously for each tile (in the
  StrataBI SDK, the local app with your AWS credentials). Any principal in the account allowed
  `lambda:InvokeFunction` on it can also invoke it; the module declares no resource policy.
- **What it calls.** Amazon S3 (its cache and the tile results) and the deployment's status writer,
  `<name_prefix>-status-writer`, which it invokes to report each run.
- **What it trusts.** The event's `status_context` for the bucket and the result location (the role
  limits writes to the results prefix and its own cache prefix of the system bucket), the
  `status_writer_lambda_arn` in the event, and page inputs, which the handler checks (section 6).
- **The waveform tile.** Drawn by the installed uPlot block in StrataBI's sandboxed frame (section 7).

## 2. Identities and permissions

`tofu/main.tf` creates one IAM role, `<name_prefix>-vibration_lab-vib`, trusted by
`lambda.amazonaws.com`, with one inline policy:

| Statement | Actions | Resources | Why |
|---|---|---|---|
| `WriteOwnLogs` | `logs:CreateLogStream`, `logs:PutLogEvents` | the function's own log group | the function's logs |
| `WriteTileResults` | `s3:PutObject`, `s3:AbortMultipartUpload` | `<system bucket>/<runtime_result_prefix>/*` (default `runtime/results/`) | tile results, including the copied waveform parts |
| `ReportToStatusWriter` | `lambda:InvokeFunction` | `<name_prefix>-status-writer` | reporting async runs |
| `OwnWaveformCache` | `s3:GetObject`, `s3:PutObject`, `s3:AbortMultipartUpload` | `<system bucket>/analyst/modules/vibration_lab/cache/*` | reading and writing its cache |
| `ListOwnWaveformCache` | `s3:ListBucket` | the system bucket, with the condition `s3:prefix` like `analyst/modules/vibration_lab/cache/*` | listing its cache only |

No other wildcard resource, and no managed policy is attached. The role sets
`permissions_boundary = var.permissions_boundary`; the variable defaults to `null`, so the role has no
boundary unless you set one.

**Install manifest** (`stratabi-module.json`, `required_permissions`), which StrataCI turns into the
session policy for the deploy:

| Service | Actions | Resources |
|---|---|---|
| Lambda | `lambda:*` | `arn:aws:lambda:*:*:*:*-vibration_lab-*` |
| Lambda | `lambda:GetLayerVersion`, `lambda:ListLayerVersions` | `*` |
| IAM | `iam:CreateRole`, `DeleteRole`, `GetRole`, `PassRole`, `TagRole`, `ListInstanceProfilesForRole`, `iam:*RolePolic*` | `arn:aws:iam::*:role/*-vibration_lab-*` |
| S3 | `s3:GetObject`, `PutObject`, `DeleteObject`, `GetObjectTagging`, `PutObjectTagging` | `arn:aws:s3:::*-system-*/analyst/modules/vibration_lab/*` |
| DynamoDB | `dynamodb:*Item`, `DescribeTable` | `arn:aws:dynamodb:*:*:table/*_module_registry` |
| CloudWatch Logs | `logs:*` | `arn:aws:logs:*:*:log-group:/aws/lambda/*-vibration_lab-*` |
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

- **Reads:** its own cache. Each run is generated in the function from a signal model
  (`src/vib/model.py`); none of it is a real machine's data.
- **Stores:** the cache, up to one set per (condition, speed), so up to 20 sets, each several hundred MB
  of Parquet for the full run; no lifecycle rule in this module or in the StrataBI SDK data plane
  expires it. Tile results go under the results prefix of the system bucket (the StrataBI SDK data
  plane expires `runtime/results/` after 2 days; another deployment's lifecycle rules apply there); the
  waveform tile's result is a server-side copy of the cached parts in the prefix layout, with a manifest.
  The manifest and `llm_context.txt` go under `analyst/modules/vibration_lab/`, and one row into the
  module registry. The module sets no encryption of its own: objects get the bucket's default
  encryption.
- **Returns:** synthetic frames; the waveform reaches the browser downsampled to 40,000 points
  (`downsample` on the tile).
- **Network:** the function has no VPC configuration and calls the S3 and Lambda regional endpoints
  (`s3.<region>.amazonaws.com`, `lambda.<region>.amazonaws.com`). No outside host is called and no data
  leaves your AWS account.

## 5. Secrets

None. The module uses no credentials, keys or tokens. The function's environment holds only
`STRATABI_SYSTEM_BUCKET` and `STRATABI_FUNCTION_ID`.

## 6. Input handling and validation

- **Page inputs** (`condition`, `speed`) arrive in the event under `inputs`. The handler keeps a
  condition only if it is one of the five the model knows and a speed only if it is one of its four, else
  the default (`_choice` in `src/vib/handler.py`); text is cut to 32 characters.
- The handler answers only the tiles it knows and refuses any other.
- The cache is written once per (condition, speed) under a lock taken with a conditional put
  (`IfNoneMatch`); a stale or failed lock is taken over, and a waiting call stops waiting before its own
  time runs out.
- There is no SQL, upload or free text.

## 7. Frames and content security

The module ships no blocks or apps of its own. Its `waveform` tile is a `raw_html` tile that refers to the
installed block `uplot_blocks/timeseries` 1.0.0 (`config.extension`). StrataBI renders that block in a
frame with `sandbox="allow-scripts"` and a Content Security Policy with `connect-src 'none'` and
`default-src 'none'`, after checking its files against the SHA-256 recorded at install (root
`SECURITY.md`, section 7; `samples/modules/uplot-blocks/SECURITY.md`). The block receives the tile's
downsampled rows and its options; it asks for no host bridge. The other tiles are native, and some notes
use Markdown basic HTML, which StrataBI sanitizes and rebuilds as components.

## 8. Dependencies and supply chain

- **Function:** `src/vib/handler.py` and `model.py`, copied into `tofu/pkg/vib` by `scripts/build.sh`
  and zipped by the OpenTofu `archive` provider. numpy, pandas and pyarrow come from the deployment's
  awswrangler layer (`<name_prefix>-awswrangler-py313-arm64`), or from the layer you name in
  `pandas_layer_arn`. No other Python package is vendored and there is no requirements file.
- **Front end:** none of its own; it depends on the `uplot_blocks` module, which you install first.
- **OpenTofu:** `tofu/main.tf` sets the provider constraints; the lock file is git-ignored, so providers
  resolve at `tofu init`. `tofu/tests/plan.tftest.hcl` plans the module offline against mocked providers.
- **Packaging:** `stratabi-module.json` is the runner manifest. This repository has no workflow that
  builds or signs a bundle of the module; a bundle StrataCI installs is checked by its runner.
- **Scanning:** Shaleio scans each release's dependency sets against public advisory databases (OSV.dev)
  before publishing; scanner reports or an SBOM are available on request. Scan the layer and function
  with Amazon Inspector and the bundle with your own SCA tool.

## 9. Logging and audit

- The function logs to `/aws/lambda/<name_prefix>-vibration_lab-vib`, created by `tofu/` with
  `retention_in_days = var.log_retention_days` (default 30), in text format.
- Each call writes one JSON line with the run id, the tile id and the time spent waiting for the cache and
  in total; a call that generates a run writes a line with its size and time, and a call that fails
  writes a line.
- Each run is reported to the status writer and recorded in the deployment's tile status table (run id,
  status, message, result location and layout).
- CloudTrail records the deploy's IAM and Lambda configuration calls as management events; S3 reads and
  writes, DynamoDB item writes and Lambda invocations are data events, recorded only if you enable them.

## 10. Cost and abuse controls

- The function: 3,008 MB (`memory_mb`, the install's one setting, at most the manifest's value), 900 s
  timeout, arm64. A page load runs one generation, not eight, because the other tiles wait for the cache;
  a (condition, speed) already in the cache is not generated again.
- The tiles are async and declare no `exec.timeout_seconds`, so StrataBI sets no deadline on them; the
  900 s Lambda timeout still applies. The module declares no `aws_lambda_function_event_invoke_config`, so
  Lambda's defaults for asynchronous invocation (retries, event age) apply.
- No reserved concurrency; set it if you need a ceiling, and mind the account's Lambda concurrency quota.
- The cache is not expired (section 4); delete `analyst/modules/vibration_lab/cache/` to reclaim it.
- No data store besides the cache, no Athena and no scheduled work.

## 11. Design choices and why

- **Installs through StrataCI use a broad deploy role.** StrataCI's runner deploys `tofu/` with a session
  policy from `required_permissions`; StrataCI's deploy roles are broad by design and
  administrator-equivalent, a template meant to be replaced. You can also apply `tofu/` yourself or in
  your own CI/CD.
- **StrataBI trusts the status this module reports.** The function writes each result where the event
  says and reports the run (state, message, result layout and manifest key) to the status writer;
  StrataBI acts on that report without re-checking who sent it, and reads the parts only inside the run's
  own result folder. Why: a module reaches a production account only as a reviewed package installed
  through the approved pipeline, so the trust decision is made once, at install. For you: install only
  modules you have reviewed, and keep this example out of production accounts.
- **Synthetic signal.** Why: it is an example of big results and signal analysis in a module's function.
- **Generate once, cache, copy.** Why (`src/vib/handler.py`): a page load runs one 50 M-sample job, not
  eight; tile results are server-side copies of the cached parts.
- **One least-privilege role.** Why: the function needs its logs, its results, its own cache and the
  status writer, and nothing else.

## 12. Customer hardening checklist

- [ ] Install it only in a sandbox or development account; keep it out of production accounts unless reviewed.
- [ ] Review `stratabi-module.json` before an install through StrataCI: it lets the deploy create and pass roles named `*-vibration_lab-*`, edit their policies, and manage functions named `*-vibration_lab-*`.
- [ ] Set `permissions_boundary` if your account requires a boundary on new roles.
- [ ] Keep the default resource names, or check that custom names still match the manifest's patterns.
- [ ] Restrict who may invoke the function: there is no resource policy, and the StrataBI SDK's local-runtime policy allows `lambda:InvokeFunction` on `*`.
- [ ] In StrataBI Platform, grant module access only to the roles that need it.
- [ ] Set reserved concurrency on the function, and an AWS Budgets alert: each run uses 3,008 MB for up to 900 s.
- [ ] Set an event invoke configuration (retries, maximum event age) that suits you.
- [ ] Add a lifecycle rule for `analyst/modules/vibration_lab/cache/`, or delete it when you are done.
- [ ] Set `log_retention_days` to your retention policy.
- [ ] Review `samples/modules/uplot-blocks/SECURITY.md` before installing the block it depends on.
- [ ] Before any use with real sensor data, review the handler end to end (inputs, results, logs, error messages) and add the authorization your data needs.
- [ ] Remove it when you are done (`tofu destroy` in `tofu/`, or `stratactl uninstall`).

## 13. Reporting a vulnerability

Email **info@shaleio.com** with details and steps to reproduce. Please do not open a public issue for a
security report. We aim to acknowledge within a few business days. There is no paid bug-bounty program.
Shaleio also provides security assessments of the StrataBI runtime and of modules on request, and a
customer summary of our security findings register, scanner reports or an SBOM for a specific release,
at the same address.

## 14. Version and date

This file describes Vibration Lab 1.9.0 (from `module.json`; `stratabi-module.json` states the same),
shipped in StrataBI SDK 1.9.9, the `main` branch at commit `515b409`, as of 2026-12-09.
Check the version you install against this one; a later version updates this file. `module.json` states
`schema_version` 1.0 and no minimum StrataBI version; it needs the `uplot_blocks` module (block
`timeseries` 1.0.0) installed. `tofu/` needs OpenTofu 1.6.0 or newer and a StrataBI data plane (system
bucket, module registry, status writer, awswrangler layer) named from `name_prefix`.
