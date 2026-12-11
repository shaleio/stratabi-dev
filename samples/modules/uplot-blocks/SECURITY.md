# Security — uPlot Blocks (`uplot_blocks`)

This file records the security posture of the uPlot Blocks example module as built: what it is allowed
to do, who may use it, where data can go, the choices we made and why, and what to check and configure
yourself. It is for your own due diligence; where the code does not settle a point it says
**not determined**. It describes uPlot Blocks 1.0.0 (see section 14).

uPlot Blocks is an **example on synthetic data**, for learning and demos and as a template for block
modules. Review it before any use with real data, and keep it out of production accounts unless you have
reviewed it.

## 1. What it is, and its trust boundaries

A module that ships one reusable visualization, the block `timeseries`: a uPlot line chart for time
series that any `raw_html` tile can use through `config.extension`. It has no Lambda functions. Its Demo
page shows the block twice, once with built-in synthetic data and once with rows from a synthetic CSV.
`module_type` is `multi_page_app`. The Vibration Lab example uses this block.

| Component | Name or location | What it does |
|---|---|---|
| Block `timeseries` 1.0.0 | `blocks/timeseries/`, installed to `external-blocks/uplot_blocks/timeseries/1.0.0/` in the system bucket | `renderer.html`, the uPlot script and stylesheet, `options.schema.json`, `block.json`, `licenses/` |
| Block registry row | the deployment's `<name_prefix>_external_blocks` | the installed version, its files and their SHA-256 checksums |
| Manifest and sample | `analyst/modules/uplot_blocks/module.json`, `llm_context.txt` and `sample/wells.csv` in the system bucket | the Demo page; synthetic rows for its second chart |
| Module registry row | the deployment's `<name_prefix>_module_registry` | the module, with no functions |

Trust boundaries:

- **Who uses it.** StrataBI renders the block for any tile that refers to it; the block's code runs in the
  viewer's browser, in a sandboxed frame (section 7). Nothing runs in AWS on its behalf.
- **What it receives.** Its validated `options`, the referring tile's own data, and the theme. It asks
  for no host bridge.
- **What StrataBI trusts.** The registry row, within limits: the row must point into this deployment's
  block storage for this module, block and version, and every file must match its recorded SHA-256.
- **Who writes it.** The installer (`stratactl`) publishes the block files and the registry row; the
  module's OpenTofu writes only the manifest, the sample and the module registry row.

## 2. Identities and permissions

The module creates no IAM role, function or policy. `tofu/main.tf` creates three S3 objects and one
DynamoDB item, with the deploying identity's permissions.

**Install manifest** (`stratahq-bundle/stratabi-module.json`, `required_permissions`): the simple,
service-wide form, `["s3", "dynamodb"]`. In this simple form StrataCI applies no session policy: the deploy runs with StrataCI's deploy role's full permissions (StrataCTL's SECURITY.md, section 2), one reason design choice (a) treats that role as administrator-equivalent. The manifest's own comment says the
simple form is for first-party modules and that a third-party module should declare exactly what it
needs; `docs/external-blocks.md` shows that structured form.

No permissions boundary applies: the module creates no roles. **Resource policies:** none.

## 3. Authentication and authorization

The module authenticates no one and does no authorization of its own.

- In the StrataBI SDK there is no sign-in and no permissions: any dashboard can refer to an installed
  block, and anyone who can reach the local app can open the Demo page.
- In a StrataBI Platform deployment, viewers need access to the module under RBAC, as for a module's
  functions; they do not need the Raw HTML permission, because an installed block is governed code
  (`docs/external-blocks.md`).
- The module has no admin settings and does not use the identity handoff.

## 4. Data: what it handles, where it stays, where it can go

- **Reads:** nothing itself. A tile that uses the block gives it that tile's result as rows; with
  `options.demo` and no `exec`, the block draws built-in synthetic data.
- **Stores:** the block files under `external-blocks/uplot_blocks/timeseries/<version>/` (no lifecycle
  rule; installed versions are kept, section 11); the manifest, `llm_context.txt` and the synthetic
  `sample/wells.csv` under `analyst/modules/uplot_blocks/`; one row in each registry. The module sets no
  encryption of its own: objects get the bucket's default encryption.
- **Returns:** a chart drawn in the browser.
- **Network:** no functions and no outside hosts. The block's script runs in the viewer's browser under
  the frame's Content Security Policy (section 7). No data leaves your AWS account through the module.

## 5. Secrets

None. The module uses no credentials, keys or tokens, and the block receives none.

## 6. Input handling and validation

- **Options.** StrataBI validates a tile's `options` against `blocks/timeseries/options.schema.json`
  every time it renders (no other property; a title up to 120 characters; 1 to 12 series). The schema is
  also checked when the block is published.
- **Data.** The tile's rows reach the block as JSON, at most 8 MB with the options
  (`STRATABI_EXTERNAL_BLOCK_MAX_DATA_BYTES`).
- **Install.** The installer validates `blocks/*` before it plans anything, refuses a changed copy of a
  version already installed, uploads every file, checks they arrived and only then writes the registry
  row (`docs/external-blocks.md`).
- There is no SQL, upload or free text.

## 7. Frames and content security

StrataBI renders the block (`stratabi/core/external_blocks.py` in the StrataBI SDK):

- it reads the registry row for `uplot_blocks/timeseries` at the pinned version (or the highest active
  one), refuses a row that points outside `external-blocks/uplot_blocks/timeseries/<version>/` in the
  system bucket, and checks every file against its recorded SHA-256; files are at most 2 MB each and 5 MB
  per version;
- `renderer.html` references only `assets/uPlot.min.css` and `assets/uPlot.iife.min.js`, which StrataBI
  inlines into one document;
- the frame has `sandbox="allow-scripts"`, which a dashboard cannot change, and a Content Security Policy
  with `default-src 'none'` and `connect-src 'none'` (the full policy is in the root `SECURITY.md`,
  section 7);
- `block.json` asks for no bridge, so the frame gets no `setParam` or `onParam` port.

## 8. Dependencies and supply chain

- **uPlot** (MIT), two files copied unmodified from the npm package's `dist/` into
  `blocks/timeseries/assets/`. `block.json` lists it under `third_party` with its version, licence,
  source, the package it was obtained from and that package's `integrity` value; `THIRD_PARTY.md` records
  the SHA-256 of each copied file. The licence notice ships in the block package
  (`licenses/uPlot-LICENSE.txt`). uPlot has no runtime dependencies.
- Everything else (`renderer.html`, `options.schema.json`, `block.json`, `module.json`, `tofu/`, the
  sample CSV) is original work.
- **OpenTofu:** `tofu/versions.tf` sets the provider constraints (AWS and `time`); the lock file is
  git-ignored, so providers resolve at `tofu init`.
- **Packaging:** `stratahq-bundle/stratabi-module.json` is the runner manifest. `scripts/stage_bundle.py`
  stages and zips the same bundle, unsigned, for an install from your own bucket; it leaves out
  `terraform.tfvars`, state and the lock file. `docs/external-blocks.md` describes the catalog's publish
  step as signing the bundle, which then covers the block files; this repository has no workflow that
  does it.
- **Scanning:** Shaleio scans each release's dependency sets against public advisory databases (OSV.dev)
  before publishing; scanner reports or an SBOM are available on request. Check the copied files against
  the SHA-256 values in `THIRD_PARTY.md` and scan the bundle with your own SCA tool.

## 9. Logging and audit

- The module has no functions, so it writes no logs of its own.
- The block registry row records the installed version, its files and checksums, and its licence
  inventory; the module registry row records `registered_on` and `updated_on`.
- CloudTrail records the deploy's calls as your trails are configured; S3 object writes and DynamoDB item
  writes are data events, recorded only if you enable them.

## 10. Cost and abuse controls

- No functions, no Athena and no scheduled work: the module's cost is the storage of a few small files.
- Rendering is bounded by StrataBI's block limits (2 MB a file, 5 MB a version, 8 MB of options and data
  per render) and runs in the viewer's browser. For long series, give the tile `config.downsample`
  (StrataBI downsamples before the block gets the rows), as Vibration Lab does.

## 11. Design choices and why

- **Installs through StrataCI use a broad deploy role.** StrataCI's runner applies `tofu/` with a session
  policy from `required_permissions` (service-wide here); StrataCI's deploy roles are broad by design and
  administrator-equivalent, a template meant to be replaced. In your own pipeline, the same steps are your
  apply followed by `stratactl blocks publish`.
- **No status reports.** The module has no functions, so it reports no run status to StrataBI.
- **Block versions are immutable and published by the installer, not by OpenTofu.** Why (`tofu/main.tf`):
  installed versions must outlive a module update, which state-managed objects would not; dashboards pinned
  to a version keep it.
- **Third-party code vendored unmodified, with its provenance.** Why: so the copied files can be checked
  against the published package and the licence ships with the block.
- **Synthetic data.** Why: it is an example and a template for block modules.

## 12. Customer hardening checklist

- [ ] Install it only in a sandbox or development account; keep it out of production accounts unless reviewed.
- [ ] Before an install through StrataCI, note that the simple `["s3", "dynamodb"]` declaration allows the deploy those whole services; for your own copy, declare the structured form from `docs/external-blocks.md`.
- [ ] Check the uPlot files against the SHA-256 values in `THIRD_PARTY.md` and the package `integrity` in `block.json`.
- [ ] Pin `extension.version` in saved dashboards.
- [ ] Restrict who may write `external-blocks/` in the system bucket and the external block registry.
- [ ] In StrataBI Platform, grant module access only to the roles that need the block.
- [ ] Give tiles that use the block only data their viewers may see: the block receives its tile's rows.
- [ ] When you copy this module as a template, rename the module id everywhere it appears and keep the `third_party` inventory complete.
- [ ] Remove it when you are done (`stratactl uninstall`, or `tofu destroy` and `stratactl blocks remove`), after the modules that use it.

## 13. Reporting a vulnerability

Email **info@shaleio.com** with details and steps to reproduce. Please do not open a public issue for a
security report. We aim to acknowledge within a few business days. There is no paid bug-bounty program.
Shaleio also provides security assessments of the StrataBI runtime and of modules on request, and a
customer summary of our security findings register, scanner reports or an SBOM for a specific release,
at the same address.

## 14. Version and date

This file describes uPlot Blocks 1.0.0 (from `module.json`; `stratahq-bundle/stratabi-module.json` and
`blocks/timeseries/block.json` state the same), shipped in StrataBI SDK 1.9.9, the `main`
branch at commit `515b409`, as of 2026-12-09. Check the version you install against this one; a later
version updates this file. `module.json` states `schema_version` 1.0 and no minimum StrataBI version; the
block uses block contract 1. `tofu/` needs OpenTofu 1.6.0 or newer and a StrataBI data plane (system
bucket, module and external block registries) named from `name_prefix`.
